"""Measured evaluation of AP Nexus on the synthetic demo set → docs/evaluation.md (+ JSON).

    backend/.venv/Scripts/python scripts/evaluate.py            # offline rule parser
    backend/.venv/Scripts/python scripts/evaluate.py --llm      # configured LLM providers (backend/.env)

Every file goes through the real API (upload → pipeline → decision) in a throwaway database. The files are
processed in manifest order, as a realistic history: later invoices see earlier ones (duplicates, cumulative
PO billing). The multi-invoice PDF is the alternative to uploading EC-4 invoices 1 and 2 separately, so it is
evaluated in its own fresh database. Nothing here is estimated.
"""
import json
import os
import statistics
import sys
import tempfile
import time
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
LLM = "--llm" in sys.argv
MODE = "llm" if LLM else "offline"
os.environ.update(APN_ENVIRONMENT="test", APN_PROCESS_INLINE="true", APN_LOG_JSON="false", APN_LOG_LEVEL="ERROR")
if not LLM:
    os.environ["APN_LLM_PROVIDER"] = "offline"
    os.environ["APN_LLM_FALLBACKS"] = "offline"
os.chdir(ROOT / "backend")

from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.db.base import Base  # noqa: E402
from app.db.session import SessionLocal, init_engine  # noqa: E402
from app.llm.router import reset_router  # noqa: E402
from app.main import create_app  # noqa: E402
from app.seed.loader import seed_master_data  # noqa: E402

SAMPLES = ROOT / "data" / "sample_invoices"
MANIFEST = json.loads((SAMPLES / "manifest.json").read_text(encoding="utf-8"))["files"]
ISOLATED = {"EC4_indus_inv1+inv2_combined.pdf"}
FIELDS = ["invoice_number", "invoice_date", "po_number", "vendor_gstin", "taxable_value", "cgst", "sgst", "igst", "grand_total"]


def fresh_app() -> TestClient:
    tmp = Path(tempfile.mkdtemp(prefix="apn-eval-"))
    os.environ["APN_DATABASE_URL"] = f"sqlite:///{(tmp / 'eval.db').as_posix()}"
    os.environ["APN_STORAGE_DIR"] = str(tmp / "storage")
    get_settings.cache_clear()
    reset_router()
    s = get_settings()
    s.ensure_dirs()
    Base.metadata.create_all(init_engine(s.database_url))
    with SessionLocal() as db:
        seed_master_data(db, s.data_dir)
    return TestClient(create_app())


def same(field: str, got, want) -> bool:
    if want is None:
        return got in (None, "", "0", "0.00")          # absent on the invoice → must not be invented
    if got is None:
        return False
    if field in ("taxable_value", "cgst", "sgst", "igst", "grand_total"):
        return D(str(got)) == D(str(want))
    return str(got) == str(want)


def expected_ok(expected: str, outcome: dict) -> bool:
    if expected.startswith(("UPLOAD_REJECTED", "DOCUMENT_REJECTED")):
        return outcome["kind"] == "rejected_upload" and outcome["code"] == expected.split(":")[1]
    if expected == "APPROVED x2":
        return outcome["statuses"] == ["APPROVED", "APPROVED"]
    allowed = [x.strip() for x in expected.split(" or ")]
    return len(outcome["statuses"]) == 1 and outcome["statuses"][0] in allowed


def run(client: TestClient, m: dict) -> dict:
    t0 = time.perf_counter()
    r = client.post("/api/invoices/upload", files={"file": (m["file"], (SAMPLES / m["file"]).read_bytes())})
    body = r.json()
    elapsed = time.perf_counter() - t0
    doc = client.get(f"/api/documents/{body['document']['id']}").json()["document"]
    out = {"file": m["file"], "scenario": m["scenario"], "expected": m["expected_status"], "seconds": round(elapsed, 2),
           "scanned": doc.get("has_text_layer") is False or doc.get("detected_type") in ("jpeg", "png"), "fields": {}, "llm": None}
    snap = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json() if r.status_code == 202 else None
    if doc["validation_status"] == "rejected" or (snap and snap["job"]["status"] == "rejected"):
        out.update(kind="rejected_upload", code=doc["validation_code"], statuses=[])
    else:
        out.update(kind="invoices", code=None, statuses=[i["status"] for i in snap["invoices"]],
                   codes=[i["decision_codes"] for i in snap["invoices"]])
        gts = (m["ground_truth"] or {}).get("invoices") or ([m["ground_truth"]] if m["ground_truth"] else [])
        for inv, gt in zip(snap["invoices"], gts):
            det = client.get(f"/api/invoices/{inv['id']}").json()
            i = det["invoice"]
            got = {f: i.get(f) for f in FIELDS}
            got["invoice_date"] = str(i["invoice_date"]) if i["invoice_date"] else None
            for f in FIELDS:
                out["fields"].setdefault(f, []).append({"ok": same(f, got[f], gt.get(f)), "got": got[f], "want": gt.get(f),
                                                        "invented": gt.get(f) is None and not same(f, got[f], None)})
            out["fields"].setdefault("line_count", []).append({"ok": len(det["line_items"]) == gt["line_count"],
                                                               "got": len(det["line_items"]), "want": gt["line_count"], "invented": False})
            out["llm"] = det["llm"]
        if m["file"].startswith("EC1"):  # unreadable: nothing may be extracted
            det = client.get(f"/api/invoices/{snap['invoices'][0]['id']}").json()["invoice"]
            out["nothing_invented_on_unreadable"] = all(det[f] in (None, "") for f in ("invoice_number", "grand_total", "vendor_gstin"))
    out["decision_ok"] = expected_ok(m["expected_status"], out)
    return out


def main() -> None:
    results = []
    client = fresh_app()
    for m in MANIFEST:
        if m["file"] not in ISOLATED:
            results.append(run(client, m))
            print(f"{m['file']:40} {'OK ' if results[-1]['decision_ok'] else 'MISS'} {results[-1]['seconds']:6.2f}s")
    for m in MANIFEST:
        if m["file"] in ISOLATED:
            results.append(run(fresh_app(), m))
            print(f"{m['file']:40} {'OK ' if results[-1]['decision_ok'] else 'MISS'} {results[-1]['seconds']:6.2f}s  (isolated)")

    dec_ok = sum(r["decision_ok"] for r in results)
    per_field = {}
    for r in results:
        for f, rows in r["fields"].items():
            agg = per_field.setdefault(f, {"ok": 0, "n": 0, "invented": 0, "errors": []})
            for row in rows:
                agg["n"] += 1
                agg["ok"] += row["ok"]
                agg["invented"] += row["invented"]
                if not row["ok"]:
                    agg["errors"].append(f"{r['file']}: got {row['got']!r}, expected {row['want']!r}")
    total_ok = sum(v["ok"] for v in per_field.values())
    total_n = sum(v["n"] for v in per_field.values())
    digital = [r["seconds"] for r in results if not r["scanned"] and r["kind"] == "invoices"]
    scanned = [r["seconds"] for r in results if r["scanned"] and r["kind"] == "invoices"]
    summary = {
        "mode": MODE, "files": len(results), "decisions_as_expected": dec_ok,
        "field_accuracy": round(total_ok / total_n, 4) if total_n else None, "fields_checked": total_n,
        "values_invented": sum(v["invented"] for v in per_field.values()),
        "nothing_invented_on_unreadable": next((r.get("nothing_invented_on_unreadable") for r in results if r["file"].startswith("EC1")), None),
        "median_seconds_digital": round(statistics.median(digital), 2) if digital else None,
        "median_seconds_scanned": round(statistics.median(scanned), 2) if scanned else None,
        "max_seconds": max(r["seconds"] for r in results),
        "per_field": {f: {k: v for k, v in a.items()} for f, a in per_field.items()},
        "llm_providers_seen": sorted({f"{r['llm']['provider']}/{r['llm']['model']}" for r in results if r.get("llm") and r["llm"].get("provider")}),
    }
    out_json = ROOT / "docs" / f"evaluation_{MODE}.json"
    out_json.write_text(json.dumps({"summary": summary, "results": results}, indent=2, default=str), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "per_field"}, indent=2))
    write_markdown()


def write_markdown() -> None:
    """docs/evaluation.md from whichever evaluation_*.json files exist (offline and/or LLM)."""
    runs = {m: json.loads((ROOT / "docs" / f"evaluation_{m}.json").read_text(encoding="utf-8"))
            for m in ("offline", "llm") if (ROOT / "docs" / f"evaluation_{m}.json").exists()}
    lines = ["# AP Nexus — Measured evaluation", "",
             "Generated by `scripts/evaluate.py` (real API, throwaway database, synthetic demo set). Re-run to reproduce.", ""]
    lines += ["## Summary", "", "| Metric | " + " | ".join(f"{m} run" for m in runs) + " |", "|---|" + "---|" * len(runs)]
    def row(label, fn):
        lines.append(f"| {label} | " + " | ".join(fn(r["summary"]) for r in runs.values()) + " |")
    row("Files processed", lambda s: str(s["files"]))
    row("Decisions as expected", lambda s: f"{s['decisions_as_expected']} / {s['files']}")
    row("Field accuracy (vs ground truth)", lambda s: f"{s['field_accuracy']*100:.1f}% of {s['fields_checked']} values")
    row("Values invented where the invoice had none", lambda s: str(s["values_invented"]))
    row("Unreadable scan: nothing extracted or guessed", lambda s: "yes" if s["nothing_invented_on_unreadable"] else "NO")
    row("Median time — digital PDF", lambda s: f"{s['median_seconds_digital']} s")
    row("Median time — scanned / photo", lambda s: f"{s['median_seconds_scanned']} s")
    row("Slowest file", lambda s: f"{s['max_seconds']} s")
    row("LLM used", lambda s: ", ".join(s["llm_providers_seen"]) or "none (offline rule parser)")
    lines += ["", "## Per field", "", "| Field | " + " | ".join(runs) + " |", "|---|" + "---|" * len(runs)]
    fields = list(next(iter(runs.values()))["summary"]["per_field"])
    for f in fields:
        lines.append(f"| {f} | " + " | ".join(f"{r['summary']['per_field'][f]['ok']}/{r['summary']['per_field'][f]['n']}" for r in runs.values()) + " |")
    for m, r in runs.items():
        errs = [e for f in r["summary"]["per_field"].values() for e in f["errors"]]
        if errs:
            lines += ["", f"Field mismatches ({m}):", ""] + [f"* {e}" for e in errs]
    lines += ["", "## Per scenario", "", "| File | Scenario | Expected | " + " | ".join(runs) + " |", "|---|---|---|" + "---|" * len(runs)]
    by_file = {m: {x["file"]: x for x in r["results"]} for m, r in runs.items()}
    for x in next(iter(runs.values()))["results"]:
        cells = []
        for m in runs:
            y = by_file[m][x["file"]]
            got = f"rejected upload ({y['code']})" if y["kind"] == "rejected_upload" else " + ".join(y["statuses"])
            cells.append(f"{'✅' if y['decision_ok'] else '❌'} {got} ({y['seconds']} s)")
        lines.append(f"| {x['file']} | {x['scenario']} | {x['expected']} | " + " | ".join(cells) + " |")
    lines += ["", "Times are end-to-end per file on this machine (CPU only, inline processing): upload, validation, OCR when",
              "needed, extraction, all checks, decision. The LLM run uses the response cache when the same text was seen before.", ""]
    (ROOT / "docs" / "evaluation.md").write_text("\n".join(lines), encoding="utf-8")
    print("wrote docs/evaluation.md")


if __name__ == "__main__":
    main()
