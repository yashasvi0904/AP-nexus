"""Run every sample invoice through the real API (in-process) and print outcome vs expectation.

    backend/.venv/Scripts/python scripts/run_samples.py [--llm]    (from the repo root)
Without --llm the offline parser is used; with --llm the configured providers from backend/.env.
Uses a throwaway database/storage so the demo database is untouched.
"""
import json, os, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
tmp = Path(tempfile.mkdtemp(prefix="apn-samples-"))
os.environ.update(APN_ENVIRONMENT="test", APN_PROCESS_INLINE="true", APN_LOG_JSON="false", APN_LOG_LEVEL="WARNING",
                  APN_DATABASE_URL=f"sqlite:///{(tmp / 'run.db').as_posix()}", APN_STORAGE_DIR=str(tmp / "storage"))
if "--llm" not in sys.argv:
    os.environ["APN_LLM_PROVIDER"] = "offline"; os.environ["APN_LLM_FALLBACKS"] = ""
os.chdir(ROOT / "backend")

from fastapi.testclient import TestClient  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import SessionLocal, init_engine  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.seed.loader import seed_master_data  # noqa: E402
from app.main import create_app  # noqa: E402

s = get_settings(); s.ensure_dirs()
Base.metadata.create_all(init_engine(s.database_url))
with SessionLocal() as db:
    seed_master_data(db, s.data_dir)
client = TestClient(create_app())
SAMPLES = ROOT / "data" / "sample_invoices"
manifest = json.loads((SAMPLES / "manifest.json").read_text())["files"]
only = [a for a in sys.argv[1:] if not a.startswith("-")]
results = []
for m in manifest:
    if only and not any(o in m["file"] for o in only):
        continue
    t = time.time()
    r = client.post("/api/invoices/upload", files={"file": (m["file"], (SAMPLES / m["file"]).read_bytes())})
    body = r.json()
    doc = body["document"]
    snap = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json() if r.status_code == 202 else None
    if doc["validation_status"] == "rejected" or (snap and snap["job"]["status"] == "rejected"):
        d = client.get(f"/api/documents/{doc['id']}").json()["document"]
        outcome = f"UPLOAD/DOC REJECTED:{d['validation_code']}"
    else:
        outcome = " + ".join(f"{i['status']}[{','.join(i['decision_codes'])}]" for i in snap["invoices"]) or snap["job"]["status"]
    fields_ok = ""
    if snap and m["ground_truth"]:
        gts = m["ground_truth"].get("invoices") or [m["ground_truth"]]
        oks = []
        for inv, gt in zip(snap["invoices"], gts):
            det = client.get(f"/api/invoices/{inv['id']}").json()["invoice"]
            from decimal import Decimal as D
            checks = {
                "inv_no": det["invoice_number"] == gt["invoice_number"],  # None expected when absent
                "date": str(det["invoice_date"]) == gt["invoice_date"] if gt["invoice_date"] else True,
                "po": det["po_number"] == gt["po_number"],
                "gstin": det["vendor_gstin"] == gt["vendor_gstin"],
                "total": det["grand_total"] is not None and D(det["grand_total"]) == D(gt["grand_total"]),
            }
            bad = [k for k, v in checks.items() if not v]
            oks.append("fields OK" if not bad else "WRONG: " + ",".join(bad))
        fields_ok = "; ".join(oks)
    print(f"{m['file']:40} {time.time()-t:5.1f}s  {outcome:55} expected {m['expected_status']:38} {fields_ok}")
    if snap and "-v" in sys.argv:
        for st in snap["job"]["stages"]:
            print(f"      {st['key']:16} {st['status']:8} {st['summary']}")
