import json
import time
from datetime import datetime, timezone

import pytest

from fsup.processes import COUNT, Process, Signal, calls, cron_processes, crons, interval, monitor, process_rows, state

NOW = datetime(2026, 12, 26, 20, 26, tzinfo=timezone.utc).timestamp()
SHOP = {"name": "shop", "vercel": "storefront", "monitors": "shop-", "cron": {}}
NEAR, FAR = 31 * 60, 73 * 3600


def iso(ago: float) -> str:
    return datetime.fromtimestamp(NOW - ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def metrics(rows, span=NEAR, granularity=None):
    keys = ("timestamp", "projectName", "requestPath", "httpStatus", COUNT)
    data = [dict(zip(keys, (iso(ago), project, path, status, count))) for ago, project, path, status, count in rows]
    return json.dumps({"query": {"startTime": iso(span), "endTime": iso(0), "granularity": granularity or {"minutes": 1}}, "data": data})


def hours(rows):
    return metrics(rows, FAR, {"hours": 1})


def listing(*entries):
    return json.dumps({"crons": [{"path": path, "schedule": schedule, "host": "shop.example.com"} for path, schedule in entries], "enabled": True})


def shop(*entries, **project):
    return cron_processes([{**SHOP, **project}], {"storefront": crons(listing(*entries))})


def monitors(*entries):
    return json.dumps([{"slug": slug, "status": status, "environments": envs} for slug, status, envs in entries])


def env(status, ago=60.0, name="production"):
    return {"name": name, "status": status, "lastCheckIn": iso(ago), "nextCheckIn": iso(ago - 60)}


@pytest.fixture
def utc(monkeypatch):
    with monkeypatch.context() as m:
        m.setenv("TZ", "UTC")
        time.tzset()
        yield
    time.tzset()


@pytest.mark.parametrize(
    "schedule, seconds",
    [
        ("* * * * *", 60),
        ("*/10 * * * *", 600),
        ("5 * * * *", 3600),
        ("0 7 * * *", 86400),
        ("0 7 * * 1", None),
        ("*/0 * * * *", None),
        ("0 */6 * * *", None),
        ("0,30 * * * *", None),
        ("", None),
    ],
)
def test_interval_reads_four_shapes_and_refuses_the_rest(schedule, seconds):
    assert interval(schedule) == seconds


def test_cron_processes_name_monitor_and_hide():
    specs = {"/api/cron/watch": {"name": "guard", "monitor": "shop-watcher", "switch": ["shop:guards.live"], "every": 300}, "/api/cron/gone": {"name": "gone"}}
    found = shop(
        ("/api/cron/watch", "* * * * *"),
        ("/api/cron/sync", "*/5 * * * *"),
        ("/api/cron/old", "* * * * *"),
        ("/eve/judge/v1/cron/TOKEN_A", "* * * * *"),
        cron=specs,
        hide=["/api/cron/old"],
    )
    assert [p.id for p in found] == ["shop/guard", "shop/sync", "shop/judge"]
    guard, sync, judge = found
    assert guard == Process("shop", "guard", "cron", 300, "storefront", "/api/cron/watch", "shop-watcher", ["shop:guards.live"], "* * * * *")
    assert (sync.every, sync.monitor, sync.switch) == (300, "shop-sync", [])
    assert judge.every == 60
    assert shop(("/api/cron/sync", "* * * * *"), monitors=None)[0].monitor is None
    assert cron_processes([SHOP], {}) == []


def test_two_crons_with_one_last_part_keep_their_own_rows_and_calls():
    found = shop(("/v1/files/clean?deep=1", "*/5 * * * *"), ("/v1/notes/clean", "*/5 * * * *"))
    assert [p.name for p in found] == ["clean", "/v1/notes/clean"]
    got = calls(found, metrics([(120, "storefront", "/v1/notes/clean", "503", 1)]), None)
    assert got["shop/clean"].silent == NEAR and got["shop//v1/notes/clean"].ok is False
    got = calls(found, metrics([(120, "storefront", "/v1/files/clean", "200", 1)]), None)
    assert got["shop/clean"].ok is True and got["shop//v1/notes/clean"].silent == NEAR


def test_a_configured_name_beats_a_last_part():
    found = shop(("/v1/clean", "* * * * *"), ("/v1/tidy", "* * * * *"), cron={"/v1/tidy": {"name": "clean"}})
    assert [p.name for p in found] == ["/v1/clean", "clean"]


def test_calls_match_an_agent_cron_on_the_last_part_in_its_own_project():
    found = shop(("/eve/judge/v1/cron/TOKEN_A", "* * * * *"))
    rows = [
        (120, "storefront", "/eve/v1/cron/TOKEN_A", "200", 1),
        (60, "storefront", "/eve/v1/cron/TOKEN_B", "500", 1),
        (60, "helpers", "/eve/v1/cron/TOKEN_A", "500", 1),
    ]
    assert calls(found, metrics(rows), None) == {"shop/judge": Signal(last=NOW - 120, ok=True, result="200")}


@pytest.mark.parametrize(
    "rows, ok, result, ago",
    [
        ([(180, "200", 1), (120, "401", 1), (60, "200", None), (0, "200", 0)], False, "401", 120),
        ([(180, "503", 1), (120, "200", 1)], True, "200", 120),
        ([(120, "503", 2), (120, "200", 1)], True, "200 503", 120),
        ([(120, "307", 1)], True, "307", 120),
        ([(120, "", 1)], None, "", 120),
    ],
)
def test_the_newest_bucket_with_a_call_decides(rows, ok, result, ago):
    found = shop(("/api/cron/sync", "* * * * *"))
    text = metrics([(at, "storefront", "/api/cron/sync", status, count) for at, status, count in rows])
    assert calls(found, text, None)["shop/sync"] == Signal(last=NOW - ago, ok=ok, result=result)


def test_each_cron_reads_the_window_its_interval_fits():
    path = "/api/cron/sync"
    near, far = metrics([]), hours([(7200, "storefront", path, "503", 1)])
    often, daily, odd = (shop((path, schedule)) for schedule in ("* * * * *", "0 7 * * *", "0 7 * * 1"))
    assert calls(often, near, far)["shop/sync"] == Signal(silent=NEAR)
    assert calls(daily, near, far)["shop/sync"] == Signal(last=NOW - 7200, ok=False, result="503")
    assert calls(odd, near, far)["shop/sync"].result == "503"
    assert calls(odd, near, hours([]))["shop/sync"] == Signal(silent=FAR)
    assert calls(odd, metrics([(60, "storefront", path, "200", 1)]), far)["shop/sync"].result == "200"
    assert calls(often, near, None, grace=NEAR) == {}


def test_a_window_that_failed_is_no_signal_for_the_crons_it_serves():
    path = "/api/cron/sync"
    near, far = metrics([]), hours([(3000, "storefront", path, "200", 5)])
    often, quarter, daily = (shop((path, schedule)) for schedule in ("* * * * *", "*/15 * * * *", "0 7 * * *"))
    assert calls(often, None, far) == {} and calls(quarter, None, far) == {}
    assert calls(daily, None, far)["shop/sync"].ok is True
    assert calls(daily, near, None) == {}
    assert calls(often, None, None) == {}


def test_a_quarter_hourly_cron_is_not_late_by_its_hour_bucket():
    found = shop(("/api/cron/sync", "*/15 * * * *"))
    near = metrics([(660, "storefront", "/api/cron/sync", "200", 1)])
    far = hours([(26 * 60 + 3600, "storefront", "/api/cron/sync", "200", 3)])
    got = calls(found, near, far)
    assert got["shop/sync"].last == NOW - 660
    assert process_rows(found, {"calls": got}, NOW)[0].cells["state"] == "ok"


@pytest.mark.parametrize(
    "envs, ok, result",
    [
        ([env("ok")], True, "ok"),
        ([env("error")], False, "error"),
        ([env("timeout")], False, "timeout"),
        ([env("missed_checkin")], None, "missed"),
        ([env("error", name="preview"), env("ok")], True, "ok"),
        ([env("error", name="preview")], False, "error"),
    ],
)
def test_monitor_reads_the_production_environment(envs, ok, result):
    found = shop(("/api/cron/sync", "* * * * *"))
    assert monitor(found, monitors(("shop-sync", "active", envs))) == {"shop/sync": Signal(last=NOW - 60, ok=ok, result=result, next=NOW)}


def test_a_disabled_or_empty_monitor_changes_nothing():
    found = shop(("/api/cron/sync", "* * * * *"))
    got = calls(found, metrics([(60, "storefront", "/api/cron/sync", "200", 1)]), None)
    alone = process_rows(found, {"calls": got, "monitor": {}}, NOW)
    for entry in (
        ("shop-sync", "disabled", []),
        ("shop-sync", "disabled", [env("error")]),
        ("shop-sync", "active", []),
        ("shop-sync", "active", [env("active")]),
        ("shop-sync", "active", [env("ok", name="a"), env("ok", name="b")]),
        ("shop-other", "active", [env("error")]),
    ):
        said = monitor(found, monitors(entry))
        assert said == {}
        assert process_rows(found, {"calls": got, "monitor": said}, NOW) == alone


@pytest.mark.parametrize("read", [crons, lambda text: calls([], text, None), lambda text: monitor([], text)])
def test_readers_refuse_json_of_another_shape(read):
    with pytest.raises(ValueError):
        read('{"error": {"code": "forbidden"}}')


CALL, SILENT = Signal(last=NOW - 60, ok=True, result="200"), Signal(silent=NEAR)
OFF = Signal(off=True, note="switch shop:guards.live off")


@pytest.mark.parametrize(
    "signals, every, want, waits",
    [
        ({"calls": Signal(last=NOW, ok=False, result="503"), "switch": OFF}, 60, "off", "switch shop:guards.live off"),
        ({"calls": None, "monitor": None}, 60, "unknown", "no signal: calls, monitor"),
        ({}, None, "unknown", "no signal"),
        ({"calls": Signal(last=NOW - 60, ok=False, result="401")}, 60, "failed", "calls 401"),
        ({"calls": CALL, "monitor": Signal(last=NOW - 30, ok=False, result="error")}, 60, "failed", "monitor error"),
        ({"calls": CALL, "monitor": Signal(last=NOW - 90, ok=False, result="error")}, 60, "ok", ""),
        ({"calls": Signal(last=NOW - 60, ok=False, result="503"), "monitor": Signal(last=NOW - 30, ok=True, result="ok")}, 60, "ok", ""),
        ({"calls": CALL, "monitor": Signal(last=NOW - 900, result="missed")}, 60, "late", "monitor missed a check-in"),
        ({"calls": Signal(last=NOW - 241, ok=True, result="200")}, 60, "late", "no run for 4m, every 1m"),
        ({"calls": Signal(last=NOW - 240, ok=True, result="200")}, 60, "ok", ""),
        ({"calls": SILENT}, 60, "late", "no run for 31m, every 1m"),
        ({"calls": SILENT, "monitor": Signal(last=NOW - 60, ok=True, result="ok")}, 60, "ok", ""),
        ({"calls": SILENT}, None, "idle", ""),
        ({"calls": Signal(last=NOW - 90000, ok=True, result="200")}, None, "ok", ""),
        ({"calls": CALL}, 60, "ok", ""),
    ],
)
def test_state_first_match_wins(signals, every, want, waits):
    assert state(signals, every, NOW) == (want, waits)


def test_grace_moves_the_late_line():
    signals = {"calls": Signal(last=NOW - 200, ok=True, result="200")}
    assert state(signals, 60, NOW)[0] == "ok" and state(signals, 60, NOW, grace=30)[0] == "late"


def test_rows_hold_every_cell_and_flag(utc):
    found = shop(
        ("/api/cron/sync", "* * * * *"),
        ("/api/cron/notes", "* * * * *"),
        ("/api/cron/weekly", "0 7 * * 1"),
        monitors=None,
        cron={"/api/cron/sync": {"monitor": "shop-sync"}},
    )
    near = metrics([(60, "storefront", "/api/cron/sync", "200", 1), (120, "storefront", "/api/cron/notes", "500", 1)])
    signals = {"calls": calls(found, near, None), "monitor": monitor(found, monitors(("shop-sync", "active", [env("ok", ago=30)])))}
    sync, notes, weekly = process_rows(found, signals, NOW)
    assert sync.cells == {
        "group": "shop",
        "name": "sync",
        "kind": "cron",
        "state": "ok",
        "last": "30s",
        "result": "ok",
        "every": "1m",
        "next": "20:26:30",
        "cost": None,
        "waits": "",
    }
    assert (sync.key, sync.flag, sync.flag_key) == (("process", "shop/sync"), None, "process:shop/sync")
    assert sync.raw["signals"]["calls"]["result"] == "200" and sync.raw["signals"]["monitor"]["result"] == "ok"
    assert json.loads(json.dumps(sync.raw))["path"] == "/api/cron/sync"
    assert (notes.flag, notes.cells["state"], notes.cells["next"], notes.cells["waits"]) == ("bad", "failed", "20:25:00", "calls 500")
    assert (weekly.flag, weekly.cells["state"], weekly.cells["every"], weekly.cells["next"]) == (None, "unknown", "0 7 * * 1", "")
    assert weekly.cells["waits"] == "no signal: calls"
    late = process_rows(found[:1], {"calls": {"shop/sync": SILENT}}, NOW)[0]
    assert (late.flag, late.cells["last"], late.cells["result"]) == ("warn", "", "")
