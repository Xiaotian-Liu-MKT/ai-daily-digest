import json
import os
import subprocess
import sys
import urllib.error
from datetime import date

import pytest

from ai_daily_digest import cli, dida
from ai_daily_digest.config import Config


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    cfg = Config(state_dir=tmp_path / "state", vault_dir=tmp_path / "vault")
    cfg.state_dir.mkdir()
    (cfg.state_dir / "dida_token.json").write_text(
        json.dumps({"access_token": "test-only-token"}), encoding="utf-8"
    )
    monkeypatch.setattr(cli, "load_config", lambda: cfg)
    return cfg


def respond(monkeypatch, outcomes):
    """Serve urlopen from {path: bytes | Exception}; returns the requested (method, path) pairs."""
    calls = []

    def urlopen(req, timeout):
        path = req.full_url.removeprefix(dida.API)
        calls.append((req.get_method(), path))
        outcome = outcomes[path]
        if isinstance(outcome, Exception):
            raise outcome
        return Response(outcome)

    monkeypatch.setattr(dida.urllib.request, "urlopen", urlopen)
    return calls


def http_error(code):
    return urllib.error.HTTPError(dida.API, code, "", {}, None)


def test_piped_add_output_is_utf8_for_any_title():
    script = (
        "from ai_daily_digest import cli, dida\n"
        "from ai_daily_digest.config import Config\n"
        "cli.load_config = lambda: Config()\n"
        "dida._api = lambda cfg, method, path, payload=None: {'id': 'one', 'title': payload['title']}\n"
        "raise SystemExit(cli.main(['dida', 'add', '\\U0001f600 交稿', '--quadrant', '1']))\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"} | {"PYTHONIOENCODING": "gbk"}
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, env=env, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "已添加：\U0001f600 交稿" in proc.stdout.decode("utf-8")


def test_dida_command_runs_without_stdout(cfg, monkeypatch):
    respond(monkeypatch, {"/project": b"[]"})
    monkeypatch.setattr(sys, "stdout", None)
    assert cli.main(["dida", "lists"]) == 0


def test_add_with_empty_response_asks_to_check(cfg, monkeypatch, capsys):
    calls = respond(monkeypatch, {"/task": b""})
    assert cli.main(["dida", "add", "交稿", "--quadrant", "1"]) == 0
    out = capsys.readouterr().out
    assert "已提交" in out and "核对" in out and "已添加" not in out
    assert calls == [("POST", "/task")]


@pytest.mark.parametrize("failure", [
    TimeoutError(), ConnectionResetError(), urllib.error.URLError("lost"), b"<html>",
])
def test_add_without_usable_answer_reports_unknown_outcome(cfg, monkeypatch, capsys, failure):
    respond(monkeypatch, {"/task": failure})
    assert cli.main(["dida", "add", "交稿", "--quadrant", "1"]) == 1
    out = capsys.readouterr().out
    assert "结果不明" in out and "查找" in out


def test_add_with_server_error_reports_unknown_outcome_and_status(cfg, monkeypatch, capsys):
    respond(monkeypatch, {"/task": http_error(502)})
    assert cli.main(["dida", "add", "交稿", "--quadrant", "1"]) == 1
    out = capsys.readouterr().out
    assert "HTTP 502" in out and "结果不明" in out and "查找" in out


@pytest.mark.parametrize("args,outcomes", [
    ([], {"/task": http_error(403)}),
    (["--list", "论文"], {"/project": TimeoutError()}),
    (["--list", "论文"], {"/project": http_error(502)}),
])
def test_add_that_created_nothing_is_a_plain_failure(cfg, monkeypatch, capsys, args, outcomes):
    respond(monkeypatch, outcomes)
    assert cli.main(["dida", "add", "交稿", "--quadrant", "1", *args]) == 1
    assert "结果不明" not in capsys.readouterr().out


@pytest.mark.parametrize("outcomes", [
    {"/project": b""},
    {"/project": b"[]", "/project/inbox/data": b""},
])
def test_reads_reject_an_empty_response(cfg, monkeypatch, outcomes):
    respond(monkeypatch, outcomes)
    with pytest.raises(dida.DidaError, match="格式异常"):
        dida.due_tasks(cfg, date.today(), skipped=[])


def test_add_time_without_date_creates_nothing(cfg, monkeypatch, capsys):
    calls = respond(monkeypatch, {})
    assert cli.main(["dida", "add", "交稿", "--quadrant", "1", "--time", "00:00"]) == 1
    assert "--due" in capsys.readouterr().out
    assert calls == []


def lists_with(broken):
    task = {"title": "可见任务", "dueDate": f"{date.today()}T04:00:00+0000"}
    return {
        "/project": json.dumps([{"id": "bad", "name": "坏清单"}, {"id": "good", "name": "好清单"}]).encode(),
        "/project/inbox/data": b'{"tasks": []}',
        "/project/bad/data": broken,
        "/project/good/data": json.dumps({"tasks": [task]}).encode(),
    }


@pytest.mark.parametrize("broken", [
    http_error(403), http_error(404), TimeoutError(), b"", b"{}", b'{"tasks": [1]}', b'{"tasks": [{"title": null}]}',
])
def test_unreadable_list_is_named_and_the_others_are_kept(cfg, monkeypatch, capsys, broken):
    respond(monkeypatch, lists_with(broken))
    section = "\n".join(cli.dida_section(cfg))
    assert cli.main(["dida", "due"]) == 0
    for text in (section, capsys.readouterr().out):
        assert "可见任务" in text
        assert "读取失败，未列入：坏清单\n" in text


def test_401_on_one_list_fails_the_whole_read(cfg, monkeypatch):
    respond(monkeypatch, lists_with(http_error(401)))
    text = "\n".join(cli.dida_section(cfg))
    assert "401" in text and "可见任务" not in text


def test_all_lists_unreadable_is_a_failure(cfg, monkeypatch):
    outcomes = lists_with(http_error(500))
    outcomes["/project/inbox/data"] = outcomes["/project/good/data"] = http_error(500)
    respond(monkeypatch, outcomes)
    text = "\n".join(cli.dida_section(cfg))
    assert "读取失败：" in text and "无" not in text.splitlines()


def test_unreadable_list_raises_when_the_caller_does_not_collect_it(cfg, monkeypatch):
    respond(monkeypatch, lists_with(http_error(403)))
    with pytest.raises(dida.DidaError, match="403"):
        dida.due_tasks(cfg, date.today())
