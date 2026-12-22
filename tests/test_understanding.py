"""Task understanding (Mission 2.6 Checkpoint A): intent, evidence, follow-up detection and the capability check.

Accuracy is measured on labelled sets in tests/data/intent_cases.py. HONEST CAVEAT: the analyser's rules and every set here were
written by the same author, so these numbers show the rules are consistent with their author's judgement, not how the analyser
does on other people's prompts. The sets were written in stages (development, hold-out, two blind sets) and the stage of each is
recorded in that file."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aether.agents import PlannerAgent
from aether.capabilities import NOTE_ANALYSIS, ApprovalBlocked, Environment, assess, block_for, stored_analysis
from aether.context import AWAITING_APPROVAL
from aether.manager import ManagerAgent
from aether.planner import IntentPlanner, RuleBasedPlanner
from aether.understanding import (BUILD_NEW, EXPLAIN, EXTEND, FIX, REVIEW, UNCLEAR, ProjectDigest, analyse, analysis_from_dict, lemma,
                                  match_projects, stem, understand)
from tests.data.dev_round2 import INTENT_CASES as ROUND2
from tests.data.intent_cases import BLIND, BLIND_2, DEVELOPMENT, HOLD_OUT


def run_set(cases):
    wrong = []
    for text, expected, in_project in cases:
        got = analyse(text, has_project_context=in_project)
        if got.intent != expected:
            wrong.append((text, expected, got.intent, got.confidence))
    return wrong


class IntentAccuracyTests(unittest.TestCase):
    def check(self, name, cases, minimum):
        wrong = run_set(cases)
        accuracy = 1 - len(wrong) / len(cases)
        self.assertGreaterEqual(accuracy, minimum, f"{name}: {accuracy:.0%} < {minimum:.0%}; wrong: {wrong}")

    def test_development_set(self):
        self.check("development", DEVELOPMENT, 0.95)

    def test_hold_out_set(self):
        self.check("hold-out", HOLD_OUT, 0.95)

    def test_blind_sets(self):
        self.check("blind", BLIND, 0.95)
        self.check("blind 2", BLIND_2, 0.95)


class Round2DevelopmentTests(unittest.TestCase):
    """The round-2 'independent' set, now DEVELOPMENT data (it was seen and partly tuned on). A floor, not a claim."""

    def test_rules_only_floor(self):
        wrong = [(t, e) for t, e, c in ROUND2 if analyse(t, has_project_context=c).intent != e
                 and not (e == "unclear" and analyse(t, has_project_context=c).intent == "out_of_scope")]
        self.assertLessEqual(len(wrong), 13, wrong)   # 46/57 when written


class ExistingProjectRequestTests(unittest.TestCase):
    """The requests an imported project is asked (Checkpoint B remediation), as the user words them."""

    def test_the_standard_existing_project_requests_are_understood_as_such(self):
        for text, intent in (("Explain this project", EXPLAIN), ("Review this codebase", REVIEW), ("Find a bug in this project", FIX),
                             ("Find bugs in the tracking module", FIX), ("Look for bugs in the parser", FIX), ("Please find the bug in my code", FIX),
                             ("Extend the existing tracking feature", EXTEND), ("Understand how the tracking component works", EXPLAIN)):
            self.assertEqual(analyse(text).intent, intent, text)

    def test_finding_something_that_is_not_a_defect_is_still_a_build_request(self):
        for text in ("Find a library for parsing dates", "Find a calculator app"):
            self.assertEqual(analyse(text).intent, BUILD_NEW, text)


class OutOfScopeAndVagueTests(unittest.TestCase):
    def test_requests_that_are_not_software_are_recognised_as_such_without_a_model(self):
        for text in ("Write me a poem about autumn", "What is the capital of Australia?", "What is 12 times 9?", "Tell me a joke",
                     "Should I take the job offer or stay where I am?"):
            self.assertEqual(analyse(text).intent, "out_of_scope", text)

    def test_software_requests_with_unfamiliar_words_are_not_called_out_of_scope(self):
        for text in ("Build a habit tracker", "Why does my loop skip the last item?", "Fix the login timeout", "Explain what a mutex is"):
            self.assertNotEqual(analyse(text).intent, "out_of_scope", text)

    def test_a_pronoun_object_is_vague_not_a_build(self):
        for text in ("make it better", "Improve it", "do the thing", "fix it"):
            self.assertEqual(analyse(text, has_project_context=False).intent, UNCLEAR, text)

    def test_symptoms_and_error_names_mark_a_defect_without_a_known_verb(self):
        for text in ("IndexError: list index out of range at line 8", "It returns 500 whenever the form is empty", "The totals are wrong since the last deploy"):
            self.assertEqual(analyse(text, has_project_context=True).intent, FIX, text)

    def test_a_quality_question_is_a_review(self):
        self.assertEqual(analyse("Is this query safe from injection? SELECT * FROM t WHERE a = ' + x").intent, REVIEW)

    def test_state_of_work_questions_are_status_when_a_project_is_open(self):
        for text in ("Is the review finished?", "What did the tester say so far?", "Has anything failed?"):
            self.assertEqual(analyse(text, has_project_context=True).intent, "status_question", text)


class ReadingTests(unittest.TestCase):
    def test_every_reading_comes_with_evidence(self):
        for text, _, in_project in DEVELOPMENT:
            result = analyse(text, has_project_context=in_project)
            self.assertTrue(result.evidence, text)
            self.assertTrue(0.0 <= result.confidence <= 1.0)

    def test_the_same_verb_means_different_things_with_different_objects(self):
        self.assertEqual(analyse("Add a login page").intent, BUILD_NEW)               # nothing exists: a new thing
        self.assertEqual(analyse("Add a login page", has_project_context=True).intent, EXTEND)
        self.assertEqual(analyse("Design a website").intent, BUILD_NEW)                # design + a deliverable = make it
        self.assertEqual(analyse("Design the database schema").intent, "design_only")  # design + a design artifact

    def test_a_polite_request_is_a_request_not_a_question(self):
        self.assertEqual(analyse("Can you build a todo app?").intent, BUILD_NEW)
        self.assertEqual(analyse("How do I build a todo app?").intent, EXPLAIN)

    def test_an_ambiguous_request_is_unclear_not_guessed(self):
        for text in ("hello", "ok", "thanks!", "Do something useful"):
            self.assertEqual(analyse(text).intent, UNCLEAR, text)
        self.assertTrue(analyse("hello").open_questions)

    def test_pasted_code_or_a_trace_marks_existing_code(self):
        result = analyse('Why does this fail? Traceback (most recent call last):\n  File "app.py", line 3, in <module>')
        self.assertTrue(result.has_code_context)
        self.assertEqual(result.intent, FIX)

    def test_other_languages_are_reported_and_python_is_assumed(self):
        result = analyse("Build a React dashboard")
        self.assertEqual(result.languages, ["react"])
        self.assertTrue(any("Python" in a for a in result.assumptions) or result.languages)

    def test_a_bulleted_requirement_is_split_into_items(self):
        result = analyse("Build a shop:\n- product list\n- shopping cart\n- checkout")
        self.assertGreaterEqual(len(result.requirements), 3)

    def test_morphology(self):
        self.assertEqual(lemma("building"), "build")
        self.assertEqual(lemma("fixed"), "fix")
        self.assertEqual(lemma("makes"), "make")
        self.assertEqual(lemma("built"), "build")
        self.assertEqual(stem("expenses"), stem("expense"))
        self.assertEqual(stem("recipes"), stem("recipe"))

    def test_it_never_raises_on_odd_input(self):
        for text in ("", " ", "```", "\x00", "a" * 5000, "!!!???", "日本語のアプリを作って", "{}[]()"):
            analyse(text)
            understand(text, [])


class FollowUpTests(unittest.TestCase):
    PROJECTS = [
        ProjectDigest("p1", "Expense Tracker", ["Build an expense tracker with categories and monthly budgets"], ["database"]),
        ProjectDigest("p2", "Recipe Sharing Site", ["Make a recipe sharing website where users can log in and post recipes"], ["authentication", "web_ui"]),
        ProjectDigest("p3", "Library Management System", ["Create a library management system for a school"], ["database"]),
    ]

    def decide(self, text, context=None, projects=None):
        return understand(text, self.PROJECTS if projects is None else projects, context_project_id=context)

    def test_a_change_that_names_a_project_continues_it(self):
        result = self.decide("Add a monthly summary chart to the expense tracker")
        self.assertEqual((result.analysis.intent, result.match.decision, result.match.project_id), (EXTEND, "continue", "p1"))
        self.assertTrue(result.match.evidence)

    def test_a_fix_for_a_named_site_continues_it(self):
        result = self.decide("Fix the login bug in the recipe site")
        self.assertEqual((result.match.decision, result.match.project_id), ("continue", "p2"))

    def test_a_new_unrelated_build_starts_a_new_project_and_never_asks(self):
        for text in ("Build a to-do website", "Create a chess game", "Make a REST API for weather data"):
            self.assertEqual(self.decide(text).match.decision, "new", text)

    def test_an_explicit_request_for_a_new_project_wins_over_a_similar_name(self):
        self.assertEqual(self.decide("Build a new expense tracker project from scratch").match.decision, "new")
        self.assertEqual(understand("Build an expense tracker", self.PROJECTS, force_new=True).match.decision, "new")

    def test_the_project_in_context_is_continued(self):
        result = self.decide("Add dark mode", context="p2")
        self.assertEqual((result.match.decision, result.match.project_id), ("continue", "p2"))
        self.assertEqual(result.analysis.intent, EXTEND)

    def test_a_request_about_existing_work_with_no_clear_project_asks(self):
        result = self.decide("Debug my app")
        self.assertEqual(result.match.decision, "ask")
        self.assertGreaterEqual(len(result.match.candidates), 2)
        self.assertTrue(any(q.question for q in result.analysis.open_questions))

    def test_the_only_project_is_continued_for_a_definite_reference(self):
        result = self.decide("Fix the expense tracker crash", projects=self.PROJECTS[:1])
        self.assertEqual(result.match.decision, "continue")

    def test_with_no_projects_everything_is_new(self):
        self.assertEqual(self.decide("Review a codebase.", projects=[]).match.decision, "new")

    def test_text_similarity_alone_never_continues_a_project(self):
        # Heavy word overlap with "Recipe Sharing Site" but no name, no cue and no definite reference.
        result = self.decide("Debug the part where users log in and post recipes")
        self.assertNotEqual(result.match.decision, "continue")
        # The same words with a continuation cue and the project's name do continue it.
        again = self.decide("Also fix the login bug in the recipe sharing site")
        self.assertEqual((again.match.decision, again.match.project_id), ("continue", "p2"))

    def test_a_repeated_build_prompt_is_a_new_project_unless_it_says_it_continues_earlier_work(self):
        repeated = self.decide("Build an expense tracker with categories and monthly budgets")
        self.assertEqual(repeated.match.decision, "new")
        self.assertIn("new project", " ".join(repeated.match.evidence))
        continued = self.decide("Now also build the expense tracker's budget screen")
        self.assertEqual((continued.match.decision, continued.match.project_id), ("continue", "p1"))

    def test_two_equally_plausible_projects_ask(self):
        projects = [ProjectDigest("a", "Shop Orders Api", ["Build an orders api for a shop"]), ProjectDigest("b", "Shop Stock Api", ["Build a stock api for a shop"])]
        result = understand("Fix the shop api", projects)
        self.assertEqual(result.match.decision, "ask")
        self.assertEqual({c["project_id"] for c in result.match.candidates}, {"a", "b"})

    def test_the_analysis_survives_storage(self):
        analysis = self.decide("Add a monthly summary chart to the expense tracker").analysis
        again = analysis_from_dict(analysis.to_dict())
        self.assertEqual((again.intent, again.follow_up.decision, again.follow_up.project_id),
                         (analysis.intent, analysis.follow_up.decision, analysis.follow_up.project_id))
        self.assertEqual(analysis_from_dict({}).intent, UNCLEAR)   # a damaged note never raises


class CapabilityTests(unittest.TestCase):
    OFF = Environment()
    GENERATING = Environment(generation_enabled=True, has_architecture=True)

    def cap(self, text, env=None, in_project=False):
        analysis = analyse(text, has_project_context=in_project)
        return analysis, assess(analysis, text, env or self.OFF)

    def test_a_template_request_is_executable_by_template(self):
        _, cap = self.cap("Build a calculator with add and subtract")
        self.assertEqual((cap.executable, cap.route), (True, "template"))

    def test_a_build_without_a_template_is_not_executable_unless_generation_is_ready(self):
        _, off = self.cap("Build an expense tracker")
        self.assertFalse(off.executable)
        self.assertTrue(off.limitation and off.next_steps)
        _, on = self.cap("Build an expense tracker", self.GENERATING)
        self.assertEqual((on.executable, on.route), (True, "generate"))
        self.assertTrue(any("tested tasks" in c for c in on.caveats))   # the model's measured limit is disclosed

    def test_generation_on_without_an_architecture_is_not_a_route(self):
        _, cap = self.cap("Build an expense tracker", Environment(generation_enabled=True))
        self.assertFalse(cap.executable)

    def test_working_on_existing_code_is_not_promised_before_ingestion(self):
        for text in ("Debug my app", "Review the existing API", "Explain how the scheduler works", "Refactor the database layer"):
            analysis, cap = self.cap(text, in_project=True)
            self.assertFalse(cap.executable, text)
            self.assertIn("ingestion", cap.limitation.lower(), text)
            self.assertTrue(cap.next_steps, text)

    def test_existing_code_would_become_available_only_with_a_snapshot_and_an_agent_that_reads_it(self):
        everything = Environment(ingestion_available=True, has_ingested_project=True, agents_read_snapshots=True)
        _, cap = self.cap("Review the existing API", everything, in_project=True)
        self.assertEqual((cap.executable, cap.route), (True, "inspect"))

    def test_a_snapshot_alone_does_not_make_review_debug_or_change_executable(self):
        """Checkpoint B built ingestion, not an agent that reads a snapshot: AETHER must not claim a route it does not have."""
        for text in ("Fix the crash in the parcel lookup", "Debug my app", "Refactor the database layer", "Find and fix the bugs in this project"):
            _, cap = self.cap(text, Environment(ingestion_available=True, has_ingested_project=True, snapshot_id="s0123456789a"), in_project=True)
            self.assertFalse(cap.executable, text)
            self.assertFalse(cap.answerable, text)
            self.assertIn("s0123456789a", cap.limitation, text)   # the run is traceable to its snapshot
            self.assertIn("2.7", cap.limitation, text)
            inspect = next(r for r in cap.routes if r.key == "inspect")
            self.assertFalse(inspect.available)
            self.assertIn("no agent can read it", inspect.reason.lower())

    def test_a_review_or_a_search_for_problems_is_answered_read_only_and_never_executed(self):
        for text, kind in (("Review this project", "review"), ("Identify potential issues in this codebase", "review"), ("Find suspicious patterns in this application", "review"),
                           ("Find a bug in this project", "review"), ("Explain possible problems in the authentication module", "review"), ("Explain this project", "explain")):
            _, cap = self.cap(text, Environment(ingestion_available=True, has_ingested_project=True, snapshot_id="s0123456789a"), in_project=True)
            self.assertTrue(cap.answerable, text)
            self.assertEqual(cap.analysis_kind, kind, text)
            self.assertFalse(cap.executable, text)
            self.assertIsNone(cap.route, text)

    def test_an_extension_names_the_missing_capability_and_the_snapshot_it_is_tied_to(self):
        for text in ("Extend the tracking feature to record parcel weight", "Add a weight field to the parcel model", "Implement rate limiting for the API"):
            analysis, cap = self.cap(text, Environment(ingestion_available=True, has_ingested_project=True, snapshot_id="s0123456789a"), in_project=True)
            self.assertEqual(analysis.intent, "extend_existing", text)
            self.assertFalse(cap.executable or cap.answerable, text)
            self.assertIn("s0123456789a", cap.limitation)
            self.assertIn("edit a copy of the code", cap.limitation)
            self.assertIn(text[:30], cap.limitation, "the request is restated so the user can see how it was understood")

    def test_explaining_an_imported_project_is_answered_from_its_snapshot_not_executed(self):
        for text in ("Explain how the scheduler works", "Explain this project"):
            _, cap = self.cap(text, Environment(ingestion_available=True, has_ingested_project=True, snapshot_id="s0123456789a"), in_project=True)
            self.assertTrue(cap.answerable, text)
            self.assertFalse(cap.executable, text)       # nothing is built or changed
            self.assertIsNone(cap.route, text)
            self.assertEqual(cap.snapshot_id, "s0123456789a")
            self.assertTrue(next(r for r in cap.routes if r.key == "snapshot_report").available)

    def test_without_a_snapshot_an_explain_request_is_not_answerable(self):
        _, cap = self.cap("Explain how the scheduler works", Environment(ingestion_available=True, has_ingested_project=False), in_project=True)
        self.assertFalse(cap.answerable)
        self.assertFalse(next(r for r in cap.routes if r.key == "snapshot_report").available)

    def test_the_real_configuration_never_claims_that_agents_read_snapshots(self):
        from aether.capabilities import environment_from_config
        environment = environment_from_config(has_ingested_project=True)
        self.assertTrue(environment.ingestion_available)
        self.assertFalse(environment.agents_read_snapshots)

    def test_a_calculator_review_is_not_treated_as_building_a_calculator(self):
        analysis, cap = self.cap("Review my calculator app for bugs")
        self.assertEqual(analysis.intent, REVIEW)
        self.assertFalse(cap.executable)

    def test_other_stacks_are_a_caveat_not_a_silent_substitution(self):
        _, cap = self.cap("Build a calculator in Java")
        self.assertTrue(any("java" in c.lower() for c in cap.caveats))

    def test_every_route_says_why(self):
        _, cap = self.cap("Build an expense tracker")
        self.assertEqual({r.key for r in cap.routes}, {"template", "generate", "inspect", "engineer", "modify", "snapshot_report", "design"})
        self.assertTrue(all(r.reason for r in cap.routes))


class ManagerIntegrationTests(unittest.TestCase):
    """The Manager itself understands and assesses every request; the brief carries it to the Planner, and the approval guard uses it."""

    def run_manager(self, text, analysis=None):
        manager = ManagerAgent(IntentPlanner(RuleBasedPlanner()), log=lambda message: None, analysis=analysis)
        return manager.run_pipeline(text, [PlannerAgent(manager.planner)]), manager

    def test_the_brief_carries_the_interpretation_to_the_planner(self):
        context, _ = self.run_manager("Fix the crash in my calculator when dividing by zero")
        brief = context.brief
        self.assertEqual(brief.intent, "fix_defect")
        self.assertGreater(brief.intent_confidence, 0.5)
        self.assertFalse(brief.capability["executable"])
        self.assertTrue(brief.capability["limitation"])
        self.assertTrue(any("reproduce" in step.description.lower() for step in context.plan.steps))   # planned from the intent
        self.assertIn("understood as fix_defect", next(e for e in context.events if e.action == "Understand requirement").detail)
        self.assertEqual(stored_analysis(context).intent, "fix_defect")

    def test_a_build_request_is_planned_as_before(self):
        context, _ = self.run_manager("A command-line calculator for basic arithmetic")
        self.assertEqual(context.brief.intent, "build_new")
        self.assertTrue(context.brief.capability["executable"])
        self.assertTrue(any("technology stack" in step.description.lower() for step in context.plan.steps))
        self.assertIsNone(block_for(context))

    def test_a_supplied_analysis_is_what_the_manager_uses(self):
        analysis = understand("Add dark mode", [ProjectDigest("p1", "Notes App", ["Build a notes app"])], context_project_id="p1").analysis
        context, _ = self.run_manager("Add dark mode", analysis)
        self.assertEqual((context.brief.intent, context.brief.project_id), ("extend_existing", "p1"))

    def test_every_new_request_is_assessed_and_unsupported_or_unclear_ones_are_blocked(self):
        debug, _ = self.run_manager("Debug my app")
        self.assertEqual(block_for(debug).kind, "unsupported")
        vague, _ = self.run_manager("hello")
        self.assertEqual(block_for(vague).kind, "clarification")
        self.assertTrue(block_for(vague).next_steps)

    def test_the_manager_refuses_to_approve_a_blocked_run_and_records_nothing(self):
        context, manager = self.run_manager("Review my codebase for security problems")
        context.status = AWAITING_APPROVAL
        with self.assertRaises(ApprovalBlocked) as raised:
            manager.approve(context, "A", True)
        self.assertEqual(raised.exception.block.kind, "unsupported")
        self.assertEqual(context.approvals, [])
        self.assertEqual(context.status, AWAITING_APPROVAL)
        manager.approve(context, "A", False)   # rejecting is always allowed

    def test_a_historical_run_without_an_analysis_keeps_its_old_behaviour(self):
        context, _ = self.run_manager("Debug my app")
        context.notes.pop(NOTE_ANALYSIS)
        self.assertIsNone(block_for(context))      # made before Mission 2.6: not blocked by a guard it never had
        context.notes[NOTE_ANALYSIS] = "{damaged"
        self.assertIsNone(block_for(context))      # a damaged note reads as historical rather than crashing

    def test_the_understanding_survives_saving_and_an_unchanged_brief_saves_as_before(self):
        from aether.context import ProjectContext
        context, _ = self.run_manager("Fix the crash in my calculator when dividing by zero")
        again = ProjectContext.from_dict(context.to_dict())
        self.assertEqual((again.brief.intent, again.brief.capability["executable"]), ("fix_defect", False))
        plain, _ = self.run_manager("A command-line calculator for basic arithmetic")
        plain.brief.capability, plain.brief.requirements = {}, []
        plain.brief.intent_confidence = 1.0
        self.assertEqual(set(plain.to_dict()["brief"]), {"requirement", "features"})

    def test_an_old_saved_brief_still_loads_with_defaults(self):
        from aether.models import TaskBrief
        from aether.schema import brief_from_dict
        brief = brief_from_dict({"requirement": "x", "features": []}, "brief", [])
        self.assertEqual((brief.intent, brief.intent_confidence, brief.capability), ("build_new", 1.0, {}))
        self.assertIsInstance(brief, TaskBrief)


if __name__ == "__main__":
    unittest.main()
