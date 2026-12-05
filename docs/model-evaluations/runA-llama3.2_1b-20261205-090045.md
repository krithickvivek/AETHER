# Model evaluation: llama3.2:1b

Run: 2026-12-05T08:05:04+00:00 UTC. Status: **completed**.

Machine at start: 3.13 GB free of 15.68 GB.
Profile: context 4096 tokens, output limit 1500, status baseline.

| Requirement | Complete | Architect by model | Files | First-attempt accepted | Rejected attempts | Seconds | Tokens/s |
|---|---|---|---|---|---|---|---|
| expense_tracker | no | yes | 0/10 | 0% | 0 | 938.5 | 6.9 |
| student_attendance | no | no | 0/7 | 0% | 2 | 878.9 | 7.4 |
| inventory_cli | no | yes | 0/9 | 0% | 2 | 766.2 | 7.2 |
| notes_api | no | yes | 0/4 | 0% | 2 | 756.7 | 6.5 |

- expense_tracker: generation: The time budget ran out while writing README.md.
- student_attendance: architect: The model's architecture was not acceptable: Unsafe file in the architecture: File type '.sqlite3' is not allowed: 'db.sqlite3'.; generation: The time budget ran out while writing tests/test_core.py.
- inventory_cli: generation: tests/test_inventory_manager.py could not be generated acceptably: Your answer was cut off before the file was complete. Write a shorter, simpler version of the file.
- notes_api: generation: The time budget ran out while writing app/models.py.

## Verdict: does NOT meet the approval criteria

Measured: `{"complete_rate": 0.0, "model_architect_rate": 0.75, "median_first_attempt_accept": 0.0, "median_seconds": 822.5}`
Criteria: `{"min_complete_rate": 0.75, "min_model_architect_rate": 0.75, "min_first_attempt_accept": 0.7, "max_median_seconds": 1200.0}`
- not met: complete_rate 0.0 < 0.75
- not met: median_first_attempt_accept 0.0 < 0.7

Static validation only: generated code was not executed. 'complete' means every file passed AETHER's syntax, forbidden-call and cross-file import checks.

Passing is necessary, not sufficient: the owner must also record the approval in the registry.
