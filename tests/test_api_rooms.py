"""A project's conversation and rooms (Mission 2.7): the feed reads what was really recorded, rooms are filters, the person's messages are
routed through the Manager into the real planning flow, nothing is simulated, projects stay isolated, and everything survives a restart."""

import time
import unittest

try:
    from api_support import API, CALCULATOR, TODO, ApiTestCase
    from test_api_projects import ORIGIN, ProjectApiTestCase
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.api_support import API, CALCULATOR, TODO, ApiTestCase
    from tests.test_api_projects import ORIGIN, ProjectApiTestCase

from aether_api.app import create_app
from fastapi.testclient import TestClient

ROOMS = ("general", "planning", "development", "review", "testing", "system")
HEADERS = {"Origin": ORIGIN}


class RoomsTestCase(ProjectApiTestCase):
    def executed(self, requirement=CALCULATOR, **extra):
        """A planned task that was approved and ran to the end with the real agents."""
        body = self.planned(requirement, **extra)
        response = self.client.post(f"{API}/runs/{body['run_id']}/approve", json={}, headers=HEADERS)
        self.assertEqual(response.status_code, 202, response.text)
        job_id = response.json()["job"]["job_id"]
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and self.get(f"/jobs/{job_id}").json()["state"] == "running":
            time.sleep(0.05)
        self.assertEqual(self.get(f"/jobs/{job_id}").json()["state"], "succeeded")
        return body

    def conversation(self, project_id, **query):
        response = self.get(f"/projects/{project_id}/conversation" + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else ""))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def say(self, project_id, text, room="general"):
        return self.client.post(f"{API}/projects/{project_id}/messages", json={"text": text, "room": room}, headers=HEADERS)

    def wait_jobs(self):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and self.app.state.jobs._active:
            time.sleep(0.05)


class FeedTests(RoomsTestCase):
    def test_the_feed_is_exactly_what_was_recorded_and_every_item_belongs_to_the_project(self):
        body = self.executed()
        feed = self.conversation(body["project_id"])
        run = self.get(f"/runs/{body['run_id']}").json()
        agent = [i for i in feed["items"] if i["source"] == "agent"]
        self.assertEqual(len(agent), len(run["messages"]), "every stored message, and nothing else")
        self.assertEqual({i["message_id"] for i in agent}, {m["id"] for m in run["messages"]})
        events = [i for i in feed["items"] if i["source"] == "event"]
        self.assertEqual(len(events), len(run["events"]))
        for item in feed["items"]:
            self.assertEqual((item["project_id"], item["run_id"], item["task_sequence"]), (body["project_id"], body["run_id"], 1))
        self.assertEqual([i["key"] for i in feed["items"]], sorted(i["key"] for i in feed["items"]), "oldest first")
        senders = {i["sender"] for i in agent}
        self.assertTrue({"Manager", "Developer"} <= senders, senders)

    def test_rooms_are_filters_of_the_same_feed(self):
        body = self.executed()
        everything = self.conversation(body["project_id"])
        by_room = {room: self.conversation(body["project_id"], room=room) for room in ROOMS}
        self.assertEqual(by_room["general"]["items"], everything["items"])
        specific = [i for room in ROOMS if room != "general" for i in by_room[room]["items"]]
        self.assertEqual(sorted(i["key"] for i in specific), sorted(i["key"] for i in everything["items"]), "each entry is in exactly one specific room")
        for room in ROOMS:
            self.assertTrue(all(i["room"] == room for i in by_room[room]["items"]) or room == "general")
            self.assertEqual(everything["rooms"][room], len(by_room[room]["items"]))
        self.assertTrue(by_room["development"]["items"], "the Developer ran, so #development has entries")
        self.assertTrue(all(i["sender"] == "Developer" or i["recipient"] == "Developer" for i in by_room["development"]["items"] if i["source"] == "agent"))

    def test_a_room_whose_agent_did_not_run_is_empty_not_invented(self):
        body = self.planned()   # planned only: stops at Checkpoint A, so no Developer, Reviewer or Tester ever ran
        for room in ("development", "review", "testing"):
            self.assertEqual(self.conversation(body["project_id"], room=room)["items"], [], room)

    def test_paging_returns_only_newer_items(self):
        body = self.executed()
        first = self.conversation(body["project_id"])
        self.assertEqual(self.conversation(body["project_id"], after=first["next_after"])["items"], [])
        half = first["items"][len(first["items"]) // 2]["key"]
        later = self.conversation(body["project_id"], after=half)["items"]
        self.assertTrue(later and all(i["key"] > half for i in later))
        self.assertEqual(len(self.conversation(body["project_id"], limit=3)["items"]), 3)

    def test_events_can_be_left_out(self):
        body = self.executed()
        self.assertTrue(all(i["source"] != "event" for i in self.conversation(body["project_id"], events="false")["items"]))

    def test_projects_never_see_each_others_conversation(self):
        a, b = self.executed(CALCULATOR), self.executed(TODO)
        for mine, other in ((a, b), (b, a)):
            items = self.conversation(mine["project_id"])["items"]
            self.assertTrue(items)
            self.assertEqual({i["run_id"] for i in items}, {mine["run_id"]})
            self.assertNotIn(other["run_id"], str(items))
            self.assertTrue(self.conversation(other["project_id"], run_id=mine["run_id"])["items"] == [])

    def test_a_run_listed_in_the_wrong_project_is_not_shown(self):
        from aether.context import RunStore
        from aether.projects import ProjectStore
        a, b = self.executed(CALCULATOR), self.executed(TODO)
        projects = ProjectStore(RunStore())
        projects.commit(projects.plan_assignment("x", b["project_id"]), a["run_id"])   # A's run is wrongly indexed under B
        self.assertEqual({i["run_id"] for i in self.conversation(b["project_id"])["items"]}, {b["run_id"]})

    def test_unknown_project_and_bad_room_are_refused(self):
        self.assert_error(self.get("/projects/nosuchproject/conversation"), 404, "project_not_found")
        body = self.planned()
        self.assertEqual(self.get(f"/projects/{body['project_id']}/conversation?room=lobby").status_code, 422)
        self.assertEqual(self.get(f"/projects/{body['project_id']}/conversation?limit=0").status_code, 422)

    def test_no_private_path_in_the_feed(self):
        body = self.executed()
        self.assert_no_private_text(self.get(f"/projects/{body['project_id']}/conversation"))


class PostingTests(RoomsTestCase):
    def test_a_request_enters_the_real_planning_flow_and_the_agents_messages_appear(self):
        first = self.executed()
        response = self.say(first["project_id"], "Add a power operator to the calculator", "development")
        self.assertEqual(response.status_code, 201, response.text)
        body = response.json()
        self.assertEqual(body["message"]["kind"], "user_message")
        self.assertEqual((body["message"]["sender"], body["message"]["recipient"]), ("User", "Manager"))
        self.assertEqual(body["reply"]["kind"], "manager_reply")
        self.assertEqual(body["reply"]["status"], "started")
        self.assertEqual(body["reply"]["parent"], body["message"]["message_id"])
        self.wait_jobs()
        project = self.get(f"/projects/{first['project_id']}").json()
        self.assertEqual(len(project["tasks"]), 2, "a second task of the same project")
        run_id = project["tasks"][1]["run_id"]
        feed = self.conversation(first["project_id"])
        mine = [i for i in feed["items"] if i["run_id"] == run_id]
        self.assertTrue(any(i["source"] == "agent" and i["sender"] == "Manager" for i in mine), "the new task's real Manager messages")
        self.assertEqual({i["task_sequence"] for i in mine if i["source"] != "project"}, {2})
        user = [i for i in feed["items"] if i["kind"] == "user_message"]
        self.assertEqual([u["summary"] for u in user], ["Add a power operator to the calculator"])
        self.assertEqual(user[0]["room"], "development", "the room it was posted in")
        self.assertEqual(len([r for r in self.get("/projects").json()["projects"]]), 1)

    def test_a_status_question_is_answered_from_the_records_and_starts_nothing(self):
        first = self.executed()
        body = self.say(first["project_id"], "What is the status?").json()
        self.assertEqual(body["reply"]["status"], "answered")
        self.assertIn("task 1", body["reply"]["summary"])
        self.assertIn("completed", body["reply"]["summary"])
        self.assertIsNone(body["run_id"])
        self.assertEqual(len(self.get(f"/projects/{first['project_id']}").json()["tasks"]), 1)

    def test_a_request_that_cannot_be_started_is_refused_honestly_and_recorded(self):
        first = self.planned()
        body = self.say(first["project_id"], "Do something useful").json()
        self.assertEqual(body["reply"]["status"], "refused")
        self.assertIsNone(body["run_id"])
        self.assertEqual(len(self.get(f"/projects/{first['project_id']}").json()["tasks"]), 1)
        kinds = [i["kind"] for i in self.conversation(first["project_id"])["items"] if i["source"] == "project"]
        self.assertEqual(kinds, ["user_message", "manager_reply"])

    def test_no_agent_reply_is_ever_written_by_posting(self):
        first = self.planned()
        self.say(first["project_id"], "Add a power operator to the calculator")
        self.wait_jobs()
        for item in self.conversation(first["project_id"])["items"]:
            if item["source"] == "project":
                self.assertIn(item["sender"], ("User", "Manager"))

    def test_posting_to_one_project_changes_nothing_in_another(self):
        a, b = self.executed(CALCULATOR), self.executed(TODO)
        before = self.conversation(b["project_id"])
        self.say(a["project_id"], "What is the status?")
        self.say(a["project_id"], "Add a power operator to the calculator")
        self.wait_jobs()
        self.assertEqual(self.conversation(b["project_id"])["items"], before["items"])
        self.assertEqual(len(self.get(f"/projects/{b['project_id']}").json()["tasks"]), 1)

    def test_validation_and_protection(self):
        first = self.planned()
        url = f"{API}/projects/{first['project_id']}/messages"
        self.assertEqual(self.client.post(url, json={"text": "hello"}).status_code, 403, "Origin is required")
        for bad in ({"text": ""}, {"text": "   "}, {"text": "x" * 2001}, {"text": "hi", "room": "lobby"}, {"text": "hi", "extra": 1}, {}):
            self.assertEqual(self.client.post(url, json=bad, headers=HEADERS).status_code, 422, bad)
        self.assert_error(self.client.post(f"{API}/projects/nosuchproject/messages", json={"text": "hi"}, headers=HEADERS), 404, "project_not_found")
        self.assertEqual([i for i in self.conversation(first["project_id"])["items"] if i["source"] == "project"], [], "nothing was recorded for refused posts")

    def test_a_posted_message_is_stored_as_text_never_executed(self):
        first = self.planned()
        text = "<script>alert(1)</script> status?"
        body = self.say(first["project_id"], text).json()
        self.assertEqual(body["message"]["summary"], text)


class PersistenceTests(RoomsTestCase):
    def test_reopening_the_project_restores_its_history(self):
        first = self.executed()
        self.say(first["project_id"], "What is the status?")
        self.say(first["project_id"], "Add a power operator to the calculator")
        self.wait_jobs()
        before = self.conversation(first["project_id"])
        reopened = TestClient(create_app(self.settings), base_url="http://localhost:8765")   # a new application over the same data
        after = reopened.get(f"{API}/projects/{first['project_id']}/conversation").json()
        self.assertEqual(after["items"], before["items"])
        self.assertEqual(after["rooms"], before["rooms"])
        self.assertGreaterEqual(len([i for i in after["items"] if i["source"] == "project"]), 4)

    def test_a_damaged_conversation_file_loses_only_its_damaged_line(self):
        first = self.planned()
        self.say(first["project_id"], "What is the status?")
        path = self.runs / "projects" / first["project_id"] / "conversation.jsonl"
        path.write_text("{broken\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        items = [i for i in self.conversation(first["project_id"])["items"] if i["source"] == "project"]
        self.assertEqual([i["kind"] for i in items], ["user_message", "manager_reply"])

    def test_old_projects_without_a_conversation_file_work(self):
        first = self.executed()
        self.assertFalse((self.runs / "projects" / first["project_id"] / "conversation.jsonl").exists())
        self.assertTrue(self.conversation(first["project_id"])["items"])


class OneMutatingExecutionTests(RoomsTestCase):
    def test_posting_does_not_bypass_the_project_busy_rule(self):
        import threading
        a = self.planned()
        release, started = threading.Event(), threading.Event()

        def work(ctx):
            started.set()
            release.wait(10)

        self.app.state.jobs.submit("approve", work, run_id=a["run_id"])
        self.assertTrue(started.wait(5))
        self.addCleanup(release.set)
        body = self.say(a["project_id"], "Another calculator with a power operator").json()
        self.assertEqual(body["reply"]["status"], "started", "planning is read-only, so it may start")
        self.wait_jobs_planned = True
        deadline = time.monotonic() + 10
        second = None
        while time.monotonic() < deadline and second is None:
            tasks = self.get(f"/projects/{a['project_id']}").json()["tasks"]
            second = tasks[1]["run_id"] if len(tasks) > 1 else None
            time.sleep(0.05)
        self.assertIsNotNone(second)
        self.assert_error(self.client.post(f"{API}/runs/{second}/approve", json={}, headers=HEADERS), 409, "project_busy")


if __name__ == "__main__":
    unittest.main()
