"""The Architect's data model (aether/data_model.py) and its check against the real schema by the Reviewer's database specialist
(aether/database_review.check_against_model, called from review_files).

Unit tests build models and schemas directly. The pipeline tests run the real Manager, Planner, Architect, Developer and Reviewer with
only the language model faked (as tests/test_aether2_pipeline.py does), so the model reaches the Reviewer through the ordinary run notes.
"""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from aether.architect import (
    DATA_MODEL_SYSTEM, GENERATED, GENERATED_AFTER_RETRY, GENERATION_KEY, NOT_REQUIRED, NOTES_KEY as ARCHITECTURE_KEY, UNAVAILABLE,
    ArchitectAgent, ArchitectureError, DataModelDesigner, DataModelRejected, FallbackArchitect, LLMArchitect, RuleBasedArchitect,
    architecture_from_context, build_prompt, generation_from_notes, spec_from_dict,
)
from aether.codegen import _file_prompt
from aether.context import AWAITING_APPROVAL, DONE, ProjectContext, RunStore
from aether.data_model import BINDING_KEY, RESPONSE_SHAPE, DataModelError, bind, data_model_status, model_from_dict, plan_digest
from aether.database_review import CONFIRMED, SUGGESTION, WARNING, check_against_model, review_database
from aether.llm import ProviderError, ProviderTruncated, ScriptedProvider
from aether.manager import ManagerAgent
from aether.models import Plan, PlanStep, TaskBrief
from aether.orchestration import build_project_agents
from aether.planner import RuleBasedPlanner
from aether.reviewer import NOTES_KEY as REVIEW_KEY, report_from_json, review_files
from aether2_support import EXPENSE_FILES, FakeModel, architecture_json
from verification_support import CLEAN, ProjectCase

MODEL = {
    "tables": [
        {"name": "users", "entity": "User", "primary_key": ["id"], "fields": [
            {"name": "id", "type": "integer"}, {"name": "email", "type": "text", "unique": True}, {"name": "nickname", "type": "text", "required": False}]},
        {"name": "posts", "entity": "Post", "primary_key": ["id"], "indexes": [["user_id"]], "fields": [
            {"name": "id", "type": "integer"}, {"name": "user_id", "type": "integer", "references": "users.id"},
            {"name": "title", "type": "text"}, {"name": "published", "type": "boolean", "required": False}]},
        {"name": "profiles", "entity": "Profile", "primary_key": ["id"], "fields": [
            {"name": "id", "type": "integer"}, {"name": "user_id", "type": "integer", "unique": True, "references": "users.id"}, {"name": "bio", "type": "text", "required": False}]},
        {"name": "tags", "entity": "Tag", "primary_key": ["id"], "fields": [{"name": "id", "type": "integer"}, {"name": "label", "type": "text", "unique": True}]},
        {"name": "post_tags", "entity": "PostTag", "primary_key": ["post_id", "tag_id"], "fields": [
            {"name": "post_id", "type": "integer", "references": "posts.id"}, {"name": "tag_id", "type": "integer", "references": "tags.id"}]},
    ],
    "relationships": [
        {"from": "users", "to": "posts", "cardinality": "one-to-many", "field": "user_id"},
        {"from": "users", "to": "profiles", "cardinality": "one-to-one"},
        {"from": "posts", "to": "tags", "cardinality": "many-to-many", "via": "post_tags"},
    ],
}

SCHEMA = """CREATE TABLE users (
    id       INTEGER PRIMARY KEY,
    email    TEXT    NOT NULL UNIQUE,
    nickname TEXT
);
CREATE TABLE posts (
    id        INTEGER PRIMARY KEY,
    user_id   INTEGER NOT NULL REFERENCES users(id),
    title     TEXT    NOT NULL,
    published INTEGER
);
CREATE INDEX idx_posts_user ON posts (user_id);
CREATE TABLE profiles (
    id      INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id),
    bio     TEXT
);
CREATE TABLE tags (id INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE);
CREATE TABLE post_tags (
    post_id INTEGER NOT NULL REFERENCES posts(id),
    tag_id  INTEGER NOT NULL REFERENCES tags(id),
    PRIMARY KEY (post_id, tag_id)
);
CREATE INDEX idx_post_tags_tag ON post_tags (tag_id);
"""


def compared(schema: str, model: dict = MODEL):
    return check_against_model(review_database({"db/schema.sql": schema}), model_from_dict(copy.deepcopy(model)))


def rules(findings, certainty=None):
    return sorted({f.rule for f in findings if certainty is None or f.certainty == certainty})


class ModelValidationTests(unittest.TestCase):
    def test_a_valid_model_is_typed_and_round_trips(self):
        model = model_from_dict(MODEL)
        self.assertEqual([t.name for t in model.tables], ["users", "posts", "profiles", "tags", "post_tags"])
        posts = model.table("posts")
        self.assertEqual([(f.name, f.type, f.required) for f in posts.fields][:2], [("id", "integer", True), ("user_id", "integer", True)])
        self.assertEqual(model.table("users").field_named("nickname").required, False)
        self.assertEqual(model.relationships[1].field, "user_id", "the foreign key of a relationship is found when not named")
        self.assertEqual(model_from_dict(json.loads(json.dumps(model.to_dict()))).to_dict(), model.to_dict())
        self.assertEqual(model_from_dict({"tables": [{"name": "t", "fields": [{"name": "id", "type": "INT", "primary_key": True}]}]}).tables[0].fields[0].type,
                         "integer", "a common synonym is normalised")

    def test_invalid_structures_are_refused_with_a_reason(self):
        def broken(change):
            data = copy.deepcopy(MODEL)
            change(data)
            return data
        cases = {
            "not an object": [],
            "no tables": {"tables": []},
            "bad name": broken(lambda d: d["tables"][0].update(name="users; DROP TABLE x")),
            "unknown type": broken(lambda d: d["tables"][0]["fields"][1].update(type="emailaddress")),
            "no primary key": broken(lambda d: d["tables"][3].update(primary_key=[])),
            "primary key on a missing field": broken(lambda d: d["tables"][3].update(primary_key=["code"])),
            "duplicate field": broken(lambda d: d["tables"][3]["fields"].append({"name": "label", "type": "text"})),
            "reference to a missing table": broken(lambda d: d["tables"][1]["fields"][1].update(references="authors.id")),
            "reference to a non-key": broken(lambda d: d["tables"][1]["fields"][1].update(references="users.nickname")),
            "bad cardinality": broken(lambda d: d["relationships"][0].update(cardinality="lots")),
            "relationship without a foreign key": broken(lambda d: d["relationships"].append({"from": "tags", "to": "users", "cardinality": "one-to-many"})),
            "one-to-one on a non-unique field": broken(lambda d: d["tables"][2]["fields"][1].update(unique=False)),
            "join table missing a side": broken(lambda d: d["relationships"][2].update(via="posts")),
            "required is not a flag": broken(lambda d: d["tables"][0]["fields"][2].update(required="no")),
        }
        for name, data in cases.items():
            with self.subTest(name), self.assertRaises(DataModelError):
                model_from_dict(data)


class ComparisonTests(unittest.TestCase):
    def test_a_matching_schema_has_no_finding(self):
        self.assertEqual(compared(SCHEMA), [])

    def test_missing_tables_and_columns_are_confirmed_with_their_place(self):
        schema = SCHEMA.replace("CREATE TABLE tags (id INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE);\n", "").replace("    title     TEXT    NOT NULL,\n", "")
        findings = compared(schema)
        missing = {(f.rule, f.certainty) for f in findings if f.rule in ("dm-missing-table", "dm-missing-field")}
        self.assertEqual(missing, {("dm-missing-table", CONFIRMED), ("dm-missing-field", CONFIRMED)})
        field = next(f for f in findings if f.rule == "dm-missing-field")
        self.assertEqual((field.path, field.line), ("db/schema.sql", 6))
        self.assertIn("posts.title", field.message)

    def test_unexpected_tables_and_fields_are_warnings(self):
        findings = compared(SCHEMA.replace("    bio     TEXT\n", "    bio     TEXT,\n    website TEXT\n") + "CREATE TABLE audit (id INTEGER PRIMARY KEY);\n")
        self.assertEqual(rules(findings), ["dm-unexpected-field", "dm-unexpected-table"])
        self.assertEqual(rules(findings, WARNING), ["dm-unexpected-field", "dm-unexpected-table"])

    def test_type_mismatches(self):
        findings = compared(SCHEMA.replace("    title     TEXT    NOT NULL,", "    title     INTEGER NOT NULL,").replace("    user_id INTEGER NOT NULL UNIQUE", "    user_id REAL NOT NULL UNIQUE"))
        by_field = {f.message.split(" is ")[0]: f.certainty for f in findings if f.rule == "dm-type-mismatch"}
        self.assertEqual(by_field, {"posts.title": CONFIRMED, "profiles.user_id": WARNING}, "text stored as integer is wrong; integer stored as real is loose")
        self.assertEqual(compared(SCHEMA.replace("published INTEGER", "published BOOLEAN")), [], "boolean may be INTEGER or BOOLEAN")

    def test_keys_and_references_that_differ_from_the_design(self):
        schema = (SCHEMA.replace("CREATE TABLE tags (id INTEGER PRIMARY KEY, label TEXT NOT NULL UNIQUE);", "CREATE TABLE tags (id INTEGER, label TEXT NOT NULL UNIQUE PRIMARY KEY);")
                  .replace("    user_id   INTEGER NOT NULL REFERENCES users(id),", "    user_id   INTEGER NOT NULL,")
                  .replace("    post_id INTEGER NOT NULL REFERENCES posts(id),", "    post_id INTEGER NOT NULL REFERENCES users(id),"))
        findings = compared(schema)
        got = {(f.rule, f.certainty) for f in findings}
        self.assertIn(("dm-primary-key-mismatch", CONFIRMED), got)
        self.assertIn(("dm-foreign-key-missing", CONFIRMED), got)
        self.assertIn(("dm-foreign-key-mismatch", CONFIRMED), got)
        self.assertIn(("dm-relationship-mismatch", CONFIRMED), got, "post_tags no longer links posts and tags")
        self.assertNotIn("posts.user_id through", " ".join(f.message for f in findings if f.rule == "dm-relationship-mismatch"),
                         "the missing foreign key is reported once, not again as a relationship")

    def test_relationship_cardinality_mismatches(self):
        one_to_one_broken = compared(SCHEMA.replace("    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id),", "    user_id INTEGER NOT NULL REFERENCES users(id),"))
        self.assertEqual([(f.rule, f.certainty) for f in one_to_one_broken], [("dm-unique-missing", CONFIRMED)],
                         "the missing UNIQUE is reported once, not again as the one-to-one it breaks")
        model = copy.deepcopy(MODEL)
        model["tables"][2]["fields"][1]["unique"] = False
        model["tables"][2]["unique"] = [["user_id", "id"]]
        model["relationships"][1]["cardinality"] = "one-to-many"
        loose = model_from_dict(model)
        loose.relationships[1].cardinality = "one-to-one"   # a relationship the field's own flags do not show
        rel = [f for f in check_against_model(review_database({"db/schema.sql": SCHEMA.replace(" NOT NULL UNIQUE REFERENCES users(id)", " NOT NULL REFERENCES users(id)")}), loose)
               if f.rule == "dm-relationship-mismatch"]
        self.assertEqual([f.certainty for f in rel], [CONFIRMED])
        self.assertIn("one users can have many", rel[0].message)
        model = copy.deepcopy(MODEL)
        model["tables"][1]["fields"][1]["unique"] = False
        one_to_many_unique = compared(SCHEMA.replace("    user_id   INTEGER NOT NULL REFERENCES users(id),", "    user_id   INTEGER NOT NULL UNIQUE REFERENCES users(id),"), model)
        self.assertIn(("dm-relationship-mismatch", WARNING), {(f.rule, f.certainty) for f in one_to_many_unique})

    def test_missing_constraints_and_indexes(self):
        schema = (SCHEMA.replace("    email    TEXT    NOT NULL UNIQUE,", "    email    TEXT    NOT NULL,")
                  .replace("    title     TEXT    NOT NULL,", "    title     TEXT,")
                  .replace("CREATE INDEX idx_posts_user ON posts (user_id);\n", "")
                  .replace("    nickname TEXT\n", "    nickname TEXT NOT NULL\n"))
        got = {(f.rule, f.certainty, f.message.split(" ")[0]) for f in compared(schema)}
        self.assertIn(("dm-unique-missing", CONFIRMED, "users.email"), got)
        self.assertIn(("dm-not-null-missing", CONFIRMED, "posts.title"), got)
        self.assertIn(("dm-unexpected-not-null", WARNING, "users.nickname"), got)
        self.assertIn(("dm-index-missing", WARNING, "The"), got)

    def test_a_stricter_schema_is_only_a_suggestion(self):
        findings = compared(SCHEMA.replace("    title     TEXT    NOT NULL,", "    title     TEXT    NOT NULL UNIQUE,"))
        self.assertEqual([(f.rule, f.certainty) for f in findings], [("dm-unexpected-unique", SUGGESTION)])

    def test_a_design_with_no_schema_at_all(self):
        findings = check_against_model(review_database({"app.py": "print(1)\n"}), model_from_dict(MODEL))
        self.assertEqual([(f.rule, f.certainty) for f in findings], [("dm-schema-missing", CONFIRMED)])


def _context(features=("database",), requirement="Build a blog that saves posts in a database"):
    context = ProjectContext.new(requirement)
    context.brief = TaskBrief(requirement, list(features))
    context.plan = Plan(requirement, "test", [PlanStep("Build", "Write the schema")])
    return context


def _with_model(context, model=MODEL, files=None, **binding_changes):
    data = json.loads(architecture_json(file_map=files or EXPENSE_FILES, data_model=model))
    spec = spec_from_dict(data, "fake")
    context.notes[ARCHITECTURE_KEY] = spec.to_json()
    binding = json.loads(bind(spec.data_model, context))
    binding.update(binding_changes)
    context.notes[BINDING_KEY] = json.dumps(binding)
    return spec


class StatusTests(unittest.TestCase):
    def status(self, context):
        from aether.architect import stored_architecture
        spec = architecture_from_context(context)
        return data_model_status(context, stored_architecture(context), spec.data_model if spec else None)

    def test_current_absent_and_not_required(self):
        context = _context()
        _with_model(context)
        self.assertEqual(self.status(context).status, "current")
        self.assertEqual(self.status(_context()).status, "absent")
        self.assertEqual(self.status(_context(features=())).status, "not_required")

    def test_a_model_from_another_plan_requirement_run_or_edited_afterwards_is_stale(self):
        for change, why in ((dict(plan_sha256="0" * 64), "plan"), (dict(requirement_sha256="0" * 64), "requirement"),
                            (dict(run_id="someone-else"), "another run"), (dict(model_sha256="0" * 64), "changed after")):
            with self.subTest(why):
                context = _context()
                _with_model(context, **change)
                status = self.status(context)
                self.assertEqual(status.status, "stale")
                self.assertIn(why, status.reason)
                self.assertIsNone(status.model)
        context = _context()
        _with_model(context)
        context.plan = Plan(context.requirement, "test", [PlanStep("Build", "A different plan")])
        self.assertEqual(self.status(context).status, "stale", "the plan was revised after the Architect ran")
        context = _context()
        _with_model(context)
        del context.notes[BINDING_KEY]
        self.assertEqual(self.status(context).status, "stale")

    def test_a_damaged_stored_model_is_invalid_and_the_rest_of_the_architecture_survives(self):
        context = _context()
        _with_model(context)
        data = json.loads(context.notes[ARCHITECTURE_KEY])
        data["data_model"]["tables"][0]["fields"][0]["type"] = "spaceship"
        context.notes[ARCHITECTURE_KEY] = json.dumps(data)
        spec = architecture_from_context(context)
        self.assertIsNotNone(spec, "the architecture is still usable")
        self.assertIsNone(spec.data_model)
        status = self.status(context)
        self.assertEqual(status.status, "invalid")
        self.assertIn("spaceship", status.reason)


class ReviewFilesTests(ProjectCase):
    def run_with(self, files, model=MODEL, **binding_changes):
        context = self.make_run(files, requirement="Build a blog that saves posts in a database", features=("database",))
        context.plan = Plan(context.requirement, "test", [PlanStep("Build", "Write the schema")])
        _with_model(context, model, files, **binding_changes)
        return review_files(context, files)

    def test_a_matching_schema_reports_the_model_as_compared_with_no_finding(self):
        files = {**CLEAN, "db/schema.sql": SCHEMA}
        report = self.run_with(files)
        self.assertEqual([f.rule for f in report.findings if f.rule.startswith(("db-", "dm-"))], [])
        self.assertEqual(report.database["data_model"]["status"], "current")
        self.assertEqual(report.database["data_model"]["tables"], 5)
        self.assertIn("compared with the schema the files define", " ".join(report.not_checked))
        self.assertEqual(report.verdict, "ok")

    def test_mismatches_are_in_the_review_report_with_their_certainty(self):
        files = {**CLEAN, "db/schema.sql": SCHEMA.replace("    title     TEXT    NOT NULL,\n", "")}
        report = self.run_with(files)
        [finding] = [f for f in report.findings if f.rule == "dm-missing-field"]
        self.assertEqual((finding.severity, finding.certainty), ("major", "confirmed"))
        self.assertTrue(finding.message.startswith("Confirmed: "))
        self.assertEqual(report.verdict, "changes_requested")
        self.assertEqual(report.database["data_model"]["counts"]["confirmed"], 1)
        stored = report_from_json(report.to_json())
        self.assertEqual(stored.database["data_model"]["status"], "current")

    def test_a_stale_model_is_not_used_and_says_why(self):
        files = {**CLEAN, "db/schema.sql": SCHEMA.replace("    title     TEXT    NOT NULL,\n", "")}
        report = self.run_with(files, plan_sha256="0" * 64)
        self.assertEqual([f.rule for f in report.findings if f.rule.startswith("dm-")], [], "a stale model is never compared")
        self.assertEqual(report.database["data_model"]["status"], "stale")
        self.assertIn("plan changed", " ".join(report.not_checked))
        self.assertEqual(report.verdict, "ok")

    def test_no_model_is_not_a_defect_and_database_only_review_is_unchanged(self):
        files = {**CLEAN, "db/schema.sql": SCHEMA + "CREATE TABLE log (at TEXT);\n"}
        context = self.make_run(files, requirement="Build a blog that saves posts in a database", features=("database",))
        report = review_files(context, files)
        self.assertEqual(report.database["data_model"]["status"], "absent")
        self.assertEqual([f.rule for f in report.findings if f.rule.startswith("dm-")], [])
        self.assertEqual([(f.rule, f.certainty) for f in report.findings if f.rule.startswith("db-")], [("db-no-primary-key", "warning")],
                         "the database-only review finds exactly what it found before")
        self.assertEqual(report.verdict, "ok")
        plain = review_files(self.make_run(CLEAN), CLEAN)
        self.assertEqual((plain.verdict, plain.counts(), plain.database["data_model"]["status"]), ("ok", {"blocker": 0, "major": 0, "minor": 0}, "not_required"))


class ArchitectTests(unittest.TestCase):
    BRIEF = TaskBrief("Build a blog that saves posts in a database", ["database"])
    PLAN = Plan("Build a blog that saves posts in a database", "test", [PlanStep("Build", "Write it")])

    def test_the_architecture_prompt_never_asks_for_the_data_model(self):
        # The data model has its own request (DataModelGenerationTests); the combined answer confused a small model.
        self.assertNotIn('"data_model"', build_prompt(self.BRIEF, self.PLAN))
        self.assertNotIn('"data_model"', build_prompt(TaskBrief("Build a calculator", []), self.PLAN))

    def test_a_data_model_inside_the_architecture_answer_is_never_used(self):
        context = _context()
        result = ArchitectAgent(LLMArchitect(ScriptedProvider([architecture_json(data_model=MODEL)]))).run(context)
        self.assertEqual(result.status, DONE, result.detail)
        context.notes.update(result.notes)
        self.assertIsNone(architecture_from_context(context).data_model, "only the separate, validated request makes a data model")
        self.assertEqual(context.notes[BINDING_KEY], "")
        self.assertEqual(context.notes[GENERATION_KEY], "", "no language model was given for the data model, so none was asked")

    def test_the_rule_based_architect_invents_no_data_model(self):
        self.assertIsNone(RuleBasedArchitect().design(self.BRIEF, self.PLAN).data_model)
        context = _context()
        result = ArchitectAgent(RuleBasedArchitect()).run(context)
        self.assertEqual(result.status, DONE)
        # the rule-based skeleton names no entities, so the posts the request names are reported missing, not invented
        self.assertEqual(result.detail, "cli_app, 7 files, 2 modules, requirements: 0 of 1 covered, 1 missing (rule-based)")
        self.assertEqual((result.notes[GENERATION_KEY], result.notes["data_model_note"], result.notes[BINDING_KEY]), ("", "", ""))

    def test_rejected_spec_carries_the_rest_of_the_design(self):
        data = json.loads(architecture_json(data_model={"tables": "nope"}))
        with self.assertRaises(DataModelRejected) as caught:
            spec_from_dict(data)
        self.assertIsNone(caught.exception.spec.data_model)
        self.assertIn("app/core.py", caught.exception.spec.file_paths())

    def test_the_developer_is_shown_the_data_model(self):
        spec = spec_from_dict(json.loads(architecture_json(data_model=MODEL)), "fake")
        prompt = _file_prompt(self.BRIEF, spec, "app/core.py", {}, "")
        self.assertIn("Data model (the approved database design", prompt)
        self.assertIn("- table posts: id (integer, PK, required); user_id (integer, required, -> users.id)", prompt)
        self.assertIn("- users one-to-one profiles (profiles.user_id)", prompt)


BLOG = "Build a blog that saves posts and their authors in a SQLite database"
BLOG_FILES = {**EXPENSE_FILES, "db/schema.sql": SCHEMA}


FIXTURE = Path(__file__).parent / "data" / "architect_llama3.2-1b_2026-12-21.json"
STUDENTS = ("Build a student course management application with students, courses, instructors and course enrolments. Students can enrol "
            "in multiple courses, instructors can teach multiple courses, and each enrolment should record its date and status.")


def _agent(*answers, attempts=2):
    """The Architect as orchestration builds it, with every model request answered in order by `answers`."""
    provider = ScriptedProvider(list(answers))
    return ArchitectAgent(FallbackArchitect(LLMArchitect(provider), RuleBasedArchitect()), data_modeler=DataModelDesigner(provider, attempts)), provider


def _data_model_calls(provider):
    return [c for c in provider.calls if c["system"] == DATA_MODEL_SYSTEM]


class DataModelGenerationTests(unittest.TestCase):
    """The Architect's separate data-model request (aether/architect.DataModelDesigner)."""

    ARCHITECTURE = architecture_json(entities=[{"name": "Post", "fields": ["title", "body"]}, {"name": "User", "fields": ["email"]}])

    def run_agent(self, *answers, features=("database",), requirement="Build a blog that saves posts in a database"):
        agent, provider = _agent(*answers)
        context = _context(features, requirement)
        result = agent.run(context)
        self.assertEqual(result.status, DONE, result.detail)
        context.notes.update(result.notes)
        return context, result, provider

    def test_a_separate_valid_answer_is_validated_stored_and_bound(self):
        context, result, provider = self.run_agent(self.ARCHITECTURE, json.dumps(MODEL))
        self.assertEqual(len(provider.calls), 2, "one architecture request, one data-model request")
        prompt = _data_model_calls(provider)[0]["prompt"]
        self.assertIn("Requirement: Build a blog that saves posts in a database", prompt)
        self.assertIn("Entities named so far: Post (title, body); User (email)", prompt)
        self.assertIn(RESPONSE_SHAPE, prompt)
        self.assertNotIn("app_type", prompt, "the data-model request does not ask for the architecture again")
        self.assertIn("data model: 5 tables", result.detail)
        spec = architecture_from_context(context)
        self.assertEqual((spec.source, len(spec.data_model.tables)), ("scripted", 5))
        binding = json.loads(context.notes[BINDING_KEY])
        self.assertEqual((binding["run_id"], binding["plan_sha256"]), (context.run_id, plan_digest(context.plan)))
        self.assertEqual(generation_from_notes(context.notes), {"status": GENERATED, "attempts": 1, "reason": "", "problems": [], "source": "scripted"})
        self.assertEqual(result.attempts, [])

    def test_the_single_key_data_model_envelope_is_accepted_and_nothing_else_is(self):
        _, _, provider = self.run_agent(self.ARCHITECTURE, json.dumps({"data_model": MODEL}))
        self.assertEqual(len(_data_model_calls(provider)), 1)
        context, _, _ = self.run_agent(self.ARCHITECTURE, json.dumps({"data_model": MODEL, "app_type": "cli_app"}))
        self.assertEqual(generation_from_notes(context.notes)["status"], UNAVAILABLE, "an architecture-shaped answer is not unwrapped")

    def test_entity_style_fields_are_rejected_not_repaired(self):
        as_entities = {"tables": [{"name": "students", "primary_key": ["id"], "fields": ["id", "name", "email"]}]}
        with self.assertRaisesRegex(DataModelError, "Every field of table students must be an object"):
            model_from_dict(as_entities)
        context, _, _ = self.run_agent(self.ARCHITECTURE, json.dumps(as_entities))
        self.assertEqual(generation_from_notes(context.notes)["problems"], ["Every field of table students must be an object."] * 2)
        self.assertIsNone(architecture_from_context(context).data_model)

    def test_a_malformed_answer_is_asked_again_once_with_the_exact_error_and_the_expected_shape(self):
        context, result, provider = self.run_agent(self.ARCHITECTURE, "Sure! Here is the design: tables students, courses", json.dumps(MODEL))
        calls = _data_model_calls(provider)
        self.assertEqual(len(calls), 2)
        retry = calls[1]["prompt"]
        self.assertIn("Your previous data model was rejected: The answer was not valid JSON.", retry)
        self.assertIn("Your previous answer was:\nSure! Here is the design", retry)
        self.assertIn(RESPONSE_SHAPE, retry)
        self.assertIn("Correct only the data model", retry)
        self.assertNotIn("Return JSON with exactly these keys", retry, "the architecture is not asked for again")
        self.assertEqual(len(provider.calls), 3, "the architecture was not regenerated")
        record = generation_from_notes(context.notes)
        self.assertEqual((record["status"], record["attempts"], record["problems"]), (GENERATED_AFTER_RETRY, 2, ["The answer was not valid JSON."]))
        self.assertEqual(len(architecture_from_context(context).data_model.tables), 5)
        self.assertEqual([a.detail for a in result.attempts], ["The answer was not valid JSON."], "the rejected answer is on record")

    def test_a_missing_data_model_is_asked_again_with_the_validation_error(self):
        bad = copy.deepcopy(MODEL)
        bad["tables"][1]["fields"][1]["references"] = "authors.id"
        _, _, provider = self.run_agent(self.ARCHITECTURE, self.ARCHITECTURE, json.dumps(bad), json.dumps(MODEL))
        prompts = [c["prompt"] for c in _data_model_calls(provider)]
        self.assertIn("Your previous data model was rejected: tables needs at least 1 entry.", prompts[1], "an answer without tables names the missing part")
        self.assertEqual(len(prompts), 2)

    def test_two_failed_answers_leave_the_design_and_no_data_model(self):
        bad = copy.deepcopy(MODEL)
        bad["tables"][1]["fields"][1]["references"] = "authors.id"
        context, result, provider = self.run_agent(self.ARCHITECTURE, json.dumps(bad), json.dumps(bad), json.dumps(MODEL))
        self.assertEqual(len(_data_model_calls(provider)), 2, "at most one retry: the valid third answer is never requested")
        self.assertIn("authors", _data_model_calls(provider)[1]["prompt"])
        spec = architecture_from_context(context)
        self.assertEqual(spec.source, "scripted", "the model's architecture is kept")
        self.assertIsNone(spec.data_model, "no partial or fabricated model")
        self.assertEqual(context.notes[BINDING_KEY], "")
        record = generation_from_notes(context.notes)
        self.assertEqual((record["status"], record["attempts"]), (UNAVAILABLE, 2))
        self.assertIn("Rejected 2 times by the data-model validation; last reason:", record["reason"])
        self.assertIn("authors", record["reason"])
        self.assertIn("No data model is available", context.notes["data_model_note"])
        self.assertIn("data model unavailable", result.detail)
        self.assertEqual(len(result.attempts), 2)
        self.assertEqual(data_model_status(context, json.loads(context.notes[ARCHITECTURE_KEY]), None).status, "absent")

    def test_the_retry_limit_cannot_be_raised(self):
        self.assertEqual(DataModelDesigner(ScriptedProvider(["x"]), attempts=5).attempts, 2)

    def test_a_cut_off_answer_counts_as_an_attempt(self):
        context, _, provider = self.run_agent(self.ARCHITECTURE, ProviderTruncated("cut"), json.dumps(MODEL))
        self.assertIn("cut off", _data_model_calls(provider)[1]["prompt"])
        self.assertEqual(generation_from_notes(context.notes)["status"], GENERATED_AFTER_RETRY)

    def test_an_unreachable_model_is_not_asked_again(self):
        context, result, provider = self.run_agent(self.ARCHITECTURE, ProviderError("Only 1.2 GB of memory is free."))
        self.assertEqual(len(_data_model_calls(provider)), 1)
        record = generation_from_notes(context.notes)
        self.assertEqual((record["status"], record["problems"]), (UNAVAILABLE, []))
        self.assertIn("could not be requested: Only 1.2 GB of memory is free.", record["reason"])
        self.assertEqual(result.attempts[-1].detail, record["reason"])

    def test_a_project_without_a_database_makes_no_extra_request(self):
        context, _, provider = self.run_agent(self.ARCHITECTURE, json.dumps(MODEL), features=(), requirement="Build a calculator")
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(_data_model_calls(provider), [])
        self.assertEqual(generation_from_notes(context.notes)["status"], NOT_REQUIRED)
        self.assertIsNone(architecture_from_context(context).data_model)

    def test_a_generated_model_becomes_stale_when_the_plan_changes(self):
        context, _, _ = self.run_agent(self.ARCHITECTURE, json.dumps(MODEL))
        spec = architecture_from_context(context)
        self.assertEqual(data_model_status(context, json.loads(context.notes[ARCHITECTURE_KEY]), spec.data_model).status, "current")
        context.plan = Plan(context.requirement, "test", [PlanStep("Build", "Something else")])
        status = data_model_status(context, json.loads(context.notes[ARCHITECTURE_KEY]), spec.data_model)
        self.assertEqual(status.status, "stale")
        self.assertIn("plan changed", status.reason)

    def test_a_damaged_generation_record_is_ignored(self):
        self.assertIsNone(generation_from_notes({GENERATION_KEY: "{not json"}))
        self.assertIsNone(generation_from_notes({GENERATION_KEY: json.dumps({"status": "excellent"})}))


class RecordedRealModelTests(unittest.TestCase):
    """Regression fixtures: the two architecture answers llama3.2:1b actually gave on 21 December 2026 for the student course request
    (recorded by a read-only replay of the Architect's request; tests/data/architect_llama3.2-1b_2026-12-21.json, unedited)."""

    @classmethod
    def setUpClass(cls):
        cls.recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
        cls.answers = [cls.recorded["attempt_1"]["answer"], cls.recorded["attempt_2"]["answer"]]

    def test_the_fixture_is_the_recorded_run(self):
        self.assertEqual(self.recorded["model"], "llama3.2:1b")
        self.assertTrue(all(json.loads(a) for a in self.answers))
        self.assertTrue(all("data_model" not in json.loads(a) for a in self.answers), "neither answer had a data-model section")

    def test_the_recorded_answers_are_still_rejected_for_their_typed_entity_fields(self):
        for answer in self.answers:
            with self.assertRaisesRegex(ArchitectureError, "An entity field must be text"):
                spec_from_dict(json.loads(answer))

    def test_the_architecture_request_no_longer_carries_the_data_model_shape_that_was_mixed_into_entities(self):
        prompt = self.recorded["attempt_2"]["prompt_tail"]
        self.assertIn('"data_model": {"tables"', prompt, "the old combined request asked for it")
        brief = TaskBrief(STUDENTS, ["database"])
        self.assertNotIn('"data_model"', build_prompt(brief, None))
        self.assertNotIn('"required": bool', build_prompt(brief, None))

    def test_the_recorded_entities_are_not_accepted_as_a_data_model(self):
        # The typed entities the model wrote look like tables, but have no primary key and use "foreign_key" instead of
        # "references". They are rejected, never repaired into a model.
        entities = json.loads(self.answers[0])["entities"]
        with self.assertRaisesRegex(DataModelError, "has no primary key"):
            model_from_dict({"tables": [{"name": e["name"], "fields": e["fields"]} for e in entities]})

    def test_with_the_recorded_answers_the_run_keeps_a_design_and_gets_its_data_model_separately(self):
        model = {"tables": [
            {"name": "students", "primary_key": ["id"], "fields": [{"name": "id", "type": "integer"}, {"name": "name", "type": "text"}, {"name": "email", "type": "text", "unique": True}]},
            {"name": "instructors", "primary_key": ["id"], "fields": [{"name": "id", "type": "integer"}, {"name": "name", "type": "text"}]},
            {"name": "courses", "primary_key": ["id"], "fields": [{"name": "id", "type": "integer"}, {"name": "title", "type": "text"},
                                                                 {"name": "instructor_id", "type": "integer", "references": "instructors.id"}]},
            {"name": "enrolments", "primary_key": ["id"], "unique": [["student_id", "course_id"]], "fields": [
                {"name": "id", "type": "integer"}, {"name": "student_id", "type": "integer", "references": "students.id"},
                {"name": "course_id", "type": "integer", "references": "courses.id"}, {"name": "enrolled_on", "type": "date"}, {"name": "status", "type": "text"}]}],
            "relationships": [{"from": "instructors", "to": "courses", "cardinality": "one-to-many", "field": "instructor_id"},
                              {"from": "students", "to": "courses", "cardinality": "many-to-many", "via": "enrolments"}]}
        agent, provider = _agent(*self.answers, json.dumps(model))
        context = _context(requirement=STUDENTS)
        result = agent.run(context)
        context.notes.update(result.notes)
        spec = architecture_from_context(context)
        self.assertEqual(spec.source, "rule-based", "the recorded architecture is still rejected, so the skeleton is used")
        self.assertIn("An entity field must be text", context.notes["architect_fallback"])
        self.assertEqual([t.name for t in spec.data_model.tables], ["students", "instructors", "courses", "enrolments"])
        self.assertEqual(generation_from_notes(context.notes)["status"], GENERATED)
        self.assertIn("Entities named so far: none; take them from the requirement", _data_model_calls(provider)[0]["prompt"])


class PipelineTests(unittest.TestCase):
    """The real Manager, agents, RunStore and Workspace; only the language model is faked."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = RunStore(Path(self.temp.name))
        self.manager = ManagerAgent(RuleBasedPlanner(), log=lambda message: None)

    def generate(self, files, model=MODEL):
        fake = FakeModel(files=files, architecture=architecture_json(file_map=files), data_model=model)
        agents = build_project_agents(self.store, RuleBasedPlanner(), mode="ollama", provider=fake, verification="review")
        context = self.manager.run_pipeline(BLOG, agents, store=self.store)
        self.assertEqual(context.status, AWAITING_APPROVAL, [(e.agent, e.status, e.detail) for e in context.events])
        self.assertIn("database", context.brief.features)
        self.assertEqual(list(self.store.workspace_dir(context.run_id).rglob("*")) if self.store.workspace_dir(context.run_id).exists() else [], [],
                         "nothing is written before the human approves the plan and the design")
        self.manager.approve(context, "A", True, "go", self.store)
        return self.manager.resume(context, agents, self.store), fake

    def review(self, context):
        return report_from_json(context.notes[REVIEW_KEY])

    def test_the_design_reaches_the_developer_and_the_reviewer_validates_the_schema_against_it(self):
        context, fake = self.generate(BLOG_FILES)
        self.assertTrue(any("Data model (the approved database design" in c for c in fake.calls if "Write the file" in c))
        report = self.review(context)
        self.assertEqual(report.database["data_model"]["status"], "current")
        self.assertEqual([f.rule for f in report.findings if f.rule.startswith("dm-")], [])

    def test_a_generated_schema_that_departs_from_the_design_is_reported(self):
        files = {**BLOG_FILES, "db/schema.sql": SCHEMA.replace("    title     TEXT    NOT NULL,\n", "").replace(" UNIQUE REFERENCES users(id)", " REFERENCES users(id)")}
        context, _ = self.generate(files)
        report = self.review(context)
        found = {(f.rule, f.certainty) for f in report.findings if f.rule.startswith("dm-")}
        self.assertEqual(found, {("dm-missing-field", "confirmed"), ("dm-unique-missing", "confirmed")})
        self.assertEqual(report.verdict, "changes_requested")


if __name__ == "__main__":
    unittest.main()
