"""滴答清单 (Dida365) Open API: read upcoming tasks for the digest, add tasks on request.

Quadrants are not an API field. The app's matrix view derives them from rules,
by default from priority, which is the mapping used here (see Config.dida_quadrants).
"""
from __future__ import annotations

import base64
import getpass
import ipaddress
import json
import secrets
import socket
import tempfile
import time as clock
import urllib.error
import urllib.parse
import urllib.request
import warnings
import webbrowser
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer as HTTPServer
from pathlib import Path

from .config import Config

AUTHORIZE_URL = "https://dida365.com/oauth/authorize"
TOKEN_URL = "https://dida365.com/oauth/token"
API = "https://api.dida365.com/open/v1"
SCOPE = "tasks:read tasks:write"
QUADRANT_NAMES = {1: "重要且紧急", 2: "重要不紧急", 3: "不重要但紧急", 4: "不重要不紧急"}


class DidaError(RuntimeError):
    pass


class NotConfigured(DidaError):
    pass


class Unauthorized(DidaError):
    pass


class NoUsableResponse(DidaError):
    """The request may have reached the server, but its answer did not arrive intact."""


@dataclass
class DueTask:
    title: str
    project: str
    due: date
    quadrant: int
    all_day: bool
    due_time: str = ""


def _token_path(cfg: Config):
    return cfg.state_dir / "dida_token.json"


def _load_token(cfg: Config) -> str:
    path = _token_path(cfg)
    try:
        token = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise NotConfigured("no Dida365 token; run dida token or dida auth") from exc
    except (OSError, ValueError) as exc:
        raise DidaError("无法读取滴答令牌，请重新运行 dida token 或 dida auth") from exc
    return _access_token(token)


def _access_token(token: dict) -> str:
    value = token.get("access_token") if isinstance(token, dict) else None
    if not isinstance(value, str) or not value or not value.isascii() or not value.isprintable() or " " in value:
        raise DidaError("滴答令牌格式无效，请重新运行 dida token 或 dida auth")
    return value


def _save_token(cfg: Config, token: dict) -> None:
    _access_token(token)
    try:
        cfg.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(dir=cfg.state_dir, delete=False, mode="w", encoding="utf-8") as f:
                tmp = Path(f.name)
                json.dump(token, f)
            tmp.replace(_token_path(cfg))
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
    except OSError as exc:
        raise DidaError("无法保存滴答令牌，请检查 state 目录权限") from exc


def configure_token(cfg: Config) -> None:
    print("在 https://dida365.com/webapp/ 点击头像 → 设置 → 账号 → API Token。")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            value = getpass.getpass("粘贴个人 API Token（输入隐藏）：")
    except getpass.GetPassWarning as exc:
        raise DidaError("无法隐藏输入，请在本机终端中运行") from exc
    except (EOFError, KeyboardInterrupt) as exc:
        raise DidaError("已取消，未保存令牌") from exc
    configure_token_value(cfg, value)


def configure_token_value(cfg: Config, value: str) -> None:
    """Normalize pasted token text, validate it remotely, and save on success."""
    if not isinstance(value, str):
        raise DidaError("滴答令牌格式无效：需要文本，请重新复制 API Token")
    if "\x16" in value:
        raise DidaError("滴答令牌格式无效：检测到 Ctrl+V 控制符，请使用右键粘贴或 Shift+Insert")

    def trim_boundary(text: str) -> str:
        previous = None
        while text != previous:
            previous = text
            text = text.strip().strip("\ufeff\u200b\u200c\u200d\u2060")
        return text

    def unwrap(text: str) -> str:
        text = trim_boundary(text)
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
            text = trim_boundary(text[1:-1])
        return text

    value = unwrap(value)
    if "\n" in value or "\r" in value:
        raise DidaError("滴答令牌格式无效：包含内部空格或多行，请只复制完整的单行 API Token")
    if value.lower().startswith("authorization:"):
        value = trim_boundary(value[len("authorization:"):])
        if value.lower() != "bearer" and not value.lower().startswith("bearer "):
            raise DidaError("滴答令牌格式无效：Authorization 需要 Bearer 前缀，请只复制 API Token")
    if value.lower() == "bearer" or value.lower().startswith("bearer "):
        value = unwrap(value[len("bearer"):])
    if not value:
        raise DidaError("滴答令牌格式无效：输入为空，请复制 API Token 后重新粘贴")
    if any(char.isspace() for char in value):
        raise DidaError("滴答令牌格式无效：包含内部空格或多行，请只复制完整的单行 API Token")
    if not value.isascii():
        raise DidaError("滴答令牌格式无效：包含非 ASCII 字符，请切换英文输入法并重新复制 API Token")
    if not value.isprintable():
        raise DidaError("滴答令牌格式无效：包含控制字符，请重新复制 API Token 并使用右键粘贴")
    if value[0] in "\"'" or value[-1] in "\"'":
        raise DidaError("滴答令牌格式无效：外层引号不匹配，请只复制 API Token")
    token = {"access_token": value}
    headers = {"Authorization": f"Bearer {_access_token(token)}"}
    _project_list(_request("GET", API + "/project", headers=headers))
    _save_token(cfg, token)


def _request(method: str, url: str, *, headers: dict, data: bytes | None = None):
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8")
        return json.loads(body) if body.strip() else None
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 401:
            raise Unauthorized("HTTP 401，授权被拒绝，请重新运行 dida token 或 dida auth") from exc
        error = NoUsableResponse if exc.code >= 500 else DidaError
        raise error(f"滴答接口返回 HTTP {exc.code}") from exc
    except TimeoutError as exc:
        raise NoUsableResponse("Dida365 read timed out") from exc
    except (OSError, HTTPException) as exc:
        raise NoUsableResponse("滴答网络连接失败或响应不完整") from exc
    except ValueError as exc:
        raise NoUsableResponse("滴答接口未返回有效 JSON") from exc


def _api(cfg: Config, method: str, path: str, payload: dict | None = None):
    headers = {"Authorization": f"Bearer {_load_token(cfg)}"}
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return _request(method, API + path, headers=headers, data=data)


def authorize(cfg: Config) -> None:
    """One-off browser login; stores the access token under state/."""
    if not cfg.dida_client_id or not cfg.dida_client_secret:
        raise NotConfigured("set dida_client_id and dida_client_secret in config.toml first")
    redirect = urllib.parse.urlparse(cfg.dida_redirect_uri)
    if redirect.scheme != "http" or not redirect.hostname or not redirect.path:
        raise NotConfigured("dida_redirect_uri must be a complete local http callback URL")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(redirect.hostname, None)}
    except socket.gaierror as exc:
        raise NotConfigured("dida_redirect_uri host cannot be resolved") from exc
    if not addresses or not all(ipaddress.ip_address(address).is_loopback for address in addresses):
        raise NotConfigured("dida_redirect_uri must use a loopback host")
    state = secrets.token_urlsafe(16)
    received: dict[str, str] = {}
    callback_path = redirect.path

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server API
            if urllib.parse.urlparse(self.path).path != callback_path:
                self.send_error(404)
                return
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if query.get("error"):
                received["error"] = query["error"][0]
                self.send_error(400, "Authorization was not completed")
                return
            if not query.get("code") or not query.get("state"):
                self.send_error(400, "Authorization callback is incomplete")
                return
            if query["state"][0] != state:
                received["state_mismatch"] = "1"
                self.send_error(400, "Authorization response did not match this request")
                return
            received.clear()
            received.update({"code": query["code"][0], "state": query["state"][0]})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("已收到授权码，请返回命令行查看验证结果。".encode("utf-8"))

        def log_message(self, *args):
            pass

    try:
        server = HTTPServer((redirect.hostname, redirect.port or 80), Handler)
    except OSError as exc:
        raise DidaError(f"could not listen on Dida365 callback address {cfg.dida_redirect_uri}") from exc
    query = urllib.parse.urlencode({
        "client_id": cfg.dida_client_id, "scope": SCOPE, "state": state,
        "redirect_uri": cfg.dida_redirect_uri, "response_type": "code",
    })
    url = f"{AUTHORIZE_URL}?{query}"
    print("在浏览器里登录并授权；没有自动打开的话，手动访问：\n" + url)
    server.timeout = 1
    deadline = clock.monotonic() + 300
    try:
        webbrowser.open(url)
        while "code" not in received and "error" not in received and "state_mismatch" not in received:
            if clock.monotonic() >= deadline:
                raise DidaError("no authorization response within 5 minutes")
            server.handle_request()
    finally:
        server.server_close()
    if received.get("error"):
        raise DidaError("Dida365 authorization was declined or failed")
    if received.get("state_mismatch") or received.get("state") != state:
        raise DidaError("Dida365 authorization response did not match this request")
    if "code" not in received:
        raise DidaError("Dida365 authorization returned no code")

    basic = base64.b64encode(f"{cfg.dida_client_id}:{cfg.dida_client_secret}".encode()).decode()
    form = urllib.parse.urlencode({
        "code": received["code"], "grant_type": "authorization_code",
        "scope": SCOPE, "redirect_uri": cfg.dida_redirect_uri,
    }).encode()
    try:
        token = _request("POST", TOKEN_URL, data=form, headers={
            "Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded",
        })
    except DidaError as exc:
        raise DidaError("Dida365 token exchange failed") from exc
    if not isinstance(token, dict) or "access_token" not in token:
        raise DidaError("Dida365 token exchange returned no usable access token")
    token["obtained_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _save_token(cfg, token)


def parse_due(value: str) -> datetime | None:
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt)
        except (TypeError, ValueError):
            continue
    return None


def all_day_date(due: datetime) -> date:
    """Calendar date of an all-day task, whatever zone this PC is in.

    The API stamps such a task at midnight in the task's own zone. Adding 14 hours to
    the UTC time lands on the intended date for every zone from UTC-9:45 to UTC+14.
    """
    return (due.astimezone(timezone.utc) + timedelta(hours=14)).date()


def quadrant_of(cfg: Config, priority) -> int:
    return cfg.dida_quadrants.get(str(priority or 0), 4)


def priority_of(cfg: Config, quadrant: int) -> int:
    for priority, q in cfg.dida_quadrants.items():
        if q == quadrant:
            return int(priority)
    raise DidaError(f"no priority maps to quadrant {quadrant}")


def _project_list(data) -> list[dict]:
    if not isinstance(data, list) or any(
        not isinstance(p, dict) or not p.get("id") or not isinstance(p.get("name"), str)
        for p in data
    ):
        raise DidaError("滴答清单列表格式异常")
    return data


def projects(cfg: Config) -> list[dict]:
    data = _project_list(_api(cfg, "GET", "/project"))
    listed = [p for p in data if not p.get("closed") and p.get("kind", "TASK") == "TASK"]
    # The inbox is a project of its own that the listing leaves out.
    return [{"id": "inbox", "name": "收集箱"}] + listed


def _project_due(cfg: Config, project: dict, horizon: date) -> list[DueTask]:
    data = _api(cfg, "GET", f"/project/{project['id']}/data")
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        raise DidaError("滴答任务列表格式异常")
    found = []
    for task in data["tasks"]:
        if not isinstance(task, dict) or not isinstance(task.get("title", ""), str):
            raise DidaError("滴答任务格式异常")
        if task.get("status", 0) != 0 or task.get("kind") == "NOTE":
            continue
        due = parse_due(task.get("dueDate") or "")
        if due is None:
            continue
        all_day = bool(task.get("isAllDay"))
        local = due.astimezone()
        day = all_day_date(due) if all_day else local.date()
        if day > horizon:
            continue
        found.append(DueTask(
            title=task.get("title", ""), project=project["name"], due=day,
            quadrant=quadrant_of(cfg, task.get("priority")), all_day=all_day,
            due_time="" if all_day else local.strftime("%H:%M"),
        ))
    return found


def due_tasks(
    cfg: Config, today: date, days: int | None = None, skipped: list[str] | None = None,
) -> list[DueTask]:
    """Open tasks that are overdue or due within `days` of today.

    Names of unreadable lists are appended to `skipped`; without it, or when no
    list is readable, the failure is raised.
    """
    horizon = today + timedelta(days=cfg.dida_due_days if days is None else days)
    found, failed = [], []
    listed = projects(cfg)
    for project in listed:
        try:
            found += _project_due(cfg, project, horizon)
        except Unauthorized:
            raise
        except DidaError:
            failed.append(project["name"])
            if skipped is None or len(failed) == len(listed):
                raise
    if skipped is not None:
        skipped += failed
    return sorted(found, key=lambda t: (t.quadrant, t.due, t.due_time, t.title))


def add_task(
    cfg: Config, title: str, *, quadrant: int, due: date | None = None,
    due_time: time | None = None, project: str | None = None, note: str = "",
) -> dict | None:
    """Create one task; None when the server accepted it without returning the task."""
    if due_time is not None and due is None:
        raise DidaError("设置时刻需要同时提供日期（--due），未创建任务")
    payload: dict = {"title": title, "priority": priority_of(cfg, quadrant)}
    if project:
        match = [p for p in projects(cfg) if p["name"] == project]
        if not match:
            raise DidaError(f"no open list named {project!r}")
        if match[0]["id"] != "inbox":
            payload["projectId"] = match[0]["id"]
    if note:
        payload["content"] = note
    if due:
        if due_time is None:
            start = datetime.combine(due, time(), timezone(timedelta(hours=cfg.dida_utc_offset)))
            payload["timeZone"] = cfg.dida_timezone
        else:
            start = datetime.combine(due, due_time).astimezone()
        stamp = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")
        payload.update(dueDate=stamp, startDate=stamp, isAllDay=due_time is None)
    try:
        return _api(cfg, "POST", "/task", payload)
    except NoUsableResponse as exc:
        raise DidaError(f"{exc}。结果不明，任务可能已创建，请先在滴答清单中查找，确认没有再重试") from exc


def render_section(tasks: list[DueTask], today: date, days: int, skipped: list[str] | None = None) -> list[str]:
    lines = [f"## 滴答清单：{days} 天内到期", ""]
    if skipped:
        lines += [f"> 以下清单读取失败，未列入：{'、'.join(skipped)}", ""]
    if not tasks:
        return lines + ["无", ""]
    for quadrant in sorted({t.quadrant for t in tasks}):
        lines += [f"### {QUADRANT_NAMES[quadrant]}", ""]
        for t in (t for t in tasks if t.quadrant == quadrant):
            delta = (t.due - today).days
            when = "今天" if delta == 0 else "明天" if delta == 1 else f"逾期 {-delta} 天" if delta < 0 else f"{delta} 天后"
            stamp = f"{t.due:%m-%d}" + (f" {t.due_time}" if t.due_time else "")
            lines.append(f"- {stamp}（{when}）{t.title} · {t.project}")
        lines.append("")
    return lines
