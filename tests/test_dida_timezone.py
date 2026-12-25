from datetime import date, datetime, time, timedelta, timezone

import pytest

from ai_daily_digest import dida
from ai_daily_digest.config import Config

ZONES = {"China": 8, "Brisbane": 10, "UTC": 0, "New York": -5}


@pytest.fixture
def set_pc_zone(monkeypatch):
    """Make conversions to local time inside dida.py use the given UTC offset."""
    def use(hours):
        zone = timezone(timedelta(hours=hours))

        class PcDatetime(datetime):
            def astimezone(self, tz=None):
                aware = self if self.tzinfo else self.replace(tzinfo=zone)
                return datetime.astimezone(aware, tz or zone)

        monkeypatch.setattr(dida, "datetime", PcDatetime)
    return use


def read(monkeypatch, stamp, all_day, today):
    task = {"title": "甲", "dueDate": stamp, "startDate": stamp, "isAllDay": all_day}
    replies = {"/project": [], "/project/inbox/data": {"tasks": [task]}}
    monkeypatch.setattr(dida, "_api", lambda cfg, method, path, payload=None: replies[path])
    return dida.due_tasks(Config(), today)


def created(monkeypatch, *args, **kwargs):
    sent = {}
    monkeypatch.setattr(dida, "_api", lambda cfg, method, path, payload=None: sent.update(payload) or payload)
    dida.add_task(*args, **kwargs)
    return sent


@pytest.mark.parametrize("pc", ZONES.values(), ids=ZONES)
@pytest.mark.parametrize("stamp,expected", [
    ("2027-04-12T16:00:00.000+0000", date(2027, 4, 13)),
    ("2027-05-25T16:00:00.000+0000", date(2027, 5, 26)),
    ("2027-04-12T14:00:00.000+0000", date(2027, 4, 13)),
], ids=["shanghai-april", "shanghai-may", "brisbane-april"])
def test_all_day_date_is_the_same_from_any_pc_zone(monkeypatch, set_pc_zone, pc, stamp, expected):
    set_pc_zone(pc)
    [task] = read(monkeypatch, stamp, True, expected)
    assert (task.due, task.due_time) == (expected, "")


@pytest.mark.parametrize("pc", ZONES.values(), ids=ZONES)
def test_all_day_horizon_uses_the_task_date(monkeypatch, set_pc_zone, pc):
    set_pc_zone(pc)
    stamp = "2027-04-12T16:00:00.000+0000"
    assert read(monkeypatch, stamp, True, date(2027, 4, 6))
    assert not read(monkeypatch, stamp, True, date(2027, 4, 5))


@pytest.mark.parametrize("hours", [-9.75, -8, 0, 5.5, 8, 11, 13, 14])
def test_all_day_date_covers_task_zones(hours):
    midnight = datetime(2027, 4, 13, tzinfo=timezone(timedelta(hours=hours)))
    assert dida.all_day_date(midnight) == date(2027, 4, 13)


@pytest.mark.parametrize("pc", ZONES.values(), ids=ZONES)
def test_all_day_add_is_midnight_in_the_account_zone(monkeypatch, set_pc_zone, pc):
    set_pc_zone(pc)
    sent = created(monkeypatch, Config(), "甲", quadrant=1, due=date(2027, 4, 13))
    assert sent["dueDate"] == sent["startDate"] == "2027-04-12T16:00:00+0000"
    assert sent["timeZone"] == "Asia/Shanghai" and sent["isAllDay"] is True


def test_account_zone_is_configurable(monkeypatch):
    cfg = Config(dida_timezone="Asia/Kolkata", dida_utc_offset=5.5)
    sent = created(monkeypatch, cfg, "甲", quadrant=1, due=date(2027, 4, 13))
    assert (sent["dueDate"], sent["timeZone"]) == ("2027-04-12T18:30:00+0000", "Asia/Kolkata")


def test_timed_tasks_use_the_pc_zone(monkeypatch, set_pc_zone):
    set_pc_zone(ZONES["Brisbane"])
    sent = created(monkeypatch, Config(), "甲", quadrant=1, due=date(2027, 4, 13), due_time=time(15))
    assert sent["dueDate"] == "2027-04-13T05:00:00+0000"
    assert "timeZone" not in sent and sent["isAllDay"] is False
    [task] = read(monkeypatch, sent["dueDate"], False, date(2027, 4, 13))
    assert (task.due, task.due_time) == (date(2027, 4, 13), "15:00")
