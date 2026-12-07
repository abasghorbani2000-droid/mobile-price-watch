"""Fail the workflow when the latest core watchlist batch has a missing or rejected audit."""
import json
from pathlib import Path

from quality import audit_latest_batch

ROOT = Path(__file__).parent


def main():
    history = json.loads((ROOT / "data" / "history.json").read_text(encoding="utf-8"))
    watchlist = json.loads((ROOT / "watchlist.json").read_text(encoding="utf-8"))
    # Alternatives are sampled from this release onward; they cannot be required
    # in the pre-existing history archive until at least one collection run exists.
    core_names = [item["name"] for item in watchlist if not item.get("alternative_candidate")]
    result = audit_latest_batch(history, core_names)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["status"] != "passed":
        print("QUALITY ERROR: at least one core watched model has a missing or rejected quality audit.")
        return 1
    print("QUALITY CHECK PASSED: every core watched model has a passed or warning-level audit.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
