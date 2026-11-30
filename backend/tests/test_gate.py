"""Shared-password gate for demo deployments (APN_DEMO_PASSWORD)."""
from __future__ import annotations

import pytest

from app.core import gate
from app.core.config import get_settings

PW = "correct-horse-battery-7"


@pytest.fixture
def gated(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "demo_password", PW)
    gate._failures.clear()
    client.cookies.clear()
    return client


def test_no_gate_by_default(client):
    assert get_settings().demo_password is None
    assert client.get("/api/invoices").status_code == 200


def test_everything_but_health_is_locked(gated):
    assert gated.get("/api/health").status_code == 200
    r = gated.get("/api/invoices")
    assert r.status_code == 401 and r.json() == {"detail": "Access password required", "gate": True}
    for p in ("/", "/invoices/1", "/docs"):
        r = gated.get(p)
        assert r.status_code == 401 and 'action="/api/gate/login"' in r.text, p
    assert gated.get("/openapi.json").status_code == 401
    assert gated.post("/api/invoices/upload", files={"file": ("x.pdf", b"%PDF-1.4")}).status_code == 401


def test_wrong_password_is_refused_and_correct_one_grants_access(gated):
    r = gated.post("/api/gate/login", data={"password": "guess", "next": "/"}, follow_redirects=False)
    assert r.status_code == 401 and "not correct" in r.text and gate.COOKIE not in r.cookies
    r = gated.post("/api/gate/login", data={"password": PW, "next": "/reviews"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/reviews"
    assert "httponly" in r.headers["set-cookie"].lower()
    assert gated.get("/api/invoices").status_code == 200        # cookie now sent by the client
    gated.get("/api/gate/logout", follow_redirects=False)
    gated.cookies.clear()
    assert gated.get("/api/invoices").status_code == 401


def test_open_redirects_are_not_possible(gated):
    for nxt in ("//evil.example", "https://evil.example", "\\\\evil", "evil"):
        r = gated.post("/api/gate/login", data={"password": PW, "next": nxt}, follow_redirects=False)
        assert r.headers["location"] == "/", nxt


def test_guessing_is_rate_limited(gated):
    for _ in range(gate.MAX_FAILURES):
        gated.post("/api/gate/login", data={"password": "nope"})
    r = gated.post("/api/gate/login", data={"password": PW}, follow_redirects=False)
    assert r.status_code == 429                                  # even the right password, until the window passes


def test_changing_the_password_signs_everyone_out(gated, monkeypatch):
    gated.post("/api/gate/login", data={"password": PW}, follow_redirects=False)
    assert gated.get("/api/invoices").status_code == 200
    monkeypatch.setattr(get_settings(), "demo_password", "a-new-password-9")
    assert gated.get("/api/invoices").status_code == 401


def test_cookie_is_secure_behind_https_proxy(gated):
    r = gated.post("/api/gate/login", data={"password": PW}, headers={"X-Forwarded-Proto": "https"}, follow_redirects=False)
    sc = r.headers["set-cookie"].lower()
    assert "secure" in sc and "samesite=none" in sc
