"""CLI entry for dataset evaluation."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from .db import Database
from .evals import evaluate, load_cases
from .pipeline import Pipeline


def main() -> int:
    cases_dir = Path(sys.argv[sys.argv.index("--cases") + 1]) if "--cases" in sys.argv else Path("datasets/cases")
    result = evaluate(Pipeline(Database(), None), load_cases(cases_dir))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["pass_rate"] == 1.0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
