import json
import time
import tomllib
from datetime import datetime, timezone

import pytest
from conftest import recorded

from fsup.config import CONFIG_TOML
from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources.ops import SOURCES

LIMITS = tomllib.loads(CONFIG_TOML)["limits"]
TASK = "msg_e60e1656-483a-4d31-9431-54bec598927e_1"
NEWEST = datetime(2026, 12, 18, 19, 30, 10, 359000, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def utc(monkeypatch):
    with monkeypatch.context() as m:
        m.setenv("TZ", "UTC")
        time.tzset()
        yield
    time.tzset()


def run(name, outputs, cfg, **opts):
    src = SOURCES[name]
    rows = src.parse(outputs, Context(), opts, cfg)
    text = src.render(rows, opts, Context(), 120).plain
    assert len(text.split("\n")) == 1 + len(rows)
    return rows, text


def tick_log(request, ts, msg, path="/api/cron/tick"):
    text = msg if isinstance(msg, str) else json.dumps(msg)
    return json.dumps({"type": "log", "data": {"timestamp": ts, "requestId": request, "requestPath": path, "message": text}})


def close(status="done", **extra):
    return {"turn": "tick", "status": status, "total_ms": 1500, "refreshed": 0, "stopped": 0, "outcomes": {}, **extra}


def ticks(lines, cfg, now=NEWEST + 60):
    return run("ticks", ["\n".join(lines)], cfg, _now=now)


def tick_rows(rows):
    return [r for r in rows if r.cells["kind"] == "tick"]


def test_ticks_group_by_request_id_newest_first(cfg, utc):
    rows, text = run("ticks", [recorded("tick_logs.jsonl")], cfg, _now=NEWEST + 60)
    ticks_ = tick_rows(rows)
    assert [r.cells["time"] for r in ticks_] == ["19:30:10", "19:25:09", "19:20:09", "19:15:10", "19:10:09", "19:05:09", "19:05:00"]
    assert [r.cells["request"] for r in ticks_][0] == "2hpr2-1797622206191-5d6546a54365" and ticks_[-1].cells["request"] == "syn-budget-tick"
    assert len(rows) == 15
    assert [r.cells["kind"] for r in rows[:3]] == ["tick", "task", "tick"]
    assert len(text.split("\n")) == 1 + len(rows)


def test_ticks_closing_line_fields_and_task_rows(cfg, utc):
    rows, _ = run("ticks", [recorded("tick_logs.jsonl")], cfg, _now=NEWEST + 60)
    tick, sub = rows[0], rows[1]
    assert tick.cells["status"] == "done" and tick.cells["took"] == "4.1s" and tick.cells["outcomes"] == "open 1"
    assert tick.raw["closing"]["total_ms"] == 4124 and tick.raw["closing"]["outcomes"] == {"open": 1} and len(tick.raw["lines"]) == 2
    assert tick.key is None and tick.url is None and tick.flag is None and tick.flag_key == "tick:2hpr2-1797622206191-5d6546a54365"
    assert sub.key == ("task", TASK) and sub.url is None and sub.flag is None and sub.flag_key == tick.flag_key
    assert (sub.cells["lane"], sub.cells["task"], sub.cells["outcome"], sub.cells["note"]) == ("adapter", TASK, "open", "pr #357")
    assert sub.raw["pr"].endswith("/pull/357")


def test_ticks_failed_producer_line_and_flags(cfg, utc):
    rows, text = run("ticks", [recorded("tick_logs.jsonl")], cfg, _now=NEWEST + 60)
    block = rows[10:13]
    tick, failed, opened = block
    assert tick.cells["request"] == "2497z-1797620706143-30638f3f232c" and tick.cells["outcomes"] == "failed 1, open 1" and tick.flag == "bad"
    assert failed.cells["outcome"] == "failed" and failed.cells["lane"] == "pr-fix" and failed.key is None and failed.flag == "bad"
    assert failed.cells["note"].startswith("Error: github GET /repos/acme/storefront/commits/")
    assert opened.flag is None and opened.key == ("task", TASK)
    assert "failed" in text


def test_ticks_budget_outcome_is_bad(cfg, utc):
    rows, text = run("ticks", [recorded("tick_logs.jsonl")], cfg, _now=NEWEST + 60)
    last = rows[-2:]
    assert last[0].cells["request"] == "syn-budget-tick" and last[0].flag == "bad" and last[0].cells["outcomes"] == "budget 1"
    assert last[1].cells["outcome"] == "budget" and last[1].flag == "bad" and last[1].key == ("task", "msg_syn-okendo-plan_1")
    assert [r.flag for r in rows[:10]] == [None] * 10
    assert "syn-okendo-plan_1  budget" in text.split("\n")[-1]


def test_ticks_skip_lines_without_data_and_other_paths(cfg):
    lines = [
        json.dumps({"type": "summary", "recordsReturned": 3}),
        "",
        "not json at all",
        tick_log("a", "2026-12-18T19:30:00.000Z", close()),
        tick_log("z", "2026-12-18T19:30:01.000Z", {"turn": "x"}, path="/api/other"),
        json.dumps({"type": "log", "data": {"requestId": "n", "requestPath": "/api/cron/tick"}}),
    ]
    rows, _ = ticks(lines, cfg)
    assert [r.cells["request"] for r in rows] == ["a"]


def test_ticks_non_json_message_shown_as_text(cfg, utc):
    lines = [
        tick_log("a", "2026-12-18T19:30:00.000Z", "Error: boom\n  at tick (file.js:1)"),
        tick_log("a", "2026-12-18T19:30:02.000Z", "42"),
        tick_log("a", "2026-12-18T19:30:03.000Z", close()),
    ]
    rows, text = ticks(lines, cfg)
    assert [r.cells["kind"] for r in rows] == ["tick", "task", "task"]
    assert rows[1].cells["outcome"] == "log" and rows[1].cells["note"] == "Error: boom at tick (file.js:1)" and rows[1].key is None and rows[1].flag is None
    assert rows[2].cells["note"] == "42" and rows[2].raw == {"text": "42"}
    assert "\n" not in rows[1].cells["note"] and len(text.split("\n")) == 4


def test_ticks_without_closing_line_derives_outcomes(cfg):
    lines = [
        tick_log("a", "2026-12-18T19:30:00.000Z", close(outcomes={"open": 1})),
        tick_log(
            "b",
            "2026-12-18T19:32:00.000Z",
            {"turn": "tick", "repo": "r", "lane": "adapter", "task": "msg_t_1", "outcome": "started", "sandbox": "amber-quiet-heron"},
        ),
    ]
    rows, _ = ticks(lines, cfg, now=NEWEST + 200)
    assert [r.cells["request"] for r in tick_rows(rows)] == ["b", "a"]
    assert rows[0].cells["status"] == "no close" and rows[0].cells["took"] == "" and rows[0].cells["outcomes"] == "started 1" and rows[0].flag is None
    assert rows[1].cells["note"] == "sandbox amber-quiet-heron" and rows[1].cells["task"] == "msg_t_1"


def test_ticks_silent_over_ten_minutes_warns_on_newest_tick(cfg):
    lines = [tick_log("a", "2026-12-18T19:30:00.000Z", close()), tick_log("b", "2026-12-18T19:25:00.000Z", close())]
    base = datetime(2026, 12, 18, 19, 30, tzinfo=timezone.utc).timestamp()
    fresh, _ = ticks(lines, cfg, now=base + 600)
    assert [r.flag for r in fresh] == [None, None]
    rows, _ = ticks(lines, cfg, now=base + 601)
    assert [r.flag for r in rows] == ["warn", None] and rows[0].flag_key == "tick:silent" and rows[0].cells["request"] == "a"


def test_ticks_silent_keeps_a_worse_flag(cfg):
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", close(outcomes={"failed": 1}))], cfg, now=NEWEST + 3600)
    assert rows[0].flag == "bad" and rows[0].flag_key == "tick:a"


def test_ticks_no_closing_line_in_window_is_silent(cfg):
    lines = [tick_log("a", "2026-12-18T19:30:00.000Z", {"turn": "tick", "outcome": "open", "task": "msg_t_1"})]
    rows, _ = ticks(lines, cfg)
    assert rows[0].flag == "warn" and rows[0].flag_key == "tick:silent" and rows[0].cells["status"] == "no close"


def test_ticks_empty_window_gives_one_silent_row(cfg):
    for out in ("", json.dumps({"type": "summary", "recordsReturned": 0})):
        rows, text = ticks([out], cfg)
        assert len(rows) == 1 and rows[0].flag == "warn" and rows[0].flag_key == "tick:silent" and rows[0].cells["kind"] == "gap"
        assert "no tick lines" in text


def test_ticks_unparseable_output_raises(cfg):
    with pytest.raises(ValueError):
        SOURCES["ticks"].parse(["Error: not logged in\nrun vercel login"], Context(), {}, cfg)


def test_ticks_status_off_raises_nothing(cfg):
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", {"turn": "tick", "status": "off"})], cfg)
    assert (
        len(rows) == 1
        and rows[0].flag is None
        and rows[0].cells["status"] == "off"
        and rows[0].cells["took"] == ""
        and rows[0].cells["outcomes"] == "factory.live off"
    )


def test_ticks_status_busy_warns(cfg):
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", {"turn": "tick", "status": "busy"})], cfg)
    assert len(rows) == 1 and rows[0].flag == "warn" and rows[0].cells["status"] == "busy" and rows[0].cells["outcomes"] == "another tick holds the lock"


def test_ticks_lock_release_failed_after_done_is_a_flagged_sub_line(cfg):
    lines = [
        tick_log("a", "2026-12-18T19:30:00.000Z", close(outcomes={"open": 1})),
        tick_log("a", "2026-12-18T19:30:01.000Z", {"turn": "tick", "status": "lock-release-failed", "error": "Error: redis del failed"}),
    ]
    rows, _ = ticks(lines, cfg)
    tick, sub = rows
    assert [r.cells["kind"] for r in rows] == ["tick", "task"]
    assert tick.cells["status"] == "done" and tick.cells["took"] == "1.5s" and tick.cells["outcomes"] == "open 1" and tick.raw["closing"]["status"] == "done"
    assert tick.flag == "bad" and sub.flag == "bad"
    assert sub.cells["outcome"] == "lock-release-failed" and sub.cells["note"] == "Error: redis del failed" and sub.key is None


def test_ticks_overtime_and_tend_failed_are_sub_lines_not_closings(cfg):
    task = "msg_t_1"
    lines = [
        tick_log(
            "a",
            "2026-12-18T19:30:00.000Z",
            {"turn": "tick", "status": "tend-failed", "sandbox": "amber-quiet-heron", "task": task, "error": "Error: stop failed"},
        ),
        tick_log("a", "2026-12-18T19:30:01.000Z", {"turn": "tick", "status": "overtime", "sandbox": "amber-quiet-heron", "task": task}),
        tick_log("a", "2026-12-18T19:30:02.000Z", close(outcomes={"open": 1})),
    ]
    rows, _ = ticks(lines, cfg)
    assert [r.cells["kind"] for r in rows] == ["tick", "task", "task"]
    assert rows[0].cells["status"] == "done" and rows[0].cells["outcomes"] == "open 1"
    assert [(r.cells["outcome"], r.cells["task"], r.flag) for r in rows[1:]] == [("tend-failed", task, "bad"), ("overtime", task, "bad")]
    assert rows[1].cells["note"] == "sandbox amber-quiet-heron Error: stop failed" and rows[2].cells["note"] == "sandbox amber-quiet-heron"
    rows, _ = ticks(lines[:2], cfg)
    assert rows[0].cells["status"] == "no close" and rows[0].flag == "bad" and rows[0].cells["outcomes"] == "tend-failed 1, overtime 1"


def outcome_line(outcome, **extra):
    return {"turn": "tick", "repo": "r", "lane": "adapter", "task": "msg_t_1", "outcome": outcome, **extra}


@pytest.mark.parametrize(
    "outcome, extra, flag",
    [
        ("budget", {}, "bad"),
        ("failed", {"error": "Error: boom"}, "bad"),
        ("stuck", {"pr": 356, "reasons": ["red checks: factory-pr"]}, "bad"),
        ("blocked", {"reason": "two tries"}, "bad"),
        ("invalid", {"reason": "no repo"}, "warn"),
        ("not-allowed", {"by": "someone"}, "warn"),
        ("closed", {"pr": "https://github.com/o/r/pull/9"}, "warn"),
        ("cap", {"reason": "runs-a-day-unread"}, "bad"),
        ("cap", {"reason": "open-prs-unread"}, "bad"),
        ("cap", {"reason": "live-runs"}, None),
        ("cap", {"reason": "runs-a-day"}, None),
        ("cap", {"reason": "open-prs"}, None),
        ("cap", {}, None),
        ("open", {"pr": "https://github.com/o/r/pull/9"}, None),
        ("landed", {"pr": "https://github.com/o/r/pull/9"}, None),
        ("started", {"sandbox": "amber-quiet-heron"}, None),
        ("fix", {"pr": 356, "reasons": ["red checks: factory-pr"]}, None),
        ("in-progress", {}, None),
    ],
)
def test_ticks_outcome_flags(cfg, outcome, extra, flag):
    lines = [tick_log("a", "2026-12-18T19:30:00.000Z", outcome_line(outcome, **extra)), tick_log("a", "2026-12-18T19:30:01.000Z", close())]
    rows, _ = ticks(lines, cfg)
    assert [r.flag for r in rows] == [flag, flag] and rows[1].cells["outcome"] == outcome


@pytest.mark.parametrize(
    "counts, flag",
    [
        ({"deadline": 1}, "warn"),
        ({"deadline": 1, "open": 2}, "warn"),
        ({"deadline": 1, "failed": 1}, "bad"),
        ({"stuck": 1}, "bad"),
        ({"landed": 1, "closed": 1}, "warn"),
        ({"open": 1}, None),
    ],
)
def test_ticks_closing_outcome_counts_flags(cfg, counts, flag):
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", close(outcomes=counts))], cfg)
    assert rows[0].flag == flag and rows[0].cells["outcomes"] == ", ".join(f"{k} {v}" for k, v in counts.items())


def test_ticks_a_warn_sub_line_does_not_mask_a_bad_one(cfg):
    lines = [
        tick_log("a", "2026-12-18T19:30:00.000Z", outcome_line("closed", pr="https://github.com/o/r/pull/9")),
        tick_log("a", "2026-12-18T19:30:01.000Z", outcome_line("failed", error="Error: x", task="msg_t_2")),
        tick_log("a", "2026-12-18T19:30:02.000Z", close()),
    ]
    rows, _ = ticks(lines, cfg)
    assert [r.flag for r in rows] == ["bad", "warn", "bad"]


def test_ticks_recorded_six_hours_flags_no_off_tick(cfg, utc):
    now = datetime(2026, 12, 18, 21, 46, tzinfo=timezone.utc).timestamp()
    rows, text = run("ticks", [recorded("tick_logs_6h.jsonl")], cfg, _now=now)
    all_ticks = tick_rows(rows)
    off = [r for r in all_ticks if r.cells["status"] == "off"]
    assert len(all_ticks) == 55 and len(off) == 8 and all(r.flag is None for r in off)
    assert all(r.cells["status"] in ("done", "off") for r in all_ticks)
    flagged = [r for r in all_ticks if r.flag]
    assert len(flagged) == 3 and {r.flag for r in flagged} == {"bad"} and all(r.cells["status"] == "done" for r in flagged)
    overtime = next(r for r in rows if r.cells["kind"] == "task" and r.cells["outcome"] == "overtime")
    assert overtime.flag == "bad" and overtime.cells["task"] == "msg_24eb3b18-93ac-4866-b671-04b74f2069e5_1"
    assert len(text.split("\n")) == 1 + len(rows)


async def test_ticks_six_hours_through_the_fake_cli(cfg, fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_MAP", "tick_logs.jsonl=tick_logs_6h.jsonl")
    now = datetime(2026, 12, 18, 21, 46, tzinfo=timezone.utc).timestamp()
    feed = Feed(SOURCES["ticks"], {"_now": now}, Runner(), cfg)
    await feed.refresh(Context())
    off = [r for r in tick_rows(feed.rows) if r.cells["status"] == "off"]
    assert feed.error is None and len(off) == 8 and all(r.flag is None for r in off)


def test_ticks_overtime_anywhere_is_bad(cfg):
    task = {"turn": "tick", "repo": "r", "lane": "adapter", "task": "msg_t_1", "outcome": "stopped", "note": "Overtime past 50m"}
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", task), tick_log("a", "2026-12-18T19:30:01.000Z", close())], cfg)
    assert [r.flag for r in rows] == ["bad", "bad"]
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", close(outcomes={"overtime": 1}))], cfg)
    assert rows[0].flag == "bad"
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", "overtime: sandbox past its minutes"), tick_log("a", "2026-12-18T19:30:01.000Z", close())], cfg)
    assert [r.flag for r in rows] == ["bad", "bad"]


def test_ticks_failed_outcome_in_closing_counts_is_bad(cfg):
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", close(outcomes={"failed": 1}))], cfg)
    assert rows[0].flag == "bad"
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", close(outcomes={"cap": 1, "in-progress": 2}))], cfg)
    assert rows[0].flag is None and rows[0].cells["outcomes"] == "cap 1, in-progress 2"


def test_ticks_refreshed_and_stopped_counts(cfg):
    rows, _ = ticks([tick_log("a", "2026-12-18T19:30:00.000Z", close(refreshed=2, stopped=1, outcomes={"started": 1}))], cfg)
    assert rows[0].cells["outcomes"] == "started 1, refreshed 2, stopped 1"


def test_switches_paths_order_and_raw(cfg):
    rows, text = run("switches", [recorded("edge_item_factory.json")], cfg, _now=1797617731.589 + 6 * 3600)
    assert [r.cells["path"] for r in rows] == [
        "factory.live",
        "storefront.adapter.live",
        "storefront.build.live",
        "storefront.pr-fix.live",
        "storefront.proof.live",
    ]
    assert [r.cells["on"] for r in rows] == [True, True, False, True, False]
    assert [r.raw["path"] for r in rows][:2] == [["live"], ["storefront", "adapter", "live"]]
    assert all(r.raw["item"]["key"] == "factory" and r.raw["value"] == r.cells["on"] for r in rows)
    assert all(r.key is None and r.url is None and r.flag is None for r in rows) and rows[2].flag_key == "switch:storefront.build.live"
    assert text.split("\n")[0].strip() == "Edge Config item factory, updated 6h 0m ago"
    assert len(text.split("\n")) == 6


def test_switches_flag_a_value_changed_since_last_read(cfg):
    first, _ = run("switches", [recorded("edge_item_factory.json")], cfg)
    item = json.loads(recorded("edge_item_factory.json"))
    item["value"]["storefront"]["proof"]["live"] = True
    rows, text = run("switches", [json.dumps(item)], cfg, _prev=first)
    assert {r.cells["path"]: r.flag for r in rows} == {
        "factory.live": None,
        "storefront.adapter.live": None,
        "storefront.build.live": None,
        "storefront.pr-fix.live": None,
        "storefront.proof.live": "warn",
    }
    assert "changed" in text.split("\n")[-1] and "changed" not in text.split("\n")[1]
    again, _ = run("switches", [json.dumps(item)], cfg, _prev=rows)
    assert [r.flag for r in again] == [None] * 5


def test_switches_new_path_since_last_read_is_flagged(cfg):
    first, _ = run("switches", [recorded("edge_item_factory.json")], cfg)
    item = json.loads(recorded("edge_item_factory.json"))
    item["value"]["storefront"]["maint"] = {"live": True}
    rows, _ = run("switches", [json.dumps(item)], cfg, _prev=first)
    assert [r.cells["path"] for r in rows if r.flag] == ["storefront.maint.live"]


def test_switches_skip_non_switch_keys_and_reject_junk(cfg):
    item = {"key": "factory", "value": {"live": False, "note": "x", "storefront": {"adapter": {"live": True}, "meta": {"owner": "x"}, "flat": 3}, "other": []}}
    rows, _ = run("switches", [json.dumps(item)], cfg)
    assert [(r.cells["path"], r.cells["on"]) for r in rows] == [("factory.live", False), ("storefront.adapter.live", True)]
    for junk in ("[]", '{"value": 3}', "{}", "Error: 404"):
        with pytest.raises(ValueError):
            SOURCES["switches"].parse([junk], Context(), {}, cfg)


def test_app_ok_row(cfg):
    rows, text = run("app", [recorded("healthz.json")], cfg)
    assert len(rows) == 1 and rows[0].cells == {"ok": True, "service": "factory", "version": "0.1.4", "env": "production", "changed_from": None}
    assert rows[0].flag is None and rows[0].flag_key == "app" and rows[0].raw["version"] == "0.1.4" and rows[0].key is None and rows[0].url is None
    assert len(text.split("\n")) == 2 and "0.1.4" in text


def test_app_not_ok_is_bad(cfg):
    rows, text = run("app", ['{"ok":false,"service":"factory","version":"0.1.4","env":"production"}'], cfg)
    assert rows[0].flag == "bad" and rows[0].cells["ok"] is False and "not ok" in text


def test_app_unparseable_body_is_a_bad_row_not_a_raise(cfg):
    for body, shown in (("", "empty response"), ("<html>502 Bad Gateway</html>\n", "<html>502 Bad Gateway</html>")):
        rows, text = run("app", [body], cfg)
        assert rows[0].flag == "bad" and rows[0].cells["ok"] is False and rows[0].cells["text"] == shown and shown in text


def test_app_new_version_is_warn(cfg):
    first, _ = run("app", ['{"ok":true,"service":"factory","version":"0.1.3","env":"production"}'], cfg)
    rows, text = run("app", [recorded("healthz.json")], cfg, _prev=first)
    assert rows[0].flag == "warn" and rows[0].cells["changed_from"] == "0.1.3" and "0.1.3 → 0.1.4" in text
    same, _ = run("app", [recorded("healthz.json")], cfg, _prev=rows)
    assert same[0].flag is None and same[0].cells["changed_from"] is None


def test_app_not_ok_beats_new_version(cfg):
    first, _ = run("app", ['{"ok":true,"version":"0.1.3"}'], cfg)
    rows, _ = run("app", ['{"ok":false,"version":"0.1.4"}'], cfg, _prev=first)
    assert rows[0].flag == "bad"


def test_limits_rows_without_counts(cfg):
    cfg.limits = LIMITS
    rows, text = run("limits", [], cfg)
    assert [(r.cells["kind"], r.cells["name"]) for r in rows] == [
        ("job", "adapter-plan"),
        ("job", "adapter-build"),
        ("job", "pr-fix"),
        ("job", "build"),
        ("job", "proof"),
        *[("job", j) for j in ("ci-health", "runtime-errors", "engine-failures", "agents-failures", "ci-main", "sync-health", "release-smoke", "feedback")],
        ("job", "feedback-fix"),
        ("job", "data-warden"),
        ("head", "LANE"),
        ("lane", "adapter"),
        ("lane", "build"),
        ("lane", "maint"),
        ("lane", "feedback"),
        ("lane", "proof"),
    ]
    assert rows[0].cells == {"kind": "job", "name": "adapter-plan", "dollars": 10, "turns": 150, "minutes": 40, "runs_a_day": 12, "tries": 2}
    adapter = rows[16]
    assert adapter.cells["live"] is None and adapter.cells["open"] is None and adapter.cells["live_runs"] == 4 and adapter.cells["open_pulls"] == 8
    assert adapter.cells["branches"] == "factory/build/adapters-" and adapter.raw["limits"]["live_runs"] == 4
    assert all(r.flag is None and r.key is None and r.url is None for r in rows)
    out = text.split("\n")
    assert len(out) == 1 + len(rows) and out[0].split() == ["JOB", "A", "RUN", "TURNS", "MINUTES", "RUNS/DAY", "TRIES"]
    assert out[1].split() == ["adapter-plan", "$10", "150", "40", "12", "2"] and out[16].split() == ["LANE", "LIVE", "RUNS", "OPEN", "PRS", "BRANCHES"]
    assert out[17].split() == ["adapter", "-", "of", "4", "-", "of", "8", "factory/build/adapters-"]
    assert out[20].split() == ["feedback", "-", "of", "2", "-", "of", "5", "factory/maint/feedback/,", "factory/maint/ask/,", "factory/maint/finding/"]


def test_limits_counts_and_at_cap_flag(cfg):
    cfg.limits = LIMITS
    counts = {"live": {"adapter": 4, "build": 1, "maint": 3}, "open": {"adapter": 3, "proof": 3, "build": 0}}
    rows, text = run("limits", [], cfg, _counts=counts)
    lanes = {r.cells["name"]: r for r in rows if r.cells["kind"] == "lane"}
    assert {k: v.flag for k, v in lanes.items()} == {"adapter": "bad", "build": None, "maint": "bad", "feedback": None, "proof": "bad"}
    assert lanes["adapter"].flag_key == "limit:adapter" and lanes["adapter"].cells["live"] == 4 and lanes["adapter"].cells["open"] == 3
    assert lanes["build"].cells["live"] == 1 and lanes["maint"].cells["open"] is None
    assert [r.flag for r in rows if r.cells["kind"] != "lane"] == [None] * 16
    assert any(line.split()[:6] == ["adapter", "4", "of", "4", "3", "of"] for line in text.split("\n"))
    assert any(line.split()[:6] == ["maint", "3", "of", "2", "-", "of"] for line in text.split("\n"))


def test_limits_under_cap_is_not_flagged(cfg):
    cfg.limits = LIMITS
    rows, _ = run("limits", [], cfg, _counts={"live": {"adapter": 3}, "open": {"adapter": 7}})
    assert all(r.flag is None for r in rows)


def test_limits_missing_config_says_so_with_no_rows(cfg):
    assert cfg.limits == {}
    rows, text = run("limits", [], cfg)
    assert rows == [] and text == "no [limits] in config.toml; fsup init writes a starter"
    rows, text = run("limits", [], cfg, _counts={"live": {"adapter": 1}})
    assert rows == [] and text.count("\n") == 0


def test_limits_lanes_only_use_the_lane_header(cfg):
    cfg.limits = {"lane": LIMITS["lane"]}
    rows, text = run("limits", [], cfg)
    assert [r.cells["kind"] for r in rows] == ["lane"] * 5
    assert text.split("\n")[0].split()[0] == "LANE" and len(text.split("\n")) == 6


def test_limits_has_no_command_and_no_timer():
    assert SOURCES["limits"].commands == [] and SOURCES["limits"].every is None and not SOURCES["limits"].stream


def test_every_source_declares_its_contract():
    assert set(SOURCES) == {"ticks", "switches", "app", "limits"}
    assert all(s.name == k and s.what and s.render and s.parse for k, s in SOURCES.items())
    assert [SOURCES[k].every for k in ("ticks", "switches", "app")] == [60, 60, 60]


@pytest.mark.parametrize("name", ["ticks", "switches", "app"])
def test_render_has_header_plus_one_line_a_row(name, cfg, utc):
    out = {"ticks": recorded("tick_logs.jsonl"), "switches": recorded("edge_item_factory.json"), "app": recorded("healthz.json")}[name]
    rows = SOURCES[name].parse([out], Context(), {"_now": NEWEST}, cfg)
    text = SOURCES[name].render(rows, {"_now": NEWEST}, Context(), 80)
    assert len(text.plain.split("\n")) == 1 + len(rows) and "\n" not in "".join(str(v) for r in rows for v in r.cells.values())


def test_render_with_no_rows_is_header_only(cfg):
    for name in ("ticks", "switches", "app", "limits"):
        text = SOURCES[name].render([], {}, Context(), 80).plain
        assert text.strip() and "\n" not in text


async def test_switches_through_the_fake_cli(cfg, fake):
    feed = Feed(SOURCES["switches"], {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error is None and len(feed.rows) == 5
    assert fake.argvs() == [["vercel", "api", "/v1/edge-config/ecfg_X/item/factory", "--raw", "--scope", "acme"]]
    assert feed.rows[0].cells == {"path": "factory.live", "on": True} and all(r.flag is None for r in feed.rows)
    await feed.refresh(Context(), force=True)
    assert all(r.flag is None for r in feed.rows)


async def test_ticks_and_app_through_the_fake_cli(cfg, fake):
    ticks_feed, app_feed = Feed(SOURCES["ticks"], {}, Runner(), cfg), Feed(SOURCES["app"], {}, Runner(), cfg)
    await ticks_feed.refresh(Context())
    await app_feed.refresh(Context())
    assert ticks_feed.error is None and app_feed.error is None and len(tick_rows(ticks_feed.rows)) == 7
    assert fake.argvs() == [
        ["vercel", "logs", "--since", "10m", "--json", "--project", "factory", "--scope", "acme"],
        ["curl", "-s", "https://factory.example.com/healthz"],
    ]
    assert app_feed.rows[0].cells["version"] == "0.1.4"


async def test_limits_through_the_feed_makes_no_call(cfg, fake):
    cfg.limits = LIMITS
    feed = Feed(SOURCES["limits"], {"_counts": {"live": {"proof": 2}}}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error is None and fake.argvs() == [] and len(feed.rows) == 21
    assert [r.cells["name"] for r in feed.rows if r.flag] == ["proof"]


def test_ticks_parked_and_plan_done_outcomes_raise_nothing(cfg, utc):
    lines = [
        tick_log(
            "syn-park",
            "2026-12-18T19:30:00.000Z",
            {"turn": "tick", "repo": "storefront", "lane": "adapter", "task": TASK, "outcome": "parked", "reason": "attentive: oauth"},
        ),
        tick_log(
            "syn-park",
            "2026-12-18T19:30:01.000Z",
            {"turn": "tick", "repo": "storefront", "lane": "adapter", "task": "", "outcome": "plan-done", "reason": "adapters-v2"},
        ),
        tick_log("syn-park", "2026-12-18T19:30:02.000Z", close(outcomes={"parked": 1, "plan-done": 1})),
    ]
    rows, text = ticks(lines, cfg)
    assert {r.flag for r in rows} == {None}
    assert "parked 1, plan-done 1" in text and "attentive: oauth" in text and "adapters-v2" in text
