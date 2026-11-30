"""EC-4 demo — cumulative overbilling across split invoices, against a RUNNING server.

    backend/.venv/Scripts/python scripts/demo_ec4.py [--base-url http://localhost:8000] [--reset]

Sequence:
  1. (optional --reset) wipe demo data and re-seed master data
  2. seed EC-4 history: invoices 1 (₹40,000) and 2 (₹35,000) of PO-2026-0501, processed through the real
     pipeline — idempotent, so running it twice does nothing the second time
  3. upload invoice 3 (₹40,000) live and follow its job
  4. print the PO utilisation and the findings: ₹15,000 over the ₹1,00,000 PO, nothing reserved
"""
import argparse
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
ADMIN = {"X-User-Token": "dev-admin-token"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--reset", action="store_true", help="wipe all demo data first")
    args = ap.parse_args()
    c = httpx.Client(base_url=args.base_url, headers=ADMIN, timeout=120)
    c.get("/api/health").raise_for_status()
    if args.reset:
        print("1. reset:", c.post("/api/demo/reset").json()["status"])
    seeded = c.post("/api/demo/seed-history").json()
    print("2. EC-4 history (PO-2026-0501):")
    for r in seeded["results"]:
        alloc = r.get("allocation") or {}
        print(f"   {r['file']:32} {r['action']:28} {r['invoice']}  {alloc.get('status', '')} {alloc.get('amount', '')}")
    inv3 = ROOT / "data" / "sample_invoices" / "EC4_indus_inv3_IPI-0502.pdf"
    up = c.post("/api/invoices/upload", files={"file": (inv3.name, inv3.read_bytes(), "application/pdf")}).json()
    job = up["job"]["id"]
    print(f"3. uploaded {inv3.name} → job {job[:8]}…")
    for _ in range(120):
        snap = c.get(f"/api/jobs/{job}/snapshot").json()
        if snap["job"]["status"] in ("completed", "completed_with_errors", "failed", "rejected"):
            break
        time.sleep(0.5)
    inv = snap["invoices"][0]
    print(f"   {inv['public_id']} status={inv['status']} findings={inv['decision_codes']}")
    for st in snap["job"]["stages"]:
        if st["key"] in ("po_match", "grn_match"):
            print(f"   {st['key']:10} {st['status']:8} {st['summary']}")
    rec = c.get(f"/api/invoices/{inv['id']}/reconciliation").json()
    print("4. PO-2026-0501 utilisation:")
    for a in rec["po"]["allocations"]:
        print(f"   {a['public_id']}  {a['invoice_number']}  {a['status']:9} ₹{a['amount']}")
    print(f"   PO value ₹{rec['po']['taxable_total']}; this invoice not reserved: "
          f"{'PO_OVERBILLED' in inv['decision_codes']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
