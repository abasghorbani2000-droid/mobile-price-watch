"""Fail the workflow when the latest watchlist batch has a missing or rejected audit."""
import json
import sys
from pathlib import Path

from quality import audit_latest_batch

ROOT = Path(__file__).parent


def main():
    history = json.loads((ROOT / "data" / "history.json").read_text(encoding="utf-8"))
    watchlist = json.loads((ROOT / "watchlist.json").read_text(encoding="utf-8"))
    result = audit_latest_batch(history, [item["name"] for item in watchlist])
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] != "passed":
        print("QUALITY ERROR: at least one watched model has a missing or rejected quality audit.")
        return 1
    print("QUALITY CHECK PASSED: every watched model has a passed or warning-level audit.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
