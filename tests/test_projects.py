"""Projects (Mission 2.6 P0): naming, the store, the run association and backward compatibility.

Naming is tested by CATEGORY (how a request is phrased), with a hold-out list of phrasings that no rule was written for.
Nothing here reads or writes a real user folder.
"""

import json
import tempfile
import threading
import unittest
from pathlib import Path

from aether.context import ProjectContext, RunStore
from aether.projects import (ACTIVE, NAME_GENERIC, NAME_INFERRED, NAME_USER, NOTE_PROJECT, Project, ProjectNotFound, ProjectStore,
                             ProjectUnreadable, name_project, project_from_dict, project_id_of, task_sequence_of, tasks_of)
from aether.schema import SchemaError


def words(name: str) -> int:
    return len(name.split())


class NamingTests(unittest.TestCase):
    def test_every_name_has_two_to_four_words_unless_the_user_chose_it(self):
        phrasings = [
            "Build an expense tracker.", "Create a student attendance management application.", "Make a recipe sharing website",
            "I want a tool that converts temperatures", "Please create a library management system for a school",
            "write a todo list", "develop an inventory dashboard with charts and login", "hello", "asdf", "Review a codebase.",
            "Explain how this works", "fix it", "Improve an API.", "Design a database schema for a clinic",
            "Create a REST API", "make a chat bot that answers questions about weather", "a weather station data logger",
        ]
        for text in phrasings:
            with self.subTest(text):
                name, source = name_project(text)
                self.assertIn(source, (NAME_INFERRED, NAME_GENERIC))
                self.assertTrue(2 <= words(name) <= 4, (text, name))
                self.assertLessEqual(len(name), 60)

    def test_inferred_names_are_descriptive(self):
        self.assertEqual(name_project("Build an expense tracker."), ("Expense Tracker", NAME_INFERRED))
        self.assertEqual(name_project("Create a REST API."), ("REST API", NAME_INFERRED))
        self.assertEqual(name_project("Please create a library management system for a school"), ("Library Management System", NAME_INFERRED))
        name, _ = name_project("Create a student attendance management application.")
        self.assertEqual(name, "Student Attendance Management Application")

    def test_a_name_the_user_gave_is_preserved_as_typed(self):
        self.assertEqual(name_project("Build me a recipe sharing site called Tasty Bites with login"), ("Tasty Bites", NAME_USER))
        self.assertEqual(name_project('I want an app named "Budget Buddy" for tracking money'), ("Budget Buddy", NAME_USER))
        self.assertEqual(name_project("make a tool named FastNotes"), ("FastNotes", NAME_USER))   # one word, but the user's own
        self.assertEqual(name_project("Call it Foo? no: an app called Atlas Notes that syncs"), ("Atlas Notes", NAME_USER))

    def test_a_request_with_nothing_to_name_gets_a_generic_title(self):
        for text, expected in (("Review a codebase.", "Code Review"), ("Explain an existing project.", "Project Explanation"),
                               ("Improve an API.", "Code Improvement"), ("Debug my app", "Bug Fix"), ("make an app", "New Project")):
            with self.subTest(text):
                self.assertEqual(name_project(text), (expected, NAME_GENERIC))

    def test_leading_filler_and_verbs_are_not_part_of_the_name(self):
        for text in ("Could you please build me a budget planner?", "I would like to create a budget planner", "make a simple budget planner"):
            with self.subTest(text):
                self.assertEqual(name_project(text)[0], "Budget Planner")

    def test_empty_or_odd_input_never_raises(self):
        for text in ("", "   ", "!!!", "a", "the", "\n\n", "x" * 500, "日本語のアプリ", "Create a '" + "very " * 40 + "long name'"):
            with self.subTest(text[:20]):
                name, _ = name_project(text)
                self.assertTrue(name)
                self.assertLessEqual(len(name), 60)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.runs = RunStore(self.root)
        self.projects = ProjectStore(self.runs)

    def new_run(self, requirement="Build an expense tracker", assignment=None):
        context = ProjectContext.new(requirement)
        if assignment is not None:
            self.projects.commit(assignment, context.run_id)
            self.projects.stamp(context, assignment)
        self.runs.save(context)
        return context

    def test_planning_an_assignment_writes_nothing(self):
        assignment = self.projects.plan_assignment("Build an expense tracker")
        self.assertTrue(assignment.is_new)
        self.assertEqual((assignment.sequence, assignment.project.name), (1, "Expense Tracker"))
        self.assertFalse((self.root / "projects").exists())

    def test_commit_creates_the_project_and_records_the_task(self):
        assignment = self.projects.plan_assignment("Build an expense tracker")
        context = self.new_run(assignment=assignment)
        project = self.projects.load(assignment.project.project_id)
        self.assertEqual(project.task_ids, [context.run_id])
        self.assertEqual((project.status, project.name_source), (ACTIVE, NAME_INFERRED))
        self.assertEqual(project_id_of(self.runs.load(context.run_id)), project.project_id)
        self.assertEqual(task_sequence_of(self.runs.load(context.run_id)), 1)

    def test_a_follow_up_joins_the_same_project_with_the_next_sequence(self):
        first = self.projects.plan_assignment("Build an expense tracker")
        one = self.new_run(assignment=first)
        second = self.projects.plan_assignment("Add monthly budgets", first.project.project_id)
        two = self.new_run("Add monthly budgets", second)
        self.assertFalse(second.is_new)
        self.assertEqual(second.sequence, 2)
        project = self.projects.load(first.project.project_id)
        self.assertEqual(project.task_ids, [one.run_id, two.run_id])
        self.assertEqual(len(self.projects.list_projects()), 1)

    def test_commit_is_idempotent_for_a_run_id(self):
        assignment = self.projects.plan_assignment("Build an expense tracker")
        self.projects.commit(assignment, "abc123")
        self.projects.commit(assignment, "abc123")
        self.assertEqual(self.projects.load(assignment.project.project_id).task_ids, ["abc123"])

    def test_two_projects_with_the_same_name_get_distinct_names(self):
        a = self.projects.plan_assignment("Build an expense tracker")
        self.projects.commit(a, "r1")
        b = self.projects.plan_assignment("Build an expense tracker")
        self.assertEqual(b.project.name, "Expense Tracker 2")
        self.projects.commit(b, "r2")
        self.assertEqual(self.projects.plan_assignment("Build an expense tracker").project.name, "Expense Tracker 3")

    def test_an_unknown_project_id_is_refused_and_nothing_is_created(self):
        with self.assertRaises(ProjectNotFound):
            self.projects.plan_assignment("Add budgets", "doesnotexist")
        with self.assertRaises(ProjectNotFound):
            self.projects.load("../etc")   # an invalid id is never a path
        self.assertFalse((self.root / "projects").exists())

    def test_concurrent_commits_keep_every_task(self):
        assignment = self.projects.plan_assignment("Build an expense tracker")
        self.projects.commit(assignment, "r0")
        errors = []

        def add(n):
            try:
                self.projects.commit(assignment, f"r{n}")
            except Exception as error:  # noqa: BLE001
                errors.append(error)

        threads = [threading.Thread(target=add, args=(n,)) for n in range(1, 13)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        self.assertEqual(sorted(self.projects.load(assignment.project.project_id).task_ids), sorted(f"r{n}" for n in range(13)))

    def test_a_damaged_project_is_reported_and_skipped_by_the_list(self):
        assignment = self.projects.plan_assignment("Build an expense tracker")
        self.projects.commit(assignment, "r1")
        other = self.projects.plan_assignment("Make a recipe sharing website")
        self.projects.commit(other, "r2")
        (self.root / "projects" / assignment.project.project_id / "project.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(ProjectUnreadable):
            self.projects.load(assignment.project.project_id)
        self.assertEqual([p.project_id for p in self.projects.list_projects()], [other.project.project_id])

    def test_the_task_index_can_be_rebuilt_from_the_runs(self):
        first = self.projects.plan_assignment("Build an expense tracker")
        one = self.new_run(assignment=first)
        two = self.new_run("Add budgets", self.projects.plan_assignment("Add budgets", first.project.project_id))
        path = self.root / "projects" / first.project.project_id / "project.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["task_ids"] = []
        path.write_text(json.dumps(data), encoding="utf-8")
        repaired = self.projects.rebuild_tasks(first.project.project_id, self.runs)
        self.assertEqual(repaired.task_ids, [one.run_id, two.run_id])

    def test_tasks_of_lists_unreadable_runs_instead_of_dropping_them(self):
        assignment = self.projects.plan_assignment("Build an expense tracker")
        context = self.new_run(assignment=assignment)
        project = self.projects.commit(assignment, "missingrun1")
        tasks, unreadable = tasks_of(project, self.runs)
        self.assertEqual([t["run_id"] for t in tasks], [context.run_id])
        self.assertEqual(unreadable, ["missingrun1"])

    def test_project_folders_do_not_look_like_runs(self):
        assignment = self.projects.plan_assignment("Build an expense tracker")
        context = self.new_run(assignment=assignment)
        self.assertEqual(self.runs.list_runs(), [context.run_id])


class CompatibilityTests(unittest.TestCase):
    def test_a_run_without_project_notes_is_simply_ungrouped(self):
        context = ProjectContext.new("A command-line calculator")
        self.assertIsNone(project_id_of(context))
        self.assertIsNone(task_sequence_of(context))

    def test_a_run_with_project_notes_round_trips_and_keeps_its_schema(self):
        with tempfile.TemporaryDirectory() as folder:
            store = RunStore(Path(folder))
            context = ProjectContext.new("x")
            context.notes[NOTE_PROJECT] = "abc123"
            store.save(context)
            data = json.loads((Path(folder) / context.run_id / "context.json").read_text(encoding="utf-8"))
            self.assertEqual(data["schema_version"], 1)   # no schema bump: older code still loads these runs
            self.assertEqual(project_id_of(store.load(context.run_id)), "abc123")

    def test_a_non_alphanumeric_project_note_is_ignored(self):
        context = ProjectContext.new("x")
        context.notes[NOTE_PROJECT] = "../evil"
        self.assertIsNone(project_id_of(context))

    def test_project_records_load_tolerantly_and_refuse_newer_or_broken_ones(self):
        base = {"project_id": "abc", "name": "Expense Tracker", "created_at": "t"}
        self.assertEqual(project_from_dict(base).task_ids, [])
        self.assertEqual(project_from_dict({**base, "future_field": 1}).name, "Expense Tracker")
        with self.assertRaises(SchemaError):
            project_from_dict({**base, "schema_version": 99})
        with self.assertRaises(SchemaError):
            project_from_dict({"name": "x"})
        with self.assertRaises(SchemaError):
            project_from_dict({**base, "task_ids": [1]})
        with self.assertRaises(SchemaError):
            project_from_dict({**base, "project_id": "../x"})
        self.assertIsInstance(project_from_dict(base), Project)


if __name__ == "__main__":
    unittest.main()
