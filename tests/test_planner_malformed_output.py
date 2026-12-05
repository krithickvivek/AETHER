"""Mission 3: every malformed model answer must end as a PlannerError (so the caller falls back), never a crash."""

import unittest

from aether.models import TaskBrief
from aether.ollama_planner import PlannerError, parse_and_validate

BRIEF = TaskBrief("Build a task management application.", [])

MALFORMED = {
    "empty": "",
    "whitespace": "   \n",
    "json null": "null",
    "prose instead of json": "Sure! Here is a plan: step one...",
    "json list": "[1, 2, 3]",
    "object without steps": '{"foo": 1}',
    "steps is a string": '{"steps": "do it"}',
    "steps hold null, numbers, empty objects": '{"steps": [null, 5, {}]}',
    "fenced json": '```json\n{"steps": []}\n```',
    "non-string fields": '{"steps":[{"phase":7,"title":["a"],"detail":{}}]}',
    "thousands of vague steps": '{"steps": [' + ",".join(['{"phase":"Design","title":"x"}'] * 5000) + "]}",
}


class MalformedModelOutput(unittest.TestCase):
    def test_each_malformed_answer_is_a_planner_error(self):
        for name, content in MALFORMED.items():
            with self.subTest(name), self.assertRaises(PlannerError):
                parse_and_validate(content, BRIEF)


if __name__ == "__main__":
    unittest.main()
