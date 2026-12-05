"""The React frontend's generated API description must match the running API.

frontend/openapi.json is what `npm run types` turns into frontend/src/api/schema.d.ts. If the API changes and the file is
not refreshed (`python -m aether_api --dump-openapi > frontend/openapi.json`, then `npm run types`), the TypeScript types
drift from the server. This test fails in that case instead of letting the interface break at run time.
"""

import json
import unittest
from pathlib import Path

try:
    from aether_api.app import create_app
    from aether_api.security import SecuritySettings
except ImportError as error:  # same rule as the other API tests: a missing dependency is a failure, never a skip
    raise ImportError("the API tests need the packages in requirements-api.txt") from error

ROOT = Path(__file__).resolve().parent.parent


class FrontendContractTests(unittest.TestCase):
    def test_frontend_openapi_matches_the_api(self):
        committed = json.loads((ROOT / "frontend" / "openapi.json").read_text(encoding="utf-8"))
        current = create_app(SecuritySettings()).openapi()
        # round-trip through JSON so both sides compare as plain data
        self.assertEqual(committed, json.loads(json.dumps(current)),
                         "frontend/openapi.json is out of date: run `python -m aether_api --dump-openapi > frontend/openapi.json` "
                         "and then `npm run types` in frontend/")

    def test_every_api_operation_id_is_used_by_the_typed_schema(self):
        schema = (ROOT / "frontend" / "src" / "api" / "schema.d.ts").read_text(encoding="utf-8")
        committed = json.loads((ROOT / "frontend" / "openapi.json").read_text(encoding="utf-8"))
        for path, methods in committed["paths"].items():
            for method, operation in methods.items():
                with self.subTest(operation=operation["operationId"]):
                    self.assertIn(operation["operationId"], schema, f"{method.upper()} {path} is missing from schema.d.ts")


if __name__ == "__main__":
    unittest.main()
