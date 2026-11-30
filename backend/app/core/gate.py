"""Optional shared-password gate for demo deployments (APN_DEMO_PASSWORD).

When the variable is set, every request except the health check needs a valid gate cookie — the dashboard
files, the API, /docs. Visitors get a small sign-in page; the cookie is an HMAC derived from the password,
so changing the password signs everyone out. Failed attempts are slowed and rate-limited per client.
This protects a demo link; it is not user authentication (APN_REQUIRE_AUTH + tokens is that).
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import time
from collections import defaultdict, deque

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.core.config import get_settings

COOKIE = "apn_gate"
OPEN_PATHS = {"/api/health", "/favicon.svg"}
MAX_FAILURES, WINDOW_S = 10, 600
_failures: dict[str, deque] = defaultdict(deque)


def gate_token(password: str) -> str:
    key = hashlib.sha256(f"apn-gate:{password}".encode()).digest()
    return hmac.new(key, b"access-granted", hashlib.sha256).hexdigest()


def _client(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "unknown")


def _https(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"


def _safe_next(value: str | None) -> str:
    v = (value or "/").strip()
    return v if v.startswith("/") and not v.startswith("//") and "\\" not in v else "/"


def _page(error: str | None = None, next_path: str = "/") -> str:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AP Nexus — sign in</title><link rel="icon" href="/favicon.svg">
<style>
:root{{color-scheme:light dark}}body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f4f6f9;font:15px/1.5 "Segoe UI",system-ui,sans-serif;color:#16191f}}
@media (prefers-color-scheme:dark){{body{{background:#111214;color:#eceef1}}.card{{background:#191a1d!important;border-color:#2d2f34!important}}input{{background:#111214!important;color:#eceef1!important;border-color:#3b3e44!important}}}}
.card{{width:min(380px,92vw);background:#fff;border:1px solid #e2e6ec;border-radius:14px;padding:28px;box-shadow:0 10px 30px rgba(16,24,40,.08)}}
h1{{font-size:19px;margin:0 0 4px}}p{{margin:0 0 18px;color:#7c8594;font-size:13.5px}}
label{{display:block;font-size:12.5px;font-weight:600;margin-bottom:6px}}input{{width:100%;box-sizing:border-box;height:40px;border:1px solid #cfd5de;border-radius:8px;padding:0 12px;font-size:15px}}
button{{margin-top:14px;width:100%;height:40px;border:0;border-radius:8px;background:#1b64be;color:#fff;font-weight:600;font-size:14.5px;cursor:pointer}}
.err{{background:#fdecec;color:#b02425;border-radius:8px;padding:8px 12px;margin:0 0 14px}}.brand{{display:flex;gap:10px;align-items:center;margin-bottom:18px}}
</style></head><body><form class="card" method="post" action="/api/gate/login">
<div class="brand"><img src="/favicon.svg" width="34" height="34" alt=""><div><h1>AP Nexus</h1><p style="margin:0">Invoice intelligence — demo</p></div></div>
<p>This demo is password-protected. Enter the access password you were given.</p>{err}
<label for="pw">Access password</label><input id="pw" name="password" type="password" autocomplete="current-password" autofocus required>
<input type="hidden" name="next" value="{html.escape(next_path)}"><button type="submit">Continue</button></form></body></html>"""


def install_gate(app: FastAPI) -> None:
    @app.middleware("http")
    async def demo_gate(request: Request, call_next):  # noqa: ANN202
        password = get_settings().demo_password
        if not password:
            return await call_next(request)
        path = request.url.path
        token = gate_token(password)

        if path == "/api/gate/login" and request.method == "POST":
            who = _client(request)
            q = _failures[who]
            now = time.monotonic()
            while q and now - q[0] > WINDOW_S:
                q.popleft()
            if len(q) >= MAX_FAILURES:
                return HTMLResponse(_page("Too many attempts — try again in a few minutes."), status_code=429)
            form = await request.form()
            given = str(form.get("password") or "")
            nxt = _safe_next(str(form.get("next") or "/"))
            if hmac.compare_digest(given.encode(), password.encode()):
                q.clear()
                resp: Response = RedirectResponse(nxt, status_code=303)
                secure = _https(request)
                resp.set_cookie(COOKIE, token, max_age=12 * 3600, httponly=True, secure=secure,
                                samesite="none" if secure else "lax", path="/")
                return resp
            q.append(now)
            await asyncio.sleep(0.8)  # slow down guessing
            return HTMLResponse(_page("That password is not correct.", nxt), status_code=401)

        if path == "/api/gate/logout":
            resp = RedirectResponse("/", status_code=303)
            resp.delete_cookie(COOKIE, path="/")
            return resp

        cookie = request.cookies.get(COOKIE, "")
        if path in OPEN_PATHS or (cookie and hmac.compare_digest(cookie, token)):
            return await call_next(request)
        if path.startswith("/api/") or path == "/openapi.json":
            return JSONResponse({"detail": "Access password required", "gate": True}, status_code=401)
        return HTMLResponse(_page(next_path=_safe_next(path)), status_code=401)
