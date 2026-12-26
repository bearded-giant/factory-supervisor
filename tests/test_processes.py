import json
import re
import time
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from fsup.processes import (
    COUNT,
    Process,
    Signal,
    calls,
    cron_processes,
    crons,
    health,
    interval,
    item_value,
    monitor,
    next_fire,
    process_rows,
    runs,
    state,
    switch_items,
    switches,
    tick_processes,
    ticks,
    why,
    with_agents,
)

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


def agents(*specs, found=()):
    return with_agents({**SHOP, "host": "https://shop.example.com/", "agent": list(specs)}, list(found))


def trace(*entries, next_page=None):
    keys = ("id", "label", "ago", "cost", "status")
    made = [dict(zip(keys, entry)) for entry in entries]
    listed = [
        {
            "id": r["id"],
            "status": r.get("status", "waiting"),
            "trigger": {"type": "unknown", "label": r["label"]} if r["label"] else None,
            "updatedAt": iso(r["ago"]),
            "usage": None if r["cost"] is None else {"costUsd": r["cost"]},
        }
        for r in made
    ]
    return json.dumps({"runs": listed, "pagination": {"next": next_page}}, indent=1)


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


def at(text: str) -> float:
    return datetime.fromisoformat(f"2026-{text}+00:00").timestamp()


@pytest.mark.parametrize(
    "schedule, now, due",
    [
        ("17 9 * * *", "12-26T09:16:59", "12-26T09:17:00"),
        ("17 9 * * *", "12-26T09:17:00", "12-27T09:17:00"),
        ("17 9 * * *", "12-26T09:17:01", "12-27T09:17:00"),
        ("17 9 * * *", "12-26T00:00:00", "12-26T09:17:00"),
        ("17 9 * * *", "11-30T23:59:59", "12-01T09:17:00"),
        ("0 0 * * *", "12-26T00:00:00", "12-27T00:00:00"),
        ("5 * * * *", "12-26T09:04:59", "12-26T09:05:00"),
        ("5 * * * *", "12-26T23:05:00", "12-27T00:05:00"),
        ("*/25 * * * *", "12-26T09:50:30", "12-26T10:00:00"),
        ("* * * * *", "12-26T23:59:30", "12-27T00:00:00"),
        ("0 7 * * 1", "12-26T09:00:00", None),
        ("", "12-26T09:00:00", None),
    ],
)
def test_the_next_fire_comes_from_the_schedule_in_utc(schedule, now, due):
    assert next_fire(schedule, at(now)) == (at(due) if due else None)


def test_a_daily_cron_seen_only_by_its_hour_bucket_is_due_at_its_minute(utc):
    (found,) = shop(("/api/cron/clean", "17 9 * * *"), monitors=None)
    ran = hours([(NOW - at("12-26T09:00:00"), "storefront", "/api/cron/clean", "200", 1)])
    (row,) = process_rows([found], {"calls": calls([found], None, ran)}, NOW)
    assert (row.raw["signals"]["calls"]["last"], row.cells["next"]) == (at("12-26T09:00:00"), "Dec 27 09:17")
    (row,) = process_rows([found], {"calls": {}}, NOW)
    assert row.cells["next"] == ""
    ruled = replace(found, monitor="shop-clean")
    (row,) = process_rows([ruled], {"calls": {}, "monitor": {ruled.id: Signal(last=NOW - 60, ok=True, result="ok", next=NOW + 30)}}, NOW)
    assert row.cells["next"] == "20:26" and row.raw["signals"]["monitor"]["next"] == NOW + 30


@pytest.mark.parametrize(
    "zone, due, text",
    [
        ("UTC", "12-26T23:59:59", "23:59"),
        ("UTC", "12-27T00:00:00", "Dec 27 00:00"),
        ("UTC", "12-25T23:59:00", "Dec 25 23:59"),
        ("EST5", "12-27T04:17:00", "23:17"),
        ("EST5", "12-27T09:17:00", "Dec 27 04:17"),
        ("JST-9", "12-26T20:30:00", "05:30"),
        ("JST-9", "12-27T15:00:00", "Dec 28 00:00"),
    ],
)
def test_the_next_cell_has_a_date_unless_it_is_today_in_local_time(utc, monkeypatch, zone, due, text):
    signals = {"monitor": {"shop/sync": Signal(last=NOW - 60, ok=True, next=at(due))}}
    with monkeypatch.context() as m:
        m.setenv("TZ", zone)
        time.tzset()
        (row,) = process_rows(shop(("/api/cron/sync", "* * * * *")), signals, NOW)
    assert row.cells["next"] == text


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


def test_an_agent_and_its_cron_are_one_process():
    found = shop(("/api/cron/sync", "* * * * *"), ("/eve/judge/v1/cron/TOKEN_A", "*/5 * * * *"), ("/api/cron/notes", "* * * * *"))
    judge = {"name": "judge", "health": "/eve/judge/v1/health", "runs": "judge", "monitor": "shop-judge-agent", "switch": ["shop:judges.live"]}
    got = agents(judge, {"name": "door", "kind": "app"}, found=found)
    assert [(p.name, p.kind) for p in got] == [("sync", "cron"), ("judge", "agent"), ("notes", "cron"), ("door", "app")]
    path, url = "/eve/judge/v1/cron/TOKEN_A", "https://shop.example.com/eve/judge/v1/health"
    assert got[1] == Process("shop", "judge", "agent", 300, "storefront", path, "shop-judge-agent", ["shop:judges.live"], "*/5 * * * *", url, "judge")
    assert got[3] == Process("shop", "door", "app", vercel="storefront")
    assert agents({"name": "judge", "every": 60}, found=found)[1].every == 60
    assert agents(found=found) == found


@pytest.mark.parametrize(
    "said, ok, result",
    [
        ({"ok": True}, True, "ok"),
        ({"ok": True, "status": "ready"}, True, "ready"),
        ({"ok": True, "status": "starting"}, False, "starting"),
        ({"ok": False, "status": "ready"}, False, "not ok"),
        ({"ok": "yes"}, False, "not ok"),
        ({}, False, "not ok"),
    ],
)
def test_health_is_ok_and_ready_and_never_a_run(said, ok, result):
    assert health(json.dumps(said)) == Signal(ok=ok, result=result)


def test_runs_add_up_by_label_over_every_page():
    found = agents({"name": "judge", "runs": "judge"}, {"name": "helper", "runs": "nightly"}, {"name": "door"})
    first = trace(("a", None, 10, 5.0), ("b", "judge", 600, 0.25), next_page="PAGE_2")
    second = trace(("b", "judge", 900, 0.25), ("c", "judge", 7200, 0.5), ("d", "judge", 9000, None), ("e", "other", 30, 2.0))
    assert runs(found, first + "\n" + second) == {
        "shop/judge": Signal(last=NOW - 600, ok=True, result="3 runs", cost=0.75),
        "shop/helper": Signal(result="0 runs", cost=0),
        "shop/door": Signal(result="0 runs", cost=0),
    }


@pytest.mark.parametrize(
    "newest, older, ok", [("failed", "waiting", False), ("error", "waiting", False), ("waiting", "failed", True), ("running", "error", True)]
)
def test_only_the_newest_run_can_fail_an_agent(newest, older, ok):
    text = trace(("a", "judge", 7200, 0.1, older), ("b", "judge", 60, 0.1, newest))
    assert runs(agents({"name": "judge", "runs": "judge"}), text)["shop/judge"].ok is ok


@pytest.mark.parametrize(
    "read",
    [
        crons,
        lambda text: calls([], text, None),
        lambda text: monitor([], text),
        lambda text: runs([], text),
        lambda _: runs([], ""),
        lambda _: health("[]"),
        lambda text: ticks(NOW, text),
        item_value,
        lambda _: item_value("[]"),
    ],
)
def test_readers_refuse_json_of_another_shape(read):
    with pytest.raises(ValueError):
        read('{"error": {"code": "forbidden"}}')


CALL, SILENT = Signal(last=NOW - 60, ok=True, result="200"), Signal(silent=NEAR)
OFF = Signal(off=True, note="switch shop:guards.live off")
UP, DOWN = Signal(ok=True, result="ready"), Signal(ok=False, result="503")
RAN, NO_RUNS = Signal(last=NOW - 40000, ok=True, result="1 run", cost=0.1), Signal(result="0 runs", cost=0)
MOVES, HELD = Signal(ok=True, result="6 faults"), Signal(last=NOW - 90000, ok=False, result="2 held, 1 stuck")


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
        ({"health": UP}, None, "idle", ""),
        ({"health": UP, "runs": NO_RUNS}, None, "idle", ""),
        ({"health": UP, "runs": RAN}, None, "ok", ""),
        ({"health": DOWN, "runs": RAN}, None, "failed", "health 503"),
        ({"calls": CALL, "monitor": Signal(last=NOW, ok=True, result="ok"), "health": DOWN}, 60, "failed", "health 503"),
        ({"health": UP, "runs": Signal(last=NOW - 60, ok=False, result="1 run")}, None, "failed", "runs 1 run"),
        ({"health": UP, "runs": NO_RUNS}, 60, "idle", ""),
        ({"health": UP, "runs": RAN}, 60, "idle", ""),
        ({"monitor": None, "health": UP, "runs": RAN}, 60, "idle", ""),
        ({"monitor": Signal(last=NOW - 60, ok=True, result="ok"), "health": UP, "runs": RAN}, 60, "ok", ""),
        ({"monitor": Signal(last=NOW - 900, result="missed"), "health": UP, "runs": RAN}, 60, "late", "monitor missed a check-in"),
        ({"calls": SILENT, "health": UP, "runs": Signal(last=NOW - 60, ok=True, result="1 run")}, 60, "late", "no run for 31m, every 1m"),
        ({"health": None, "runs": None}, None, "unknown", "no signal: health, runs"),
        ({"calls": None, "switch": OFF}, 60, "off", "switch shop:guards.live off"),
        ({"calls": None, "monitor": None, "switch": Signal()}, 60, "unknown", "no signal: calls, monitor"),
        ({"calls": None, "switch": None}, 60, "unknown", "no signal: calls, switch"),
        ({"switch": Signal()}, None, "unknown", "no signal"),
        ({"calls": SILENT, "switch": Signal()}, 60, "late", "no run for 31m, every 1m"),
        ({"calls": CALL, "switch": Signal(note="switch shop:gone not found")}, 60, "ok", ""),
        ({"ticks": Signal(last=NOW - 300, ok=True, result="nothing new")}, 900, "ok", ""),
        ({"ticks": Signal(last=NOW - 300, ok=True, result="missed")}, None, "ok", ""),
        ({"ticks": Signal(last=NOW - 300, ok=False, result="no list")}, 900, "failed", "ticks no list"),
        ({"ticks": Signal(last=NOW - 300, ok=False)}, 900, "failed", "ticks"),
        ({"ticks": Signal(last=NOW - 10800, ok=True, result="missed")}, 3600, "late", "no run for 3h 0m, every 1h 0m"),
        ({"ticks": None}, 900, "unknown", "no signal: ticks"),
        ({"calls": CALL, "flow": HELD}, 60, "failed", "2 held, 1 stuck"),
        ({"calls": Signal(last=NOW - 60, ok=False, result="503"), "flow": HELD}, 60, "failed", "2 held, 1 stuck"),
        ({"calls": SILENT, "flow": HELD}, 60, "failed", "2 held, 1 stuck"),
        ({"calls": CALL, "switch": OFF, "flow": HELD}, 60, "off", "switch shop:guards.live off"),
        ({"calls": Signal(last=NOW - 60, ok=False, result="503"), "flow": replace(MOVES, last=NOW - 30)}, 60, "failed", "calls 503"),
        ({"calls": SILENT, "flow": MOVES}, 60, "late", "no run for 31m, every 1m"),
        ({"calls": SILENT, "flow": replace(MOVES, last=NOW - 60)}, 60, "ok", ""),
        ({"calls": None, "health": UP, "flow": replace(MOVES, last=NOW - 900)}, 60, "late", "no run for 15m, every 1m"),
        ({"health": UP, "flow": MOVES}, 60, "idle", ""),
        ({"health": UP, "flow": MOVES}, None, "idle", ""),
        ({"health": UP, "flow": replace(MOVES, last=NOW - 900)}, None, "ok", ""),
        ({"flow": replace(MOVES, last=NOW - 900)}, None, "ok", ""),
        ({"calls": CALL, "flow": None}, 60, "ok", ""),
        ({"calls": None, "flow": None}, 60, "unknown", "no signal: calls, flow"),
    ],
)
def test_state_first_match_wins(signals, every, want, waits):
    assert state(signals, every, NOW) == (want, waits)


SAYS = {
    "off": r"switch \S+ is off$",
    "unknown": r"no signal",
    "failed": r"(health|last (call|check-in|run)) (?!ok|ready|2\d\d)|\d+ .+ in its flow$",
    "late": r"(no (call|check-in|run|mark) for .+|monitor missed a check-in), expected every ",
    "idle": r"no call or check-in to time it by, |no .+, no interval set$",
    "ok": r"(answered|last (check-in|run)) (2\d\d|ok), .+ ago$|last mark .+ ago$|.+, in time for every ",
}


@pytest.mark.parametrize("signals, every, want, waits", test_state_first_match_wins.pytestmark[0].args[1])
def test_why_says_the_state_and_no_other(signals, every, want, waits):
    said = why(signals, every, NOW)
    assert [name for name, pattern in SAYS.items() if re.match(pattern, said)] == [want], said


@pytest.mark.parametrize(
    "signals, every, said",
    [
        ({"calls": Signal(last=NOW - 42840, ok=False, result="503")}, 86400, "last call 503, 11h 54m ago"),
        ({"calls": Signal(last=NOW - 840, ok=True, result="200")}, 300, "no call for 14m, expected every 5m"),
        ({"calls": CALL}, 60, "answered 200, 1m ago"),
        ({"calls": Signal(last=NOW - 60)}, 60, "answered with no status, 1m ago"),
        ({"calls": SILENT}, None, "no call for 31m, no interval set"),
        ({"calls": Signal(silent=FAR)}, 172800, "no call for 73h 0m, in time for every 48h 0m"),
        ({"calls": CALL, "monitor": Signal(last=NOW - 30, ok=False, result="error")}, 60, "last check-in error, 30s ago"),
        ({"calls": None, "monitor": Signal(last=NOW - 900, ok=True, result="ok")}, 60, "no check-in for 15m, expected every 1m"),
        ({"monitor": Signal(last=NOW - 900, result="missed")}, None, "monitor missed a check-in"),
        ({"health": UP, "runs": Signal(last=NOW - 60, ok=False, result="3 runs")}, None, "last run failed, 1m ago"),
        ({"health": UP, "runs": RAN}, None, "last run ok, 11h 6m ago"),
        ({"health": UP, "runs": RAN}, 60, "no call or check-in to time it by, expected every 1m"),
        ({"calls": CALL, "switch": OFF}, 60, "switch shop:guards.live is off"),
        ({"calls": CALL, "switch": Signal(note="switch shop:gone not found")}, 60, "answered 200, 1m ago"),
        ({"ticks": Signal(last=NOW - 300, ok=False, result="no list")}, 900, "last run failed, 5m ago"),
        ({"ticks": Signal(last=NOW - 300, ok=True, result="nothing new")}, None, "last run ok, 5m ago"),
        ({"ticks": Signal(last=NOW - 300, result="nothing new")}, 900, "last run with no status, 5m ago"),
        ({"ticks": Signal(last=NOW - 10800, ok=True)}, 3600, "no run for 3h 0m, expected every 1h 0m"),
        ({"ticks": Signal(last=NOW - 10800, result="missed")}, 3600, "no run for 3h 0m, expected every 1h 0m"),
        ({"calls": CALL, "flow": HELD}, 60, "2 held, 1 stuck in its flow"),
        ({"calls": CALL, "flow": replace(MOVES, last=NOW - 900)}, 60, "answered 200, 1m ago"),
        ({"calls": replace(CALL, last=NOW - 7200), "flow": replace(MOVES, last=NOW - 60)}, 60, "last mark 1m ago"),
        ({"calls": replace(CALL, last=NOW - 7200), "flow": replace(MOVES, last=NOW - 900)}, 60, "no mark for 15m, expected every 1m"),
        ({"calls": replace(CALL, last=NOW - 900), "flow": replace(MOVES, last=NOW - 7200)}, 60, "no call for 15m, expected every 1m"),
    ],
)
def test_why_holds_the_numbers_of_the_rule(signals, every, said):
    assert why(signals, every, NOW) == said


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
        "next": "20:26",
        "cost": None,
        "waits": "",
    }
    assert (sync.key, sync.flag, sync.flag_key) == (("process", "shop/sync"), None, "process:shop/sync")
    assert sync.raw["signals"]["calls"]["result"] == "200" and sync.raw["signals"]["monitor"]["result"] == "ok"
    assert json.loads(json.dumps(sync.raw))["path"] == "/api/cron/sync"
    assert (notes.flag, notes.cells["state"], notes.cells["next"], notes.cells["waits"]) == ("bad", "failed", "20:27", "calls 500")
    assert (weekly.flag, weekly.cells["state"], weekly.cells["every"], weekly.cells["next"]) == (None, "unknown", "0 7 * * 1", "")
    assert weekly.cells["waits"] == "no signal: calls"
    late = process_rows(found[:1], {"calls": {"shop/sync": SILENT}}, NOW)[0]
    assert (late.flag, late.cells["last"], late.cells["result"]) == ("warn", "", "")


def test_an_agent_row_holds_its_run_its_cost_and_its_bad_health(utc):
    found = agents({"name": "judge", "runs": "judge", "health": "/health", "every": 60, "monitor": "shop-judge"}, {"name": "helper", "health": "/health"})
    ran = runs(found, trace(("a", "judge", 7200, 0.25), ("b", "judge", 9000, 0.5)))
    judge, helper = process_rows(found, {"calls": {}, "monitor": {}, "health": {"shop/judge": UP, "shop/helper": UP}, "runs": ran}, NOW)
    want = {"kind": "agent", "state": "idle", "last": "2h 0m", "result": "2 runs", "every": "1m", "next": "", "cost": 0.75, "waits": ""}
    assert {k: judge.cells[k] for k in want} == want and set(judge.raw["signals"]) == {"monitor", "health", "runs"}
    want = {"state": "idle", "last": "", "result": "ready", "every": "on request", "next": "", "cost": None, "waits": ""}
    assert {k: helper.cells[k] for k in want} == want and set(helper.raw["signals"]) == {"health"}
    down = process_rows(found, {"health": {"shop/judge": DOWN}, "runs": ran}, NOW)[0]
    assert (down.flag, down.cells["state"], down.cells["last"], down.cells["result"]) == ("bad", "failed", "2h 0m", "503")


def jsonl(*rows):
    return "".join(json.dumps({"start": NOW - ago, **rest}, ensure_ascii=False) + "\n" for ago, rest in rows)


def test_a_tick_reads_its_newest_row_and_a_day_of_cost():
    long = {"ok": True, "cost": 1.0, "result": "\ntwo notes read and one of them filed\nprivate"}
    text = jsonl((90000, {"ok": True, "cost": 8.0}), (86400, {"cost": 0.5}), (300, long), (600, {"ok": False, "cost": 0.25, "result": "older"}))
    assert ticks(NOW, text) == Signal(last=NOW - 300, ok=True, result="two notes read and one o", cost=1.75)


def test_a_tick_row_needs_only_its_start():
    assert ticks(NOW, jsonl((300, {}))) == ticks(NOW, jsonl((300, {"ok": ["yes"]}))) == Signal(last=NOW - 300)
    text = "half a row}\n[1]\n" + '{"ok": true}\n{"start": null}\n\n' + jsonl((300, {"ok": True, "result": "a\u2028b"}))
    assert ticks(NOW, text) == Signal(last=NOW - 300, ok=True, result="a")
    for nothing in ("", "half a row}\n"):
        with pytest.raises(ValueError):
            ticks(NOW, nothing)


@pytest.mark.parametrize(
    "ago, row, every, want, waits",
    [
        (300, {"ok": True, "result": "nothing new"}, 900, "ok", ""),
        (300, {"ok": False, "result": "no list"}, 900, "failed", "ticks no list"),
        (300, {"ok": False}, 900, "failed", "ticks"),
        (1921, {"ok": True}, 900, "late", "no run for 32m, every 15m"),
        (1920, {"ok": True}, 900, "ok", ""),
        (900000, {"ok": True}, None, "ok", ""),
        (300, {"ok": True, "result": "missed"}, 900, "ok", ""),
    ],
)
def test_a_tick_is_judged_by_its_rows(ago, row, every, want, waits):
    spec = {"name": "reader", "group": "shop", "file": "/x", **({"every": every} if every else {})}
    (found,) = tick_processes([spec])
    got = process_rows([found], {"calls": {}, "ticks": {found.id: ticks(NOW, jsonl((ago, row)))}}, NOW)[0]
    assert (got.cells["kind"], got.cells["state"], got.cells["waits"]) == ("tick", want, waits)
    assert set(got.raw["signals"]) == {"ticks"} and got.key == ("process", "shop/reader")


ITEM = {"judges": {"live": True, "acts": {"live": False}}, "imports": {"live": False}, "notes": {"live": "later"}, "live": True}


@pytest.mark.parametrize(
    "entries, want",
    [
        (["shop:judges.live"], Signal()),
        (["shop:live", "shop:judges.live"], Signal()),
        (["shop:judges.live", "shop:judges.acts.live", "shop:imports.live"], Signal(off=True, note="switch shop:judges.acts.live off")),
        (["shop:gone.live"], Signal(note="switch shop:gone.live not found")),
        (["shop:judges"], Signal(note="switch shop:judges not found")),
        (["shop:notes.live.deep", "shop:notes.live"], Signal(note="switch shop:notes.live.deep not found")),
        (["shop:gone.live", "shop:imports.live"], Signal(off=True, note="switch shop:imports.live off")),
        (["lost:live", "shop:imports.live"], Signal(off=True, note="switch shop:imports.live off")),
        (["lost:live", "shop:judges.live"], None),
        (["lost:live", "shop:gone.live"], None),
        (["bare:live"], Signal(note="switch bare:live not found")),
    ],
)
def test_every_switch_must_read_true(entries, want):
    p = Process("shop", "sync", "cron", switch=entries, store="ecfg_a")
    assert switches([p], {("ecfg_a", "shop"): ITEM, ("ecfg_a", "bare"): None, ("ecfg_b", "lost"): {"live": False}}).get("shop/sync") == want


def test_a_process_reads_its_projects_store_and_its_own_switches():
    cron = {"/eve/judge/v1/cron/TOKEN_A": {"switch": ["shop:cron.live"]}, "/api/cron/sync": {"switch": ["shop:sync.live", "flags:sync"]}}
    project = {**SHOP, "edge_config": "ecfg_a", "cron": cron, "agent": [{"name": "judge", "switch": ["shop:judges.live"]}, {"name": "helper"}]}
    found = cron_processes([project], {"storefront": crons(listing(("/eve/judge/v1/cron/TOKEN_A", "* * * * *"), ("/api/cron/sync", "* * * * *")))})
    got = {p.name: (p.store, p.switch) for p in with_agents(project, found)}
    assert got == {"judge": ("ecfg_a", ["shop:judges.live"]), "sync": ("ecfg_a", ["shop:sync.live", "flags:sync"]), "helper": ("ecfg_a", [])}
    assert with_agents({**project, "agent": [{"name": "judge"}]}, found)[0].switch == ["shop:cron.live"]
    other = {"name": "other", "vercel": "other", "edge_config": "ecfg_b", "agent": [{"name": "x", "switch": ["shop:x"]}]}
    assert switch_items([project, SHOP, other]) == [("ecfg_a", "shop"), ("ecfg_a", "flags"), ("ecfg_b", "shop")]
