import json, sys
from pathlib import Path
from quality import audit_latest_batch
root=Path(__file__).parent
history=json.loads((root/"data/history.json").read_text(encoding="utf-8"))
watchlist=json.loads((root/"watchlist.json").read_text(encoding="utf-8"))
result=audit_latest_batch(history,[x["name"] for x in watchlist])
print(json.dumps(result,ensure_ascii=False,indent=2))
if result["status"]!="passed": sys.exit("Post-sampling quality gate failed; inspect quality_audit.")
