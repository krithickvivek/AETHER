"""Evaluate a registered code model with the fixed requirement set and save the results.

    python scripts/eval_models.py                       # the configured code model (default: the baseline)
    python scripts/eval_models.py --model qwen2.5-coder:3b
    python scripts/eval_models.py --only expense_tracker --time-budget 600

Results go to docs/model-evaluations/ as JSON and Markdown. A model that is not downloaded, or when too little memory is
free, is recorded as "not run" with the reason; it is never reported as a failure of the model. Nothing is downloaded.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aether.evaluation import REQUIREMENTS, evaluate, to_markdown, write_report  # noqa: E402
from aether.llm import OllamaProvider  # noqa: E402
from aether.model_registry import CODE, UnknownModel  # noqa: E402


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", help="a model registered for the code role (default: the configured one)")
    parser.add_argument("--only", nargs="*", choices=[i for i, _ in REQUIREMENTS], help="run only these requirements")
    parser.add_argument("--time-budget", type=float, default=1500, help="seconds allowed per requirement for generation")
    parser.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "docs" / "model-evaluations"))
    args = parser.parse_args(argv)
    try:
        provider = OllamaProvider(args.model, role=CODE)
    except (UnknownModel, ValueError) as error:
        print(f"Cannot evaluate: {error}", file=sys.stderr)
        return 2
    print(f"Evaluating {provider.model} (context {provider.profile.num_ctx}, status {provider.profile.status})", flush=True)
    evaluation = evaluate(provider, args.only, on_result=lambda r: print(
        f"  {r.requirement_id}: {'complete' if r.complete else 'FAILED'} in {r.seconds}s", flush=True), time_budget=args.time_budget)
    json_path, md_path = write_report(evaluation, Path(args.out))
    print(to_markdown(evaluation))
    print(f"Saved {json_path} and {md_path}")
    return 0 if evaluation.status == "completed" else 3 if evaluation.status == "not_run" else 4


if __name__ == "__main__":
    sys.exit(main())
