"""The local model's second opinion (Mission 2.6 Checkpoint A, round 3): strict parsing, the combination policy, failure behaviour and
the safety rule that a model's reading can never lead to execution. A scripted provider stands in for the model; nothing is contacted."""

import json
import threading
import time
import unittest

try:
    from api_support import API
    from test_api_projects import ORIGIN, ProjectApiTestCase
except ImportError:
    from tests.api_support import API
    from tests.test_api_projects import ORIGIN, ProjectApiTestCase

from aether.agents import PlannerAgent
from aether.capabilities import block_for, stored_analysis
from aether.context import RunStore
from aether.intent_model import (ModelOpinion, ask_model, ask_software, combine, get_opinion, needs_opinion, parse_opinion,
                                 understand_with_opinion)
from aether.llm import LLMProvider, ProviderError, ScriptedProvider
from aether.manager import ManagerAgent
from aether.planner import IntentPlanner, RuleBasedPlanner
from aether.projects import ProjectStore
from aether.understanding import OUT_OF_SCOPE, UNCLEAR, analyse, understand


def answer(intent, requirements=()):
    return json.dumps({"intent": intent, "requirements": list(requirements)})


def software(value):
    return json.dumps({"software": value})


def opinion_of(intent, requirements=()):
    return ModelOpinion(intent, list(requirements))


class ParsingTests(unittest.TestCase):
    def test_a_valid_answer_is_read_even_with_text_around_it(self):
        opinion = parse_opinion('Sure! {"intent": "fix_defect", "requirements": ["stop the crash"]} hope that helps')
        self.assertEqual((opinion.intent, opinion.requirements), ("fix_defect", ["stop the crash"]))

    def test_anything_else_is_discarded(self):
        for bad in ("", "no json", "{}", '{"intent": "delete_everything"}', '{"intent": 5}', '["fix_defect"]', '{"intent": "fix_defect"',
                    None, 12, '{"intent": "Fix_Defect"}'):
            self.assertIsNone(parse_opinion(bad), bad)

    def test_requirements_are_bounded_and_typed(self):
        opinion = parse_opinion(json.dumps({"intent": "build_new", "requirements": ["a" * 500] + list("bcdefghij") + [{"x": 1}, None]}))
        self.assertLessEqual(len(opinion.requirements), 6)
        self.assertTrue(all(len(r) <= 160 for r in opinion.requirements))
        self.assertEqual(parse_opinion('{"intent": "explain", "requirements": "oops"}').requirements, [])


class FailureTests(unittest.TestCase):
    def test_a_provider_error_is_no_opinion(self):
        self.assertIsNone(ask_model(ScriptedProvider([ProviderError("down")]), "something odd"))
        self.assertIsNone(ask_software(ScriptedProvider([ProviderError("down")]), "something odd"))
        self.assertIsNone(get_opinion(ScriptedProvider([ProviderError("down")]), "something odd"))

    def test_a_garbled_answer_is_no_opinion(self):
        self.assertIsNone(ask_model(ScriptedProvider(["I think it is a build"]), "something odd"))
        for bad in ("yes", "{}", '{"software": "yes"}', '{"software": null}', "[true]"):
            self.assertIsNone(ask_software(ScriptedProvider([bad]), "something odd"), bad)

    def test_a_software_no_stops_after_one_cheap_call(self):
        provider = ScriptedProvider([software(False), answer("review")])
        self.assertEqual(get_opinion(provider, "Compose something lovely").intent, OUT_OF_SCOPE)
        self.assertEqual(len(provider.calls), 1)
        provider = ScriptedProvider([software(True), answer("review")])
        self.assertEqual(get_opinion(provider, "look at this thing").intent, "review")
        self.assertEqual(len(provider.calls), 2)

    def test_a_stalled_model_is_abandoned_at_the_deadline(self):
        gate = threading.Event()

        class Stalled(LLMProvider):
            def complete(self, system, prompt, **kw):
                gate.wait(5)
                return answer("explain")

        started = time.monotonic()
        self.assertIsNone(ask_model(Stalled(), "something odd", timeout=0.3))
        self.assertLess(time.monotonic() - started, 2)
        gate.set()

    def test_with_no_provider_the_result_is_exactly_the_rules(self):
        for text in ("Debug my app", "hello", "Build a calculator"):
            self.assertEqual(understand_with_opinion(text, []).analysis.to_dict(), understand(text, []).analysis.to_dict())

    def test_the_model_is_not_asked_when_the_rules_are_sure(self):
        provider = ScriptedProvider([software(False)])
        result = understand_with_opinion("Build a calculator with add and subtract", [], provider=provider)
        self.assertEqual((result.analysis.intent, result.analysis.source), ("build_new", "rules"))
        self.assertEqual(provider.calls, [])

    def test_a_failed_model_leaves_the_rules_reading(self):
        provider = ScriptedProvider([ProviderError("down")])
        result = understand_with_opinion("hello", [], provider=provider)
        self.assertEqual((result.analysis.intent, result.analysis.source), (UNCLEAR, "rules"))


class PolicyTests(unittest.TestCase):
    def test_an_unclear_request_can_get_a_model_suggestion_that_is_only_ever_a_question(self):
        analysis = analyse("the flux capacitor keeps misbehaving")      # rules find no action
        self.assertTrue(needs_opinion(analysis))
        combined = combine(analysis, opinion_of("fix_defect", ["stop the misbehaviour"]))
        self.assertEqual((combined.intent, combined.source), ("fix_defect", "model"))
        self.assertLessEqual(combined.confidence, 0.7)
        self.assertTrue(combined.open_questions and "confirm" in combined.open_questions[0].why)
        self.assertIn("second opinion", " ".join(combined.evidence))

    def test_not_software_is_adopted_unless_the_rules_found_software_evidence(self):
        adopted = combine(analyse("Compose something lovely for the evening"), opinion_of(OUT_OF_SCOPE))
        self.assertEqual((adopted.intent, adopted.source), (OUT_OF_SCOPE, "model"))
        guarded = combine(analyse("Compose something lovely for the evening", has_project_context=True), opinion_of(OUT_OF_SCOPE),
                          has_project_context=True)
        self.assertNotEqual(guarded.intent, OUT_OF_SCOPE)   # a project in context is software evidence: the model cannot overrule it
        pasted = combine(analyse('Look at this: File "a.py", line 3, in <module>'), opinion_of(OUT_OF_SCOPE))
        self.assertNotEqual(pasted.intent, OUT_OF_SCOPE)

    def test_the_rules_keep_a_weak_reading_the_model_disagrees_with_but_a_very_weak_one_becomes_a_question(self):
        weak = analyse("Add a login page")
        weak.confidence = 0.6
        kept = combine(weak, opinion_of("explain"))
        self.assertEqual((kept.intent, kept.source), (weak.intent, "rules"))
        self.assertTrue(any("disagrees" in e for e in kept.evidence))
        very_weak = analyse("Add a login page")
        very_weak.confidence = 0.4
        asked = combine(very_weak, opinion_of("explain"))
        self.assertEqual(asked.intent, UNCLEAR)
        self.assertTrue(asked.open_questions)

    def test_agreement_raises_confidence_but_never_above_the_cap(self):
        weak = analyse("Add a login page")
        weak.confidence = 0.6
        agreed = combine(weak, opinion_of(weak.intent))
        self.assertEqual(agreed.confidence, 0.7)
        self.assertEqual(agreed.source, "rules")


class ManagerSafetyTests(unittest.TestCase):
    def run_manager(self, text, provider):
        manager = ManagerAgent(IntentPlanner(RuleBasedPlanner()), log=lambda message: None, second_opinion=provider)
        return manager.run_pipeline(text, [PlannerAgent(manager.planner)]), manager

    def test_a_model_reading_of_build_new_is_never_executable_even_at_high_model_confidence(self):
        context, manager = self.run_manager("the flux capacitor keeps misbehaving", ScriptedProvider([software(True), answer("build_new", ["a calculator"])]))
        self.assertEqual((context.brief.intent, stored_analysis(context).source), ("build_new", "model"))
        block = block_for(context)
        self.assertEqual(block.kind, "clarification")
        context.status = "awaiting_approval"
        from aether.capabilities import ApprovalBlocked
        with self.assertRaises(ApprovalBlocked):
            manager.approve(context, "A", True)

    def test_an_out_of_scope_brief_is_blocked_at_approval_with_an_honest_reason(self):
        context, manager = self.run_manager("Compose something lovely for the evening", ScriptedProvider([software(False)]))
        self.assertEqual(context.brief.intent, OUT_OF_SCOPE)
        block = block_for(context)
        self.assertEqual(block.kind, "out_of_scope")
        self.assertIn("software-engineering", block.message)
        context.status = "awaiting_approval"
        from aether.capabilities import ApprovalBlocked
        with self.assertRaises(ApprovalBlocked):
            manager.approve(context, "A", True)

    def test_the_manager_brief_carries_the_final_reading(self):
        context, _ = self.run_manager("the flux capacitor keeps misbehaving", ScriptedProvider([software(True), answer("fix_defect", ["stop it"])]))
        self.assertEqual(context.brief.intent, "fix_defect")
        self.assertIn("second opinion", " ".join(stored_analysis(context).evidence))
        self.assertTrue(any("reproduce" in step.description.lower() for step in context.plan.steps) or context.brief.intent_confidence < 0.6)

    def test_capability_is_checked_after_and_apart_from_the_model(self):
        context, _ = self.run_manager("Build a calculator", ScriptedProvider([software(False)]))   # rules sure: model not consulted
        self.assertEqual(context.brief.intent, "build_new")
        self.assertIsNone(block_for(context))


class ApiHybridTests(ProjectApiTestCase):
    def test_a_model_that_says_not_software_gets_an_honest_refusal_and_nothing_starts(self):
        self.app.state.understanding_provider = ScriptedProvider([software(False)])
        response = self.post_run("Compose something lovely for the evening")
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "out_of_scope")
        self.assertEqual(RunStore().list_runs(), [])
        self.assertEqual(ProjectStore(RunStore()).list_projects(), [])

    def test_a_model_suggestion_is_a_confirmation_question_never_a_run(self):
        self.app.state.understanding_provider = ScriptedProvider([software(True), answer("fix_defect", ["stop the misbehaviour"])])
        response = self.post_run("the flux capacitor keeps misbehaving")
        self.assertEqual(response.status_code, 422, response.text)
        error = response.json()["error"]
        self.assertEqual(error["code"], "clarification_needed")
        self.assertTrue(any("Is this what you want" in q for q in error["details"]["questions"]))
        self.assertEqual(RunStore().list_runs(), [])

    def test_rules_alone_refuse_a_plainly_non_software_request_with_no_model_at_all(self):
        self.assertIsNone(getattr(self.app.state, "understanding_provider", None))
        response = self.post_run("Write me a poem about autumn")
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["error"]["code"], "out_of_scope")
        self.assertEqual(RunStore().list_runs(), [])

    def test_a_down_model_changes_nothing_for_a_clear_request(self):
        self.app.state.understanding_provider = ScriptedProvider([ProviderError("down")])
        body = self.planned("Build a calculator with add and subtract")
        self.assertEqual(self.get(f"/runs/{body['run_id']}").json()["analysis"]["source"], "rules")

    def test_the_provider_is_off_by_default(self):
        from aether.intent_model import configured_provider
        self.assertIsNone(configured_provider())


if __name__ == "__main__":
    unittest.main()
