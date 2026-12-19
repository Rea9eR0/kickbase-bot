import json
import stat
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from kickbase_bot.client import KickbaseClient, KickbaseError


def make_client(tmp_path, handler, **kw):
    http = httpx.Client(base_url="https://api.test", transport=httpx.MockTransport(handler))
    return KickbaseClient("me@example.com", "secret", tmp_path / ".token.json", request_delay=0, http=http, **kw)


def expiry(hours=24):
    return (datetime.now(UTC) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_logs_in_once_caches_token_and_relogs_on_401(tmp_path):
    calls = {"login": 0, "get": 0}

    def handler(req: httpx.Request):
        if req.url.path == "/v4/user/login":
            calls["login"] += 1
            assert json.loads(req.content)["em"] == "me@example.com"
            return httpx.Response(200, json={"tkn": f"t{calls['login']}", "tknex": expiry()})
        calls["get"] += 1
        if req.headers["Authorization"] == "Bearer t1" and calls["get"] == 3:
            return httpx.Response(401)  # token revoked on the server
        return httpx.Response(200, json={"token": req.headers["Authorization"]})

    c = make_client(tmp_path, handler)
    assert c.get("/a") == {"token": "Bearer t1"}
    assert c.get("/b") == {"token": "Bearer t1"}
    assert calls["login"] == 1
    assert c.get("/c") == {"token": "Bearer t2"}  # re-logged in after the 401
    assert calls["login"] == 2

    token_file = tmp_path / ".token.json"
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert "secret" not in token_file.read_text()

    # A new client reuses the cached token instead of logging in again.
    c2 = make_client(tmp_path, handler)
    c2.get("/d")
    assert calls["login"] == 2


def test_failed_login_and_errors_do_not_leak_password(tmp_path):
    def handler(req):
        return httpx.Response(403, json={"err": 1})

    c = make_client(tmp_path, handler)
    with pytest.raises(KickbaseError) as exc:
        c.get("/x")
    assert "secret" not in str(exc.value)


def test_response_hook_sees_every_body(tmp_path):
    seen = []

    def handler(req):
        if req.url.path == "/v4/user/login":
            return httpx.Response(200, json={"tkn": "t", "tknex": expiry()})
        return httpx.Response(200, json={"ok": True})

    c = make_client(tmp_path, handler, on_response=lambda p, q, b: seen.append((p, q, b)))
    c.market("L1")
    assert seen == [("/v4/leagues/L1/market", None, {"ok": True})]
