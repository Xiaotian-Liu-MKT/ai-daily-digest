from __future__ import annotations

import io
import json
from pathlib import Path
import urllib.error
from unittest.mock import Mock

import pytest

from ai_daily_digest import dida
from ai_daily_digest.config import Config


@pytest.fixture
def cfg(tmp_path):
    return Config(state_dir=tmp_path / "state")


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    opener = Mock(side_effect=AssertionError("tests must mock network access"))
    monkeypatch.setattr(dida.urllib.request, "urlopen", opener)
    return opener


def seed_token(cfg, value="old-private-token"):
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    path = dida._token_path(cfg)
    path.write_text(json.dumps({"access_token": value}), encoding="utf-8")
    return path.read_bytes()


def test_configure_token_validates_before_saving(monkeypatch, cfg, capsys):
    secret = "new-private-token"
    prompt = Mock(return_value=f"  {secret}\n")
    monkeypatch.setattr(dida.getpass, "getpass", prompt)

    def validate(method, url, *, headers):
        assert not dida._token_path(cfg).exists()
        assert (method, url) == ("GET", dida.API + "/project")
        assert headers == {"Authorization": f"Bearer {secret}"}
        return [{"id": "one", "name": "Inbox"}]

    request = Mock(side_effect=validate)
    monkeypatch.setattr(dida, "_request", request)

    dida.configure_token(cfg)

    assert dida._load_token(cfg) == secret
    assert json.loads(dida._token_path(cfg).read_text(encoding="utf-8")) == {
        "access_token": secret,
    }
    assert len(list(cfg.state_dir.iterdir())) == 1
    prompt.assert_called_once()
    request.assert_called_once()
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err


@pytest.mark.parametrize("value", [
    "new-private-token", "  new-private-token\n", '"new-private-token"',
    "'new-private-token'", "\ufeff\u200b new-private-token \u2060\u200d",
    "Bearer new-private-token", "bearer new-private-token",
    "Authorization: Bearer new-private-token",
    '"Authorization: Bearer new-private-token"',
    "authorization: bearer 'new-private-token'",
    '\ufeff "\u200bnew-private-token\u200b" \ufeff',
])
def test_configure_token_value_normalizes_paste(monkeypatch, cfg, value, capsys):
    request = Mock(return_value=[])
    monkeypatch.setattr(dida, "_request", request)

    dida.configure_token_value(cfg, value)

    assert dida._load_token(cfg) == "new-private-token"
    request.assert_called_once_with("GET", dida.API + "/project", headers={
        "Authorization": "Bearer new-private-token",
    })
    captured = capsys.readouterr()
    assert "new-private-token" not in captured.out + captured.err


@pytest.mark.parametrize(("value", "reason", "guidance"), [
    ("", "输入为空", "重新粘贴"),
    ("\ufeff\u200b  ", "输入为空", "重新粘贴"),
    ('""', "输入为空", "重新粘贴"),
    ("Bearer ", "输入为空", "重新粘贴"),
    ("Authorization: Bearer ", "输入为空", "重新粘贴"),
    ("\x16", "Ctrl+V", "Shift+Insert"),
    ("private\x16token", "Ctrl+V", "右键粘贴"),
    ("private token", "内部空格或多行", "单行"),
    ("Bearer private\ntoken", "内部空格或多行", "单行"),
    ("Bearer \nprivate-token", "内部空格或多行", "单行"),
    ("private\ttoken", "内部空格或多行", "单行"),
    ("令牌-private-token", "非 ASCII", "英文输入法"),
    ("private\u200btoken", "非 ASCII", "重新复制"),
    ("private\x00token", "控制字符", "右键粘贴"),
    ('"private-token', "引号不匹配", "只复制"),
    ("Authorization: private-token", "Bearer 前缀", "只复制"),
])
def test_configure_token_value_explains_bad_paste_without_leaking(
    monkeypatch, cfg, value, reason, guidance, capsys,
):
    old = seed_token(cfg)
    request = Mock()
    monkeypatch.setattr(dida, "_request", request)

    with pytest.raises(dida.DidaError, match="格式无效") as error:
        dida.configure_token_value(cfg, value)

    assert reason in str(error.value)
    assert guidance in str(error.value)
    assert "private" not in str(error.value)
    request.assert_not_called()
    assert dida._token_path(cfg).read_bytes() == old
    captured = capsys.readouterr()
    assert not captured.out + captured.err


def test_configure_token_delegates_text_unchanged(monkeypatch, cfg):
    value = '\ufeff "private-token" '
    monkeypatch.setattr(dida.getpass, "getpass", Mock(return_value=value))
    configure = Mock()
    monkeypatch.setattr(dida, "configure_token_value", configure)

    dida.configure_token(cfg)

    configure.assert_called_once_with(cfg, value)


@pytest.mark.parametrize("response", [{"error": "private-response"}, None, [None], [{"id": "x"}]])
def test_invalid_validation_response_preserves_old_token(monkeypatch, cfg, response, capsys):
    old = seed_token(cfg)
    secret = "new-private-token"
    monkeypatch.setattr(dida.getpass, "getpass", Mock(return_value=secret))
    monkeypatch.setattr(dida, "_request", Mock(return_value=response))

    with pytest.raises(dida.DidaError) as error:
        dida.configure_token(cfg)

    assert dida._token_path(cfg).read_bytes() == old
    captured = capsys.readouterr()
    assert secret not in str(error.value) + captured.out + captured.err
    assert "private-response" not in str(error.value)


@pytest.mark.parametrize("value", ["", "   ", "bad token", "bad\ntoken", "bad\x00token", "令牌"])
def test_invalid_input_is_rejected_without_network_or_overwrite(monkeypatch, cfg, value):
    old = seed_token(cfg)
    monkeypatch.setattr(dida.getpass, "getpass", Mock(return_value=value))
    request = Mock()
    monkeypatch.setattr(dida, "_request", request)

    with pytest.raises(dida.DidaError, match="格式无效"):
        dida.configure_token(cfg)

    request.assert_not_called()
    assert dida._token_path(cfg).read_bytes() == old


@pytest.mark.parametrize("cancel", [EOFError, KeyboardInterrupt])
def test_cancel_preserves_old_token(monkeypatch, cfg, cancel):
    old = seed_token(cfg)
    monkeypatch.setattr(dida.getpass, "getpass", Mock(side_effect=cancel))
    request = Mock()
    monkeypatch.setattr(dida, "_request", request)

    with pytest.raises(dida.DidaError, match="已取消"):
        dida.configure_token(cfg)

    request.assert_not_called()
    assert dida._token_path(cfg).read_bytes() == old


@pytest.mark.parametrize("status", [401, 403, 500])
def test_http_error_preserves_token_and_hides_response(monkeypatch, cfg, status, capsys):
    old = seed_token(cfg)
    secret = "new-private-token"
    monkeypatch.setattr(dida.getpass, "getpass", Mock(return_value=secret))
    response = io.BytesIO(f"private-server-body {secret}".encode())
    failure = urllib.error.HTTPError(dida.API + "/project", status, secret, {}, response)
    monkeypatch.setattr(dida.urllib.request, "urlopen", Mock(side_effect=failure))

    with pytest.raises(dida.DidaError, match=f"HTTP {status}") as error:
        dida.configure_token(cfg)

    assert response.closed
    assert dida._token_path(cfg).read_bytes() == old
    captured = capsys.readouterr()
    assert secret not in str(error.value) + captured.out + captured.err
    assert "private-server-body" not in str(error.value)


@pytest.mark.parametrize("failure", [TimeoutError("private-token"), OSError("private-token")])
def test_network_error_preserves_token(monkeypatch, cfg, failure, capsys):
    old = seed_token(cfg)
    monkeypatch.setattr(dida.getpass, "getpass", Mock(return_value="private-token"))
    monkeypatch.setattr(dida.urllib.request, "urlopen", Mock(side_effect=failure))

    with pytest.raises(dida.DidaError) as error:
        dida.configure_token(cfg)

    assert dida._token_path(cfg).read_bytes() == old
    captured = capsys.readouterr()
    assert "private-token" not in str(error.value) + captured.out + captured.err


def test_load_missing_token_has_configuration_guidance(cfg):
    with pytest.raises(dida.NotConfigured, match="dida token"):
        dida._load_token(cfg)


@pytest.mark.parametrize("content", [b"{broken-private-token", b"\xff", b"[]", b"null", b'{}', b'{"access_token": 123}'])
def test_load_corrupt_token_is_safe(cfg, content):
    cfg.state_dir.mkdir(parents=True)
    dida._token_path(cfg).write_bytes(content)

    with pytest.raises(dida.DidaError) as error:
        dida._load_token(cfg)

    assert "private-token" not in str(error.value)
    assert "dida token" in str(error.value)


def test_load_unreadable_token_is_safe(monkeypatch, cfg):
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=PermissionError("private-token")))

    with pytest.raises(dida.DidaError, match="无法读取") as error:
        dida._load_token(cfg)

    assert "private-token" not in str(error.value)


def test_save_failure_preserves_existing_token_and_removes_temp(monkeypatch, cfg, capsys):
    old = seed_token(cfg)
    secret = "new-private-token"
    monkeypatch.setattr(dida.getpass, "getpass", Mock(return_value=secret))
    monkeypatch.setattr(dida, "_request", Mock(return_value=[]))
    monkeypatch.setattr(Path, "replace", Mock(side_effect=PermissionError(secret)))

    with pytest.raises(dida.DidaError, match="无法保存") as error:
        dida.configure_token(cfg)

    assert dida._token_path(cfg).read_bytes() == old
    assert list(cfg.state_dir.iterdir()) == [dida._token_path(cfg)]
    captured = capsys.readouterr()
    assert secret not in str(error.value) + captured.out + captured.err


def test_save_failure_with_unusable_state_directory(tmp_path):
    state = tmp_path / "state"
    state.write_text("existing-file", encoding="utf-8")
    cfg = Config(state_dir=state)

    with pytest.raises(dida.DidaError, match="无法保存"):
        dida._save_token(cfg, {"access_token": "private-token"})

    assert state.read_text(encoding="utf-8") == "existing-file"
