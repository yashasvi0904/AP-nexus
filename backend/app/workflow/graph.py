"""LangGraph orchestration of the AP Nexus pipeline.

Two compiled LangGraph state graphs drive processing; the stage logic itself is unchanged deterministic code
(the LLM is used only inside field extraction, to interpret text — code makes every decision):

* **Document graph** — quality → text_extraction → structuring → route:
    unreadable   → finalise as PENDING (UNREADABLE_DOCUMENT), nothing guessed
    not_invoice  → reject the upload (no invoice, no financial decision)
    invoices     → run the invoice graph for every invoice found (failures isolated per invoice)

* **Invoice graph** — completeness → vendor → tax → arithmetic → duplicates → po_match → grn_match →
  exceptions → decision, with a conditional edge after every stage: a stage that stops the invoice
  (incomplete, confirmed/probable duplicate, …) routes to `finalise_stopped`, which marks the remaining
  stages skipped and lets the decision engine decide on the evidence gathered so far.

Graphs are compiled once and are safe to invoke concurrently (no checkpointer: runtime objects such as the DB
session live in the state for the duration of one invocation; durable state is the database itself).
"""
from __future__ import annotations

import threading
from importlib.metadata import version
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from app.workflow import orchestrator as o


class DocumentState(TypedDict, total=False):
    ctx: Any
    stopped_at: str | None
    stop: str | None
    summary: str | None


class InvoiceState(TypedDict, total=False):
    ctx: Any
    db: Any
    inv: Any
    ex: Any
    st: Any
    stopped: str | None
    hint: dict | None
    route: list[str]


# ---------------------------------------------------------------------------- document graph
def _doc_node(key: str):
    fn = {"quality": o.stage_quality, "text_extraction": o.stage_text_extraction, "structuring": o.stage_structuring}[key]

    def node(state: DocumentState) -> DocumentState:
        ctx = state["ctx"]
        t0 = o._stage_start(ctx, key)
        outcome = fn(ctx)
        o._stage_finish(ctx, key, t0, outcome)
        return {"stopped_at": key if outcome.stop else None, "stop": outcome.stop, "summary": outcome.summary}
    node.__name__ = f"doc_{key}"
    return node


def _doc_route(next_key: str):
    def route(state: DocumentState) -> str:
        if state.get("stop") == "UNREADABLE":
            return "unreadable"
        if state.get("stop") == "NOT_AN_INVOICE":
            return "not_invoice"
        return next_key
    return route


def _unreadable(state: DocumentState) -> DocumentState:
    ctx = state["ctx"]
    o._skip_doc_stages_after(ctx, state["stopped_at"], "Document unreadable — stopped before extracting or matching anything")
    o._finalise_unreadable(ctx)
    o._sync_job_invoice_stages(ctx)  # the run view shows the decision that was made (PENDING), not "skipped"
    o._complete(ctx, "completed")
    return {}


def _not_invoice(state: DocumentState) -> DocumentState:
    ctx = state["ctx"]
    o._skip_doc_stages_after(ctx, state["stopped_at"], "Not an invoice — upload rejected")
    o._finalise_not_invoice(ctx, state.get("summary") or "")
    o._complete(ctx, "rejected")
    return {}


def _invoices(state: DocumentState) -> DocumentState:
    o._process_all_invoices(state["ctx"])
    return {}


def build_document_graph():
    g = StateGraph(DocumentState)
    keys = list(o.DOC_STAGES)
    for k in keys:
        g.add_node(k, _doc_node(k))
    g.add_node("unreadable", _unreadable)
    g.add_node("not_invoice", _not_invoice)
    g.add_node("invoices", _invoices)
    g.set_entry_point(keys[0])
    for i, k in enumerate(keys):
        nxt = keys[i + 1] if i + 1 < len(keys) else "invoices"
        g.add_conditional_edges(k, _doc_route(nxt), {nxt: nxt, "unreadable": "unreadable", "not_invoice": "not_invoice"})
    for terminal in ("unreadable", "not_invoice", "invoices"):
        g.add_edge(terminal, END)
    return g.compile()


# ---------------------------------------------------------------------------- invoice graph
def _inv_node(key: str):
    def node(state: InvoiceState) -> InvoiceState:
        outcome, hint = o._run_invoice_stage(state["ctx"], state["db"], state["inv"], state["ex"], state["st"], key)
        return {"stopped": key if outcome.stop else None, "hint": hint or state.get("hint"),
                "route": [*state.get("route", []), key]}
    node.__name__ = f"invoice_{key}"
    return node


def _inv_route(next_key: str):
    def route(state: InvoiceState) -> str:
        return "finalise_stopped" if state.get("stopped") else next_key
    return route


def _finalise_stopped(state: InvoiceState) -> InvoiceState:
    o._finalise_stopped(state["ctx"], state["db"], state["inv"], state["stopped"], state.get("hint"))
    return {"route": [*state.get("route", []), "finalise_stopped"]}


def build_invoice_graph():
    g = StateGraph(InvoiceState)
    keys = list(o.INVOICE_STAGES)
    for k in keys:
        g.add_node(k, _inv_node(k))
    g.add_node("finalise_stopped", _finalise_stopped)
    g.set_entry_point(keys[0])
    for i, k in enumerate(keys):
        nxt = keys[i + 1] if i + 1 < len(keys) else END
        g.add_conditional_edges(k, _inv_route(nxt), {nxt: nxt, "finalise_stopped": "finalise_stopped"})
    g.add_edge("finalise_stopped", END)
    return g.compile()


# ---------------------------------------------------------------------------- compiled singletons
_lock = threading.Lock()
_graphs: dict[str, Any] = {}


def _get(name: str):
    with _lock:
        if name not in _graphs:
            _graphs[name] = build_document_graph() if name == "document" else build_invoice_graph()
        return _graphs[name]


def document_graph():
    return _get("document")


def invoice_graph():
    return _get("invoice")


def describe() -> dict[str, Any]:
    """The compiled graphs as data (nodes, edges, Mermaid) — rendered in the dashboard and the docs."""
    out: dict[str, Any] = {"engine": "LangGraph", "version": version("langgraph")}
    for name in ("document", "invoice"):
        gr = _get(name).get_graph()
        out[name] = {
            "nodes": [n for n in gr.nodes if n not in ("__start__", "__end__")],
            "edges": [{"source": e.source, "target": e.target, "conditional": bool(e.conditional)} for e in gr.edges],
            "mermaid": gr.draw_mermaid(),
        }
    return out
