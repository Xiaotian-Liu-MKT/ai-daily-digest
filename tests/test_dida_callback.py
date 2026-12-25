from __future__ import annotations

from types import SimpleNamespace

import pytest

from ai_daily_digest import dida
from ai_daily_digest.config import Config


class CallbackServer:
    """Small HTTPServer substitute that dispatches supplied callback URLs."""

    actions: list[str] = []
    instance = None

    def __init__(self, address, handler):
        self.address = address
        self.handler = handler
        self.timeout = None
        self.closed = False
        type(self).instance = self

    def handle_request(self):
        if not self.actions:
            return
        request = object.__new__(self.handler)
        request.path = self.actions.pop(0)
        request.wfile = SimpleNamespace(write=lambda value: None)
        request.send_response = lambda code: None
        request.send_header = lambda *args: None
        request.end_headers = lambda: None
        request.send_error = lambda *args: None
        request.do_GET()

    def server_close(self):
        self.closed = True


def configured(tmp_path):
    return Config(
        state_dir=tmp_path,
        dida_client_id="client",
        dida_client_secret="secret",
        dida_redirect_uri="http://127.0.0.1:8766/callback",
    )


def test_authorize_ignores_unrelated_request_and_closes_server(monkeypatch, tmp_path):
    cfg = configured(tmp_path)
    CallbackServer.actions = ["/favicon.ico", "/callback?code=one-time-code&state=fixed-state"]
    saved = {}
    monkeypatch.setattr(dida, "HTTPServer", CallbackServer)
    monkeypatch.setattr(dida.secrets, "token_urlsafe", lambda size: "fixed-state")
    monkeypatch.setattr(dida.webbrowser, "open", lambda url: True)
    monkeypatch.setattr(dida, "_request", lambda *args, **kwargs: {"access_token": "token"})
    monkeypatch.setattr(dida, "_save_token", lambda cfg, token: saved.update(token), raising=False)

    dida.authorize(cfg)

    assert saved["access_token"] == "token"
    assert CallbackServer.instance.closed
    assert CallbackServer.instance.timeout == 1


def test_authorize_does_not_disclose_callback_values(monkeypatch, tmp_path):
    cfg = configured(tmp_path)
    CallbackServer.actions = ["/callback?error=access_denied&state=private-state&code=private-code"]
    monkeypatch.setattr(dida, "HTTPServer", CallbackServer)
    monkeypatch.setattr(dida.webbrowser, "open", lambda url: True)

    with pytest.raises(dida.DidaError, match="declined or failed") as exc:
        dida.authorize(cfg)

    assert "private-state" not in str(exc.value)
    assert "private-code" not in str(exc.value)
    assert CallbackServer.instance.closed


def test_authorize_timeout_closes_server(monkeypatch, tmp_path):
    cfg = configured(tmp_path)
    CallbackServer.actions = []
    ticks = iter((0, 301))
    monkeypatch.setattr(dida, "HTTPServer", CallbackServer)
    monkeypatch.setattr(dida.webbrowser, "open", lambda url: True)
    monkeypatch.setattr(dida.clock, "monotonic", lambda: next(ticks))

    with pytest.raises(dida.DidaError, match="within 5 minutes"):
        dida.authorize(cfg)

    assert CallbackServer.instance.closed
