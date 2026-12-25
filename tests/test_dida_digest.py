import io
import json
import logging
import urllib.error
from datetime import date
from http.client import IncompleteRead

import pytest

from ai_daily_digest import cli, dida
from ai_daily_digest.config import Config


@pytest.fixture
def cfg(tmp_path):
    return Config(state_dir=tmp_path / "state", vault_dir=tmp_path / "vault")


@pytest.fixture
def configured(cfg):
    cfg.state_dir.mkdir()
    (cfg.state_dir / "dida_token.json").write_text(
        json.dumps({"access_token": "test-only-token"}), encoding="utf-8"
    )
    return cfg


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


def test_unconfigured_dida_is_silently_omitted(cfg, monkeypatch, caplog):
    def no_network(*args, **kwargs):
        pytest.fail("unconfigured digest must not contact Dida")

    monkeypatch.setattr(dida.urllib.request, "urlopen", no_network)
    with caplog.at_level(logging.WARNING):
        assert cli.dida_section(cfg) == []
    assert not caplog.records
    assert not cfg.state_dir.exists()


def test_401_digest_suggests_reauthorization_without_response_leaks(configured, monkeypatch, caplog):
    def unauthorized(*args, **kwargs):
        raise urllib.error.HTTPError(
            dida.API + "/project", 401, "private-server-detail", {},
            io.BytesIO(b"private-server-body"),
        )

    monkeypatch.setattr(dida.urllib.request, "urlopen", unauthorized)
    text = "\n".join(cli.dida_section(configured))
    assert "读取失败" in text
    assert "401" in text
    assert "dida token" in text
    assert "dida auth" in text
    for secret in ("test-only-token", "private-server-detail", "private-server-body"):
        assert secret not in text + caplog.text


@pytest.mark.parametrize("failure", [
    urllib.error.URLError("private-network-detail"),
    ConnectionResetError("private-network-detail"),
    TimeoutError("private-network-detail"),
    IncompleteRead(b"private-partial-body", 100),
])
def test_network_failures_degrade_to_digest_notice(configured, monkeypatch, caplog, failure):
    def interrupted(*args, **kwargs):
        if isinstance(failure, IncompleteRead):
            return Response(failure)
        raise failure

    monkeypatch.setattr(dida.urllib.request, "urlopen", interrupted)
    text = "\n".join(cli.dida_section(configured))
    assert "## 滴答清单" in text
    assert "读取失败" in text
    for secret in ("test-only-token", "private-network-detail", "private-partial-body"):
        assert secret not in text + caplog.text


def test_non_json_response_degrades_without_exposing_body(configured, monkeypatch, caplog):
    monkeypatch.setattr(
        dida.urllib.request, "urlopen",
        lambda *args, **kwargs: Response(b"<html>private-proxy-error</html>"),
    )
    text = "\n".join(cli.dida_section(configured))
    assert "读取失败" in text
    assert "JSON" in text
    assert "private-proxy-error" not in text + caplog.text


@pytest.mark.parametrize("path,payload", [
    ("/project", {"unexpected": "private-response-data"}),
    ("/project", ["private-response-data"]),
    ("/project/inbox/data", {"tasks": "private-response-data"}),
    ("/project/inbox/data", {"tasks": ["private-response-data"]}),
])
def test_malformed_api_shapes_degrade_safely(configured, monkeypatch, caplog, path, payload):
    def malformed(cfg, method, requested_path, payload_arg=None):
        return payload if requested_path == path else []

    monkeypatch.setattr(dida, "_api", malformed)
    text = "\n".join(cli.dida_section(configured))
    assert "读取失败" in text
    assert "private-response-data" not in text + caplog.text


def test_unexpected_exception_has_generic_digest_notice(cfg, monkeypatch, caplog):
    def broken(*args, **kwargs):
        raise RuntimeError("private-unexpected-detail")

    monkeypatch.setattr(dida, "due_tasks", broken)
    text = "\n".join(cli.dida_section(cfg))
    assert "读取失败" in text
    assert "private-unexpected-detail" not in text + caplog.text


def test_checklist_tasks_are_included_and_notes_excluded(cfg, monkeypatch):
    today = date.today()
    due = today.strftime("%Y-%m-%dT12:00:00+0000")
    responses = {
        "/project": [
            {"id": "tasks", "name": "任务清单", "kind": "TASK"},
            {"id": "notes", "name": "笔记清单", "kind": "NOTE"},
        ],
        "/project/inbox/data": {"tasks": []},
        "/project/tasks/data": {"tasks": [
            {"title": "checklist-visible", "kind": "CHECKLIST", "dueDate": due},
            {"title": "task-visible", "kind": "TEXT", "dueDate": due},
            {"title": "note-hidden", "kind": "NOTE", "dueDate": due},
        ]},
    }
    requested = []

    def api(cfg, method, path, payload=None):
        requested.append(path)
        return responses[path]

    monkeypatch.setattr(dida, "_api", api)
    text = "\n".join(cli.dida_section(cfg))
    assert "checklist-visible" in text
    assert "task-visible" in text
    assert "note-hidden" not in text
    assert "/project/notes/data" not in requested
    assert "读取失败" not in text
