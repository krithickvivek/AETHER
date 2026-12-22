# Model evaluation: llama3.2:1b

Run: 2026-12-05T09:01:27+00:00 UTC. Status: **completed**.

Reproducibility: revision `188ed8f06f`, Ollama 0.40.21, Python 3.11.9, environment `{}`, generator `{"attempts_per_file": 2, "repair_rounds": 1, "time_budget_s": 600.0, "file_timeout_s": null, "architect_attempts": 2, "architect_max_tokens": 1500, "temperature": 0.2, "prompt_budget_tokens": 2532}`, prompts `{"codegen_system": "969cd41814642195", "architect_system": "c3797d779c5ef63f"}`, requirements `40b8f9718a0d292c`.

Machine at start: 0.33 GB free of 15.68 GB.
Profile: context 4096 tokens, output limit 1500, status baseline.

| Requirement | Complete | Architect by model | Files | First-attempt accepted | Rejected attempts | Seconds | Tokens/s |
|---|---|---|---|---|---|---|---|
| expense_tracker | no | no | 0/7 | 0% | 1 | 941.0 | 6.8 |
| student_attendance | no | yes | 0/14 | 0% | 2 | 701.9 | 7.3 |
| inventory_cli | no | yes | 0/10 | 0% | 2 | 801.1 | 7.2 |
| notes_api | no | yes | 0/13 | 0% | 1 | 709.8 | 7.0 |

| Requirement | Architect s | Generation s | First token median/max s | Valid-file rate | Consistency | Failure category | Template fits | Fallback would trigger | Lowest free RAM GB |
|---|---|---|---|---|---|---|---|---|---|
| expense_tracker | 191.9 | 749.2 | 3.4/11.1 | 5/6 (83%) | not_reached | time_budget | no | no | 0.13 |
| student_attendance | 103.6 | 598.3 | 3.2/11.2 | 3/5 (60%) | not_reached | truncated | no | no | 1.77 |
| inventory_cli | 62.4 | 738.6 | 2.9/14.7 | 4/6 (67%) | not_reached | time_budget | no | no | 1.62 |
| notes_api | 88.4 | 621.4 | 3.4/17.3 | 6/7 (86%) | not_reached | time_budget | no | no | 0.36 |

Totals: `{"requirements": 4, "completed": 0, "model_architect": 3, "valid_file_rate": 0.75, "model_outputs": 24, "valid_outputs": 18, "consistency_reached": 0, "consistency_passed": 0, "consistency_pass_rate_of_reached": null, "template_fits": 0, "template_fallback_would_trigger": 0, "first_token_median_of_medians_s": 3.3, "generation_tokens_per_second": 7.1, "total_generation_seconds": 2707.5, "total_output_tokens": 21147, "ram_lowest_free_gb": 0.13, "failure_categories": {"time_budget": 3, "truncated": 1}}`

- expense_tracker rejected attempts: tests/test_core.py: Your answer was cut off before the file was complete. Write a shorter, simpler version of the file.
- student_attendance rejected attempts: controllers.py: Your answer was cut off before the file was complete. Write a shorter, simpler version of the file. | controllers.py: Your answer was cut off before the file was complete. Write a shorter, simpler version of the file.
- inventory_cli rejected attempts: inventory_manager.py: Your answer was cut off before the file was complete. Write a shorter, simpler version of the file. | tests/test_inventory_manager.py: Your answer was cut off before the file was complete. Write a shorter, simpler version of the file.
- notes_api rejected attempts: tests/test_models.py: Python syntax error on line 1: invalid syntax

- expense_tracker: architect: The model's architecture was not acceptable: Unsafe file in the architecture: File type '.sqlite3' is not allowed: 'db.sqlite3'.; generation: The time budget ran out while writing tests/test_core.py.
- student_attendance: generation: controllers.py could not be generated acceptably: Your answer was cut off before the file was complete. Write a shorter, simpler version of the file.
- inventory_cli: generation: The time budget ran out while writing tests/test_inventory_manager.py.
- notes_api: generation: The time budget ran out while writing tests/test_api_endpoints.py.

## Verdict: does NOT meet the approval criteria

Measured: `{"complete_rate": 0.0, "model_architect_rate": 0.75, "median_first_attempt_accept": 0.0, "median_seconds": 755.5}`
Criteria: `{"min_complete_rate": 0.75, "min_model_architect_rate": 0.75, "min_first_attempt_accept": 0.7, "max_median_seconds": 1200.0}`
- not met: complete_rate 0.0 < 0.75
- not met: median_first_attempt_accept 0.0 < 0.7

Static validation only: generated code was not executed. 'complete' means every file passed AETHER's syntax, forbidden-call and cross-file import checks.

Passing is necessary, not sufficient: the owner must also record the approval in the registry.
