"""Requirement coverage: the Architect's design is checked against what the user's ORIGINAL request states (aether/coverage.py).

The regression tests use the architecture answer actually captured from run 0237b0853a51 (llama3.2:1b, 21 December 2026):
tests/data/architect_llama3.2-1b_run0237b0853a51_evidence.json is a byte-identical copy of that run's model_evidence.json.
The answer is read from it exactly as recorded; nothing is reconstructed. Where a test needs a CORRECTED answer, it is made
by the test from the recorded one and labelled as such: it stands for what a model might answer, not for anything recorded.
"""

import copy
import json
import unittest
from pathlib import Path

from aether.architect import (
    GENERATION_KEY, NOTES_KEY, ArchitectAgent, ArchitectureError, DataModelDesigner, FallbackArchitect, LLMArchitect,
    RuleBasedArchitect, _extract_json, architecture_from_context, build_prompt, spec_from_dict,
)
from aether.context import DONE, ProjectContext
from aether.coverage import (
    COVERED, MISSING, NOTES_KEY as COVERAGE_KEY, PARTIAL, UNCLEAR, check_coverage, correction_text, extract_requirements,
    report_from_json,
)
from aether.data_model import model_from_dict
from aether.database_review import check_against_model, review_database
from aether.llm import ProviderUnavailable, ScriptedProvider
from aether.model_evidence import summary_lines
from aether.models import Plan, PlanStep, TaskBrief
from aether2_support import architecture_json

FIXTURE = Path(__file__).parent / "data" / "architect_llama3.2-1b_run0237b0853a51_evidence.json"
FIXTURE_SHA256 = "f9591048bf6b4bc5d189d316c5461c678c0ea3fe4dd6763e575c84eca32d246d"
STUDENTS = ("Build a student course management application with students, courses, instructors and course enrolments. Students "
            "can enrol in multiple courses, instructors can teach multiple courses, and each enrolment should record its date "
            "and status.")


def recorded(request: str, attempt: int = 1) -> str:
    """One raw answer from the recorded run, exactly as stored."""
    evidence = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return next(c["response"] for c in evidence["calls"] if c["request"] == request and c["attempt"] == attempt)


def recorded_architecture():
    return spec_from_dict(_extract_json(recorded("architecture")), "ollama:llama3.2:1b")


def corrected_answer() -> str:
    """MADE BY THIS TEST from the recorded answer: the two missing requirements added, everything else kept."""
    data = json.loads(recorded("architecture"))
    for entity in data["entities"]:
        if entity["name"] == "Enrolment":
            entity["fields"].append("enrolment_date")
    data["entities"].append({"name": "CourseInstructor", "fields": ["id", "course_id", "instructor_id"]})
    return json.dumps(data)


def by_text(report) -> dict:
    return {i.text: i for i in report.items}


def _context(requirement=STUDENTS, features=("database",)):
    context = ProjectContext.new(requirement)
    context.brief = TaskBrief(context.requirement, list(features))
    context.plan = Plan(context.requirement, "test", [PlanStep("Build", "Write it")])
    return context


class RecordedRun0237Tests(unittest.TestCase):
    """The captured answer from run 0237b0853a51."""

    def test_the_fixture_is_the_untouched_capture(self):
        import hashlib
        self.assertEqual(hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), FIXTURE_SHA256)
        evidence = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual((evidence["run_id"], [(c["request"], c["attempt"], c["outcome"]) for c in evidence["calls"]]),
                         ("0237b0853a51", [("architecture", 1, "accepted"), ("data_model", 1, "rejected"), ("data_model", 2, "rejected")]))

    def test_the_requirements_of_the_request_are_extracted(self):
        found = {(r.kind, r.text) for r in extract_requirements(STUDENTS, ["database"])}
        self.assertEqual(found, {
            ("entity", "Data about students"), ("entity", "Data about courses"), ("entity", "Data about instructors"),
            ("entity", "Data about course enrolments"),
            ("relationship", "Students can enrol in multiple courses"), ("relationship", "Instructors can teach multiple courses"),
            ("field", "Enrolment: date"), ("field", "Enrolment: status")})

    def test_the_missing_enrolment_date_and_instructor_course_relationship_are_detected(self):
        report = check_coverage(extract_requirements(STUDENTS, ["database"]), recorded_architecture())
        items = by_text(report)
        self.assertEqual(items["Enrolment: date"].status, MISSING)
        self.assertEqual(items["Instructors can teach multiple courses"].status, MISSING)
        self.assertEqual(sorted(i.text for i in report.missing_critical), ["Enrolment: date", "Instructors can teach multiple courses"])
        self.assertFalse(report.complete)

    def test_what_the_recorded_design_does_cover_is_named(self):
        items = by_text(check_coverage(extract_requirements(STUDENTS, ["database"]), recorded_architecture()))
        self.assertEqual({t: (i.status, i.satisfied_by) for t, i in items.items() if i.status == COVERED}, {
            "Data about students": (COVERED, "entity Student"), "Data about courses": (COVERED, "entity Course"),
            "Data about instructors": (COVERED, "entity Instructor"), "Data about course enrolments": (COVERED, "entity Enrolment"),
            "Students can enrol in multiple courses": (COVERED, "entity Enrolment links both"),
            "Enrolment: status": (COVERED, "entity Enrolment.status")})

    def test_the_correction_names_exactly_the_missing_requirements(self):
        text = correction_text(check_coverage(extract_requirements(STUDENTS, ["database"]), recorded_architecture()))
        self.assertIn("- Enrolment: date", text)
        self.assertIn("- Instructors can teach multiple courses", text)
        self.assertNotIn("Students can enrol", text)
        self.assertNotIn("is not stated", text, "what the request leaves open is for the user, not an instruction to the model")

    def test_the_recorded_answer_now_gets_a_focused_correction_and_the_corrected_design_is_kept(self):
        provider = ScriptedProvider([recorded("architecture"), corrected_answer()])
        architect = LLMArchitect(provider)
        spec = architect.design(TaskBrief(STUDENTS, ["database"]), None)
        self.assertEqual(len(provider.calls), 2)
        retry = provider.calls[1]["prompt"]
        self.assertIn("Your previous design:", retry)
        self.assertIn(recorded("architecture")[:200], retry, "the previous design is quoted so the rest can be kept")
        self.assertIn("- Enrolment: date", retry)
        self.assertIn("- Instructors can teach multiple courses", retry)
        self.assertIn("CourseInstructor", [e.name for e in spec.entities])
        self.assertTrue(check_coverage(extract_requirements(STUDENTS, ["database"]), spec).complete)
        self.assertEqual([(c.attempt, c.outcome, c.failure_stage) for c in architect.calls],
                         [(1, "rejected", "coverage"), (2, "accepted", None)])

    def test_both_recorded_data_model_answers_are_still_rejected(self):
        from aether.data_model import DataModelError
        for attempt in (1, 2):
            with self.assertRaises(DataModelError):
                model_from_dict(json.loads(recorded("data_model", attempt)))


class ExtractionTests(unittest.TestCase):
    def test_fields_listed_with_commas_are_all_found(self):
        found = [r.text for r in extract_requirements("A command-line expense tracker. Each expense has an amount, a category and a date.")]
        self.assertEqual([t for t in found if t.startswith("Expense:")], ["Expense: amount", "Expense: category", "Expense: date"])

    def test_explicit_technology_constraints_are_found(self):
        ids = {r.id for r in extract_requirements("A command-line tool using only the standard library. Do not use Flask. Store it in SQLite.")}
        self.assertTrue({"constraint:stdlib", "constraint:avoid:flask", "constraint:use:sqlite", "interface:cli_app"} <= ids, ids)

    def test_nothing_is_invented_from_an_ambiguous_request(self):
        requirements = extract_requirements("Build an app that stores data in a database.", ["database"])
        self.assertEqual([(r.kind, r.subject) for r in requirements], [("entity", [])])
        report = check_coverage(requirements, RuleBasedArchitect().design(TaskBrief("x", ["database"]), None))
        self.assertEqual(report.items[0].status, UNCLEAR)
        self.assertIn("does not name the data", report.items[0].detail)

    def test_an_open_question_is_reported_with_the_requirement(self):
        items = by_text(check_coverage(extract_requirements(STUDENTS, ["database"]), recorded_architecture()))
        self.assertIn("Whether one course can relate to more than one instructor is not stated.",
                      items["Instructors can teach multiple courses"].detail)

    def test_british_and_american_spellings_match(self):
        spec = spec_from_dict(json.loads(architecture_json(entities=[{"name": "Enrollment", "fields": ["id", "enrollment_date"]}])))
        items = by_text(check_coverage(extract_requirements("Each enrolment should record its date."), spec))
        self.assertEqual(items["Enrolment: date"].status, COVERED)


class CheckTests(unittest.TestCase):
    def spec(self, **overrides):
        return spec_from_dict(json.loads(architecture_json(**overrides)), "test")

    def test_a_complete_architecture_is_complete(self):
        spec = spec_from_dict(_extract_json(corrected_answer()), "test")
        report = check_coverage(extract_requirements(STUDENTS, ["database"]), spec)
        self.assertTrue(report.complete)
        self.assertEqual((report.count(COVERED), report.count(MISSING), report.count(PARTIAL)), (8, 0, 0))

    def test_a_missing_required_field_is_reported(self):
        spec = self.spec(entities=[{"name": "Expense", "fields": ["amount", "category"]}])
        items = by_text(check_coverage(extract_requirements("Each expense has an amount, a category and a date."), spec))
        self.assertEqual([items[f"Expense: {f}"].status for f in ("amount", "category", "date")], [COVERED, COVERED, MISSING])

    def test_a_similar_field_is_only_partially_covered(self):
        spec = self.spec(entities=[{"name": "Expense", "fields": ["name"]}])
        item = by_text(check_coverage(extract_requirements("Each expense has a category name."), spec))["Expense: category name"]
        self.assertEqual((item.status, item.satisfied_by), (PARTIAL, "entity Expense.name"))

    def test_a_missing_relationship_and_a_one_sided_one(self):
        requirements = extract_requirements("Authors can write multiple books.")
        missing = self.spec(entities=[{"name": "Author", "fields": ["id"]}, {"name": "Book", "fields": ["id", "title"]}])
        self.assertEqual(check_coverage(requirements, missing).items[-1].status, MISSING)
        covered = self.spec(entities=[{"name": "Author", "fields": ["id"]}, {"name": "Book", "fields": ["id", "author_id"]}])
        self.assertEqual((check_coverage(requirements, covered).items[-1].status, check_coverage(requirements, covered).items[-1].satisfied_by),
                         (COVERED, "entity Book.author_id"))
        wrong_way = self.spec(entities=[{"name": "Author", "fields": ["id", "book_id"]}, {"name": "Book", "fields": ["id"]}])
        item = check_coverage(requirements, wrong_way).items[-1]
        self.assertEqual(item.status, PARTIAL)
        self.assertIn("only one book for each author", item.detail)

    def test_a_standard_library_request_flags_flask_and_sqlalchemy(self):
        requirements = extract_requirements("Build it with the standard library only.")
        item = check_coverage(requirements, recorded_architecture()).items[0]
        self.assertEqual((item.kind, item.status, item.critical), ("constraint", MISSING, True))
        for name in ("Flask", "SQLAlchemy", "flask_sqlalchemy"):
            self.assertIn(name, item.detail)
        self.assertEqual(check_coverage(requirements, self.spec()).items[0].status, COVERED)

    def test_an_avoided_or_required_technology(self):
        avoid = check_coverage(extract_requirements("Do not use Flask."), recorded_architecture()).items[0]
        self.assertEqual((avoid.status, avoid.detail), (MISSING, "Not respected: the design uses flask."))
        use = check_coverage(extract_requirements("Store everything using SQLite."), self.spec()).items[0]
        self.assertEqual(use.status, MISSING)
        self.assertEqual(check_coverage(extract_requirements("Store everything using SQLite."),
                                        self.spec(stack=["Python 3", "sqlite3"])).items[0].status, COVERED)

    def test_the_wrong_kind_of_application(self):
        item = check_coverage(extract_requirements("Build a website for recipes."), self.spec()).items[-1]
        self.assertEqual((item.kind, item.status, item.detail), ("interface", MISSING, "The design is a cli app."))

    def test_a_capability_is_never_called_missing(self):
        items = check_coverage(extract_requirements("Users can export reports to spreadsheets."), self.spec()).items
        self.assertEqual([(i.kind, i.status) for i in items], [("capability", UNCLEAR)])
        self.assertFalse(items[0].critical)

    def test_a_non_database_project(self):
        requirements = extract_requirements("Build a command-line calculator that adds two numbers.", [])
        self.assertEqual([r.kind for r in requirements], ["interface"])
        report = check_coverage(requirements, self.spec())
        self.assertTrue(report.complete)
        self.assertEqual(report.checked_against, "architecture")

    def test_the_data_model_can_cover_what_the_architecture_left_out(self):
        model = model_from_dict({"tables": [
            {"name": "enrolments", "entity": "Enrolment", "primary_key": ["id"], "fields": [
                {"name": "id", "type": "integer"}, {"name": "enrolled_on", "type": "date"}]}]})
        report = check_coverage(extract_requirements("Each enrolment should record its date."), self.spec(), model)
        self.assertEqual((report.items[-1].status, report.items[-1].satisfied_by), (COVERED, "data-model table enrolments.enrolled_on"))
        self.assertEqual(report.checked_against, "architecture and data model")

    def test_a_data_model_relationship_covers_a_stated_one(self):
        model = model_from_dict({"tables": [
            {"name": "instructors", "entity": "Instructor", "primary_key": ["id"], "fields": [{"name": "id", "type": "integer"}]},
            {"name": "courses", "entity": "Course", "primary_key": ["id"], "fields": [
                {"name": "id", "type": "integer"}, {"name": "instructor_id", "type": "integer", "references": "instructors.id"}]}],
            "relationships": [{"from": "instructors", "to": "courses", "cardinality": "one-to-many", "field": "instructor_id"}]})
        item = check_coverage(extract_requirements("Instructors can teach multiple courses."), self.spec(entities=[]), model).items[-1]
        self.assertEqual((item.status, item.satisfied_by), (COVERED, "data-model relationship instructors one-to-many courses"))

    def test_a_stored_report_round_trips_and_a_damaged_one_is_refused(self):
        report = check_coverage(extract_requirements(STUDENTS, ["database"]), recorded_architecture())
        again = report_from_json(report.to_json())
        self.assertEqual([(i.text, i.status) for i in again.items], [(i.text, i.status) for i in report.items])
        for damaged in ("", "{", '{"items": [{"id": "x"}]}', json.dumps({"items": [{**vars(report.items[0]), "status": "fine"}]})):
            self.assertIsNone(report_from_json(damaged))


class CorrectionTests(unittest.TestCase):
    BRIEF = TaskBrief(STUDENTS, ["database"])

    def test_the_prompt_lists_the_stated_requirements(self):
        prompt = build_prompt(self.BRIEF, None, requirements=extract_requirements(STUDENTS, ["database"]))
        self.assertIn("Stated in the requirement (the design must cover every one):", prompt)
        self.assertIn("- Enrolment: date", prompt)
        self.assertIn("- Instructors can teach multiple courses", prompt)
        self.assertNotIn("Stated in the requirement", build_prompt(TaskBrief("Make something nice", []), None, requirements=[]))

    def test_a_complete_first_answer_needs_one_request(self):
        provider = ScriptedProvider([corrected_answer()])
        architect = LLMArchitect(provider)
        architect.design(self.BRIEF, None)
        self.assertEqual((len(provider.calls), architect.correction), (1, ""))

    def test_the_retry_limit_is_unchanged_when_the_correction_is_still_incomplete(self):
        provider = ScriptedProvider([recorded("architecture")])   # the same incomplete answer every time
        architect = LLMArchitect(provider)
        spec = architect.design(self.BRIEF, None)
        self.assertEqual(len(provider.calls), 2, "at most one correction: the limit of 2 attempts is kept")
        self.assertFalse(check_coverage(extract_requirements(STUDENTS, ["database"]), spec).complete)
        self.assertEqual([(c.outcome, c.failure_stage) for c in architect.calls], [("rejected", "coverage"), ("accepted", "coverage")])

    def test_a_failed_correction_keeps_the_valid_design(self):
        for second in ("not json at all", json.dumps({"app_type": "nonsense"})):
            provider = ScriptedProvider([recorded("architecture"), second])
            architect = LLMArchitect(provider)
            spec = architect.design(self.BRIEF, None)
            self.assertEqual([e.name for e in spec.entities], ["Student", "Course", "Instructor", "Enrolment"])
            self.assertEqual([(c.outcome, c.failure_stage) for c in architect.calls][0], ("accepted", "coverage"))
            lines = summary_lines({"calls": [vars(c) for c in architect.calls]})
            self.assertIn("architecture: attempt 1 kept; the correction that followed was not better", lines)

    def test_an_unreachable_model_during_the_correction_keeps_the_valid_design(self):
        class Flaky(ScriptedProvider):
            def complete(self, system, prompt, **kwargs):
                if self.calls:
                    raise ProviderUnavailable("Ollama could not be reached.")
                return super().complete(system, prompt, **kwargs)
        architect = LLMArchitect(Flaky([recorded("architecture")]))
        self.assertEqual(len(architect.design(self.BRIEF, None).entities), 4)
        self.assertEqual([(c.outcome, c.failure_stage) for c in architect.calls], [("accepted", "coverage"), ("failed", "model_unreachable")])

    def test_a_worse_correction_is_not_kept(self):
        worse = json.loads(recorded("architecture"))
        worse["entities"] = worse["entities"][:1]
        architect = LLMArchitect(ScriptedProvider([recorded("architecture"), json.dumps(worse)]))
        self.assertEqual(len(architect.design(self.BRIEF, None).entities), 4)
        self.assertEqual([(c.outcome, c.failure_stage) for c in architect.calls], [("accepted", "coverage"), ("rejected", "coverage")])

    def test_one_attempt_means_no_correction(self):
        provider = ScriptedProvider([recorded("architecture")])
        LLMArchitect(provider, attempts=1).design(self.BRIEF, None)
        self.assertEqual(len(provider.calls), 1)

    def test_an_invalid_first_answer_still_gets_the_ordinary_retry(self):
        provider = ScriptedProvider(["not json", recorded("architecture")])
        architect = LLMArchitect(provider)
        architect.design(self.BRIEF, None)
        self.assertEqual(len(provider.calls), 2)
        self.assertIn("Your previous answer was rejected", provider.calls[1]["prompt"])
        self.assertEqual([(c.outcome, c.failure_stage) for c in architect.calls], [("rejected", "parse"), ("accepted", "coverage")])

    def test_nothing_valid_still_fails(self):
        with self.assertRaises(ArchitectureError):
            LLMArchitect(ScriptedProvider(["not json"])).design(self.BRIEF, None)


class AgentTests(unittest.TestCase):
    def run_agent(self, agent, context=None):
        context = context or _context()
        result = agent.run(context)
        context.notes.update(result.notes)
        return context, result

    def test_the_report_is_stored_and_the_gaps_are_shown_in_the_summary(self):
        provider = ScriptedProvider([recorded("architecture")])   # also answers the data-model request: rejected twice
        context, result = self.run_agent(ArchitectAgent(LLMArchitect(provider), data_modeler=DataModelDesigner(provider)))
        self.assertEqual(result.status, DONE)
        self.assertIn("requirements: 6 of 8 covered, 2 missing", result.detail)
        report = report_from_json(context.notes[COVERAGE_KEY])
        self.assertEqual(sorted(i.text for i in report.missing_critical), ["Enrolment: date", "Instructors can teach multiple courses"])
        self.assertIn("- Enrolment: date", report.correction)
        self.assertEqual(result.attempts[0].action, "Cover the requirements stated in the request (correction asked for)")
        self.assertIn("Enrolment: date", result.attempts[0].detail)

    def test_the_original_request_is_the_source_of_truth_not_the_plan(self):
        context = _context()
        context.plan = Plan("Something else entirely", "test", [PlanStep("Build", "A calculator")])
        context, _ = self.run_agent(ArchitectAgent(LLMArchitect(ScriptedProvider([corrected_answer()]))), context)
        self.assertTrue(report_from_json(context.notes[COVERAGE_KEY]).complete)

    def test_the_data_model_is_part_of_the_final_check(self):
        model = {"data_model": {"tables": [
            {"name": "enrolments", "entity": "Enrolment", "primary_key": ["id"], "fields": [
                {"name": "id", "type": "integer"}, {"name": "enrolled_on", "type": "date"}]}]}}

        class Both(ScriptedProvider):
            def complete(self, system, prompt, **kwargs):
                self.calls.append({"system": system, "prompt": prompt, "json_mode": kwargs.get("json_mode")})
                return json.dumps(model) if "Design the database for this project" in prompt else recorded("architecture")
        provider = Both([])
        context, _ = self.run_agent(ArchitectAgent(LLMArchitect(provider), data_modeler=DataModelDesigner(provider)))
        report = report_from_json(context.notes[COVERAGE_KEY])
        self.assertEqual(report.checked_against, "architecture and data model")
        self.assertEqual(by_text(report)["Enrolment: date"].satisfied_by, "data-model table enrolments.enrolled_on")
        self.assertEqual(by_text(report)["Instructors can teach multiple courses"].status, MISSING)
        self.assertIsNotNone(architecture_from_context(context).data_model)
        self.assertEqual(json.loads(context.notes[GENERATION_KEY])["status"], "generated")

    def test_the_database_reviewer_still_compares_against_the_data_model(self):
        model = model_from_dict({"tables": [{"name": "enrolments", "entity": "Enrolment", "primary_key": ["id"], "fields": [
            {"name": "id", "type": "integer"}, {"name": "enrolled_on", "type": "date"}]}]})
        review = review_database({"app/storage.py": "import sqlite3\nSCHEMA = 'CREATE TABLE enrolments (id INTEGER PRIMARY KEY)'\n"})
        findings = check_against_model(review, model)
        self.assertTrue(any("enrolled_on" in str(f) for f in findings), findings)

    def test_the_rule_based_architect_reports_gaps_and_invents_nothing(self):
        context, result = self.run_agent(ArchitectAgent(RuleBasedArchitect()))
        spec = architecture_from_context(context)
        self.assertEqual(spec.entities, [])
        report = report_from_json(context.notes[COVERAGE_KEY])
        self.assertEqual({i.kind for i in report.missing_critical}, {"entity", "field", "relationship"})
        self.assertEqual(report.correction, "", "only a model is asked for a correction")
        self.assertIn("requirements: 0 of 8 covered, 8 missing (rule-based)", result.detail)

    def test_a_fallback_after_a_correction_does_not_claim_the_correction(self):
        architect = FallbackArchitect(LLMArchitect(ScriptedProvider([recorded("architecture"), "not json"])), RuleBasedArchitect())
        architect.primary.design = lambda *a: (_ for _ in ()).throw(ArchitectureError("model gone"))
        context, _ = self.run_agent(ArchitectAgent(architect))
        self.assertEqual(report_from_json(context.notes[COVERAGE_KEY]).correction, "")

    def test_a_non_database_project_has_no_data_model_and_still_a_report(self):
        context = _context("Build a command-line calculator that adds two numbers.", features=())
        context, result = self.run_agent(ArchitectAgent(LLMArchitect(ScriptedProvider([architecture_json()]))), context)
        report = report_from_json(context.notes[COVERAGE_KEY])
        self.assertTrue(report.complete)
        self.assertEqual(report.checked_against, "architecture")
        self.assertIsNone(architecture_from_context(context).data_model)
        self.assertIn("requirements: 1 of 1 covered", result.detail)

    def test_a_note_from_an_older_run_is_not_required(self):
        context, _ = self.run_agent(ArchitectAgent(RuleBasedArchitect()))
        del context.notes[COVERAGE_KEY]
        self.assertIsNotNone(architecture_from_context(context))


class ApiViewTests(unittest.TestCase):
    def test_the_architecture_view_carries_the_summary(self):
        from aether_api.presenters import architecture_view
        context, _ = AgentTests().run_agent(ArchitectAgent(LLMArchitect(ScriptedProvider([recorded("architecture")]))))
        view = architecture_view(context).requirement_coverage
        self.assertEqual((view.complete, view.covered, view.partial, view.missing, view.unclear), (False, 6, 0, 2, 0))
        self.assertEqual(sorted(i.text for i in view.items if i.critical), ["Enrolment: date", "Instructors can teach multiple courses"])
        self.assertTrue(view.correction.startswith("Your design is valid but does not cover"))

    def test_an_older_or_damaged_report_is_not_shown_as_complete(self):
        from aether_api.presenters import architecture_view
        context, _ = AgentTests().run_agent(ArchitectAgent(RuleBasedArchitect()))
        for value in (None, "{damaged"):
            notes = copy.deepcopy(context.notes)
            if value is None:
                notes.pop(COVERAGE_KEY)
            else:
                notes[COVERAGE_KEY] = value
            context.notes = notes
            self.assertIsNone(architecture_view(context).requirement_coverage)


if __name__ == "__main__":
    unittest.main()
