"""The pipeline runs as LangGraph state graphs: structure, and the route each scenario actually takes."""
from __future__ import annotations

import sys

from sqlalchemy import select

from app.models import AuditLog
from app.workflow import orchestrator
from app.workflow.graph import describe, document_graph, invoice_graph
from app.workflow.orchestrator import Ctx, DOC_STAGES, INVOICE_STAGES, StageOutcome, _run
from tests.conftest import sample

FULL = list(INVOICE_STAGES)


def _route(client, db, name):
    body = client.post("/api/invoices/upload", files={"file": (name, sample(name))}).json()
    snap = client.get(f"/api/jobs/{body['job']['id']}/snapshot").json()
    db.rollback(); db.expire_all()
    ev = db.scalars(select(AuditLog).where(AuditLog.job_id == body["job"]["id"], AuditLog.event_type == "graph_route")
                    .order_by(AuditLog.id)).all()
    return snap, [e.data["route"] for e in ev]


def test_graphs_compile_with_the_pipeline_stages_and_conditional_routing():
    d = describe()
    assert d["engine"] == "LangGraph"
    assert d["document"]["nodes"] == [*DOC_STAGES, "unreadable", "not_invoice", "invoices"]
    assert d["invoice"]["nodes"] == [*FULL, "finalise_stopped"]
    inv_edges = d["invoice"]["edges"]
    # every stage can divert to finalise_stopped; the happy path chains the stages in order
    for k in FULL:
        assert {"source": k, "target": "finalise_stopped", "conditional": True} in inv_edges, k
    for a, b in zip(FULL, FULL[1:]):
        assert {"source": a, "target": b, "conditional": True} in inv_edges
    assert "graph TD" in d["invoice"]["mermaid"] or "flowchart" in d["invoice"]["mermaid"]
    assert document_graph() is document_graph() and invoice_graph() is invoice_graph()  # compiled once


def test_clean_invoice_walks_every_stage(client, db):
    snap, routes = _route(client, db, "H1_sahyadri_SOS-1142.pdf")
    assert snap["invoices"][0]["status"] == "APPROVED"
    assert routes == [FULL]


def test_incomplete_invoice_branches_to_finalise_after_completeness(client, db):
    snap, routes = _route(client, db, "EC2_kaveri_missing_fields.pdf")
    assert snap["invoices"][0]["status"] == "PENDING"
    assert routes == [["completeness", "finalise_stopped"]]
    stages = {s["key"]: s["status"] for s in snap["invoices"][0]["pipeline"]}
    assert stages["vendor"] == "skipped" and stages["decision"] == "warning"


def test_confirmed_duplicate_branches_after_duplicate_detection(client, db):
    _route(client, db, "H1_sahyadri_SOS-1142.pdf")
    snap, routes = _route(client, db, "EC3a_sahyadri_resent_scan.jpg")
    assert snap["invoices"][0]["status"] == "REJECTED"
    assert routes == [["completeness", "vendor", "tax", "arithmetic", "duplicates", "finalise_stopped"]]


def test_multi_invoice_document_runs_the_invoice_graph_once_per_invoice(client, db):
    snap, routes = _route(client, db, "EC4_indus_inv1+inv2_combined.pdf")
    assert [i["status"] for i in snap["invoices"]] == ["APPROVED", "APPROVED"]
    assert routes == [FULL, FULL]


def test_document_level_branches(client, db):
    snap, routes = _route(client, db, "EC1_unreadable_scan.jpg")          # → unreadable node, no invoice graph
    assert snap["invoices"][0]["decision_codes"] == ["UNREADABLE_DOCUMENT"] and routes == []
    snap, routes = _route(client, db, "EC8_IMG_2041_wrong_attachment.jpg")  # → not_invoice node
    assert snap["job"]["status"] == "rejected" and snap["invoices"] == [] and routes == []


def test_inline_runner_preserves_invoice_and_early_stop_routes(client, db, app_env):
    app_env.workflow_engine = "inline"
    snap, routes = _route(client, db, "H1_sahyadri_SOS-1142.pdf")
    assert snap["invoices"][0]["status"] == "APPROVED"
    assert routes == [FULL]

    snap, routes = _route(client, db, "EC2_kaveri_missing_fields.pdf")
    assert snap["invoices"][0]["status"] == "PENDING"
    assert routes == [["completeness", "finalise_stopped"]]


def test_inline_runner_does_not_import_langgraph(monkeypatch, app_env):
    app_env.workflow_engine = "inline"
    monkeypatch.setitem(sys.modules, "app.workflow.graph", None)
    monkeypatch.setattr(orchestrator, "_stage_start", lambda *_: 0.0)
    monkeypatch.setattr(orchestrator, "_stage_finish", lambda *_: None)
    for key in DOC_STAGES:
        monkeypatch.setattr(orchestrator, {"quality": "stage_quality", "text_extraction": "stage_text_extraction",
                                           "structuring": "stage_structuring"}[key],
                            lambda *_args, key=key: StageOutcome("passed", key))
    completed = []
    monkeypatch.setattr(orchestrator, "_process_all_invoices", lambda _ctx: completed.append(True))
    ctx = Ctx(job_id="test", document_id=1, content=b"", kind="pdf", settings=app_env, cfg={}, company={})

    _run(ctx)

    assert completed == [True]


def test_inline_workflow_description_does_not_claim_langgraph(client, app_env):
    app_env.workflow_engine = "inline"
    data = client.get("/api/workflow/graph").json()
    assert data["engine"] == "Inline stage runner"
    assert data["document"]["nodes"] == [*DOC_STAGES, "unreadable", "not_invoice", "invoices"]
    assert data["invoice"]["nodes"] == [*FULL, "finalise_stopped"]


def test_workflow_graph_endpoint(client):
    r = client.get("/api/workflow/graph").json()
    assert r["engine"] == "LangGraph" and r["invoice"]["nodes"][-1] == "finalise_stopped" and "mermaid" in r["document"]
