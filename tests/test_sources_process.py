import json
import os
import shlex
from datetime import datetime

import pytest
from conftest import recorded
from test_selection import enter_on, wait
from test_sources_processes import (  # noqa: F401  pylint: disable=unused-import
    COUNT,
    HELPER,
    HELPERS,
    JUDGE,
    SHOP,
    config,
    item_argv,
    metrics_argv,
    override,
    tick,
    with_agent,
    with_switch,
)

from fsup import cli
from fsup.app import FsupApp
from fsup.config import init
from fsup.keys import resolve_keys
from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources import registry
from fsup.theme import P

SENTRY = "sentry monitor list 'acme/*' --json --fresh"


async def read(name, process, cfg):
    feed = Feed(registry()[name], {}, Runner(), cfg)
    await feed.refresh(Context(process=process), force=True)
    return feed


def fields(feed):
    return {r.cells["field"]: r.cells["value"] for r in feed.rows if r.cells["field"] != "command"}


def blocks(feed):
    return {r.cells["field"]: (r.cells["verdict"], r.cells["value"], r.command) for r in feed.rows if "verdict" in r.cells}


def shown(name, feed):
    return registry()[name].render(feed.rows, {}, Context(), 100)


@pytest.fixture
def home(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    init()


def test_pane_process_prints_each_signal_with_its_command_and_the_reason(home, capsys):
    assert cli.main(["pane", "process", "--process", "shop/guard"]) == 0
    lines = capsys.readouterr().out.rstrip().split("\n")
    assert [line.split()[0] for line in lines[1:5]] == ["process", "kind", "state", "why"]
    assert lines[3].split() == ["state", "ok"] and lines[4] == "why        answered 200, 1m ago"
    near = shlex.join(metrics_argv("30m", "1m", 'projectName:"storefront"'))
    want = ["calls      good: 200, 1m ago", f"command    {near}", "monitor    good: ok, 1m ago", f"command    {SENTRY}"]
    want += ["switch     on: shop:judges.live", "command    vercel api /v1/edge-config/ecfg_example/item/shop --raw --scope acme"]
    assert lines[-6:] == want


def test_pane_process_prints_a_tick_and_its_file(home, capsys):
    assert cli.main(["pane", "process", "--process", "shop/reader"]) == 0
    lines = capsys.readouterr().out.rstrip().split("\n")
    file = os.path.expanduser("~/.local/state/reader/ticks.jsonl")
    assert [line.split(None, 1) for line in lines[1:6]][:4] == [["process", "shop/reader"], ["kind", "tick"], ["state", "ok"], ["why", "last run ok, 5m ago"]]
    assert lines[-2:] == ["ticks      good: two notes read and one o, 5m ago", f"command    tail -n 50 {file}"]


def test_pane_processes_marks_the_selected_row(home, capsys):
    assert cli.main(["pane", "processes", "--process", "shop/guard"]) == 0
    lines = capsys.readouterr().out.rstrip().split("\n")
    assert [line.split()[2] for line in lines if line.startswith("▸ ")] == ["guard"]
    assert cli.main(["pane", "processes"]) == 0
    assert "▸" not in capsys.readouterr().out


@pytest.mark.parametrize("source", ["process", "activity"])
def test_no_process_and_an_unknown_one(home, capsys, source):
    assert cli.main(["pane", source, "--process", "shop/nope"]) == 0
    assert capsys.readouterr().out == "no process shop/nope\n"
    assert cli.main(["pane", source]) == 0
    assert "pick a process (--process NAME)" in capsys.readouterr().err


async def test_a_late_cron_says_the_gap_and_the_interval(fake):
    feed = await read("process", "shop/search", config(SHOP))
    got = fields(feed)
    assert (got["state"], got["why"], got["schedule"], got["every"]) == ("late", "no call for 31m, expected every 5m", "*/5 * * * *", "5m")
    assert blocks(feed)["calls"][:2] == ("silent", "no call in 31m") and "next" not in got
    assert {r.key for r in feed.rows} == {("process", "shop/search")}
    assert [(r.cells["field"], r.flag, r.flag_key) for r in feed.rows if r.flag] == [("state", "warn", "process:shop/search")]


async def test_the_calls_block_holds_the_window_that_answered(fake, monkeypatch):
    cfg = config(SHOP, HELPERS)
    near, far = (shlex.join(metrics_argv(*span)) for span in (("30m", "1m"), ("3d", "1h")))
    feed = await read("process", "helpers/nightly_clean", cfg)
    assert fields(feed)["why"] == "last call 503, 1m ago" and blocks(feed)["calls"] == ("bad", "503, 1m ago", far)
    assert blocks(await read("process", "shop/search", cfg))["calls"][2] == near
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--since 3d")
    failed = "read failed: fake: failing on purpose: --since "
    assert blocks(await read("process", "helpers/nightly_clean", cfg))["calls"] == ("no signal", f"{failed}3d", far)
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--since 30m")
    assert blocks(await read("process", "shop/import", cfg))["calls"] == ("no signal", f"{failed}30m", near)
    assert blocks(await read("process", "helpers/nightly_clean", cfg))["calls"] == ("bad", "503, 1m ago", far)


async def test_a_failed_sentry_shows_in_its_block_and_leaves_the_others(fake, monkeypatch):
    cfg = config(with_agent(SHOP, JUDGE))
    good = blocks(await read("process", "shop/judge", cfg))
    monkeypatch.setenv("FSUP_FAKE_FAIL", "monitor list")
    feed = await read("process", "shop/judge", cfg)
    got = blocks(feed)
    assert feed.error is None and got.pop("monitor") == ("no signal", "read failed: fake: failing on purpose: monitor list", SENTRY)
    assert good.pop("monitor")[:2] == ("good", "ok, 1m ago") and got == good and set(got) == {"health", "runs"}


@pytest.mark.parametrize(
    "process, change, reason",
    [
        ("shop/sync", {}, "disabled in sentry"),
        ("shop/search", {}, "no monitor with this slug"),
        ("shop/guard", {"environments": []}, "no check-in from production"),
    ],
)
async def test_an_absent_monitor_says_why(fake, override, process, change, reason):  # noqa: F811
    said = json.loads(recorded("monitors.json"))
    next(m for m in said if m["slug"] == "shop-guard").update(change)
    override("monitors.json", json.dumps(said, indent=1))
    assert blocks(await read("process", process, config(SHOP)))["monitor"] == ("no signal", reason, SENTRY)


async def test_a_monitor_slug_without_a_sentry_org(fake):
    feed = await read("process", "shop/guard", config(SHOP, sentry=None))
    assert blocks(feed)["monitor"] == ("no signal", "no sentry in [processes]", None) and feed.rows[-1].cells["field"] == "monitor"


async def test_an_agent_shows_its_health_and_runs_with_their_errors(fake, monkeypatch):
    cfg = config(with_agent(SHOP, HELPER, {**JUDGE, "health": "/eve/down/v1/health"}))
    feed = await read("process", "shop/judge", cfg)
    assert (fields(feed)["state"], fields(feed)["why"]) == ("failed", "health 503") and "path" not in fields(feed)
    got = blocks(feed)
    assert got["health"] == ("bad", "503", "curl -fsS -m 10 https://shop.example.com/eve/down/v1/health")
    assert got["runs"] == ("good", "2 runs, 9h 44m ago", "vercel agent-runs list -p storefront --scope acme --since 24h -n 100 --json")
    helper = fields(await read("process", "shop/helper", cfg))
    assert (helper["every"], helper["why"], helper["health"]) == ("on request", "no run seen, no interval set", "ready")
    monkeypatch.setenv("FSUP_FAKE_FAIL", "-p storefront --scope acme --since")
    assert blocks(await read("process", "shop/judge", cfg))["runs"][1].startswith("read failed: fake: failing on purpose")


@pytest.mark.parametrize(
    "text, state, why, block",
    [
        ('{"start": 9, "ok": false, "result": "no list"}', "failed", "last run failed, 5m ago", ("bad", "no list, 5m ago")),
        ('{"start": 9, "result": "missed"}', "ok", "last run with no status, 5m ago", ("unclear", "missed, 5m ago")),
        ('{"start": 9, "ok": true}', "ok", "last run ok, 5m ago", ("good", "no result, 5m ago")),
        ("half a row}", "unknown", "no signal: ticks", ("no signal", "read failed: parse: ticks: no row")),
    ],
)
async def test_a_tick_shows_its_newest_row(fake, override, text, state, why, block):  # noqa: F811
    override("ticks.jsonl", text + "\n")
    feed = await read("process", "shop/reader", config(ticks=[tick("reader", every=900)]))
    assert (fields(feed)["state"], fields(feed)["why"]) == (state, why)
    assert blocks(feed) == {"ticks": (*block, "tail -n 50 /state/ticks.jsonl")}


async def test_a_switch_block_lists_each_path_over_its_command(fake):
    entries = ["shop:judges.live", "lost:live", "shop:imports.live", "shop:gone.live"]
    cfg = config(with_switch(SHOP, cron__import=entries))
    feed = await read("process", "shop/import", cfg)
    assert (fields(feed)["state"], fields(feed)["why"], feed.rows[2].flag) == ("off", "switch shop:imports.live is off", None)
    shop, lost = (" ".join(item_argv(item)) for item in ("shop", "lost"))
    at = next(i for i, r in enumerate(feed.rows) if r.cells["field"] == "switch")
    got = [(r.cells["field"], r.cells.get("verdict"), r.cells["value"], r.command) for r in feed.rows[at:]]
    assert got[:4] == [
        ("switch", "on", "shop:judges.live", shop),
        ("switch", "off", "shop:imports.live", shop),
        ("switch", "not found", "shop:gone.live", shop),
        ("command", None, shop, shop),
    ]
    assert got[4][:2] == ("switch", "no signal") and got[4][2].startswith("read failed: fake: no recording") and got[5] == ("command", None, lost, lost)
    copied = feed.rows[0].command.split("\n")
    assert len(copied) == len(set(copied)) == 4 and copied[-2:] == [shop, lost]
    text = shown("process", feed).plain
    assert "\nswitch     on: shop:judges.live\nswitch     off: shop:imports.live\nswitch     not found: shop:gone.live\ncommand    vercel api " in text


async def test_the_cost_of_a_day_shows_where_a_row_has_one(fake):
    cfg = config(with_agent(SHOP, HELPER, JUDGE, {"name": "door", "runs": "door"}), ticks=[tick("reader")])
    want = {"shop/judge": "$0.12 in 24h", "shop/reader": "$2.19 in 24h", "shop/door": "$0.00 in 24h", "shop/helper": None, "shop/sync": None}
    assert {name: fields(await read("process", name, cfg)).get("cost") for name in want} == want


async def test_a_process_of_a_project_whose_crons_failed_is_a_failed_read(fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "-p helpers")
    for name in ("process", "activity"):
        feed = await read(name, "helpers/judge", config(SHOP, HELPERS))
        assert feed.stale() == "failed: fake: failing on purpose: -p helpers"
        assert (await read(name, "shop/guard", config(SHOP, HELPERS))).error is None


async def test_activity_lists_calls_newest_first_with_a_red_503(fake, override):  # noqa: F811
    data = json.loads(recorded("cron_calls.json"))
    newest = max(r["timestamp"] for r in data["data"] if r[COUNT] and r["requestPath"] == "/api/cron/sync")
    data["data"].append({"timestamp": newest, "projectName": "storefront", "requestPath": "/api/cron/sync", "httpStatus": "503", COUNT: 2})
    override("cron_calls.json", json.dumps(data))
    feed = await read("activity", "shop/sync", config(SHOP, HELPERS))
    assert [(r.cells["status"], r.cells["count"]) for r in feed.rows[:3]] == [(503, 2), (200, 1), (200, 1)] and len(feed.rows) == 31
    times = [r.raw["timestamp"] for r in feed.rows]
    assert times == sorted(times, reverse=True) and len(feed.rows[0].cells["time"]) == 5
    assert {r.command for r in feed.rows} == {shlex.join(metrics_argv("30m", "1m"))} and not any(r.flag for r in feed.rows)
    lines = shown("activity", feed).split("\n")
    assert [lines[n].plain[s.start : s.end].strip() for n in range(1, len(lines)) for s in lines[n].spans if s.style == P["red"]] == ["503"]


async def test_activity_falls_back_to_three_days(fake):
    feed = await read("activity", "helpers/nightly_clean", config(SHOP, HELPERS))
    assert [(r.cells["status"], r.cells["count"]) for r in feed.rows] == [(503, 1)] * 3
    assert feed.rows[0].command == shlex.join(metrics_argv("3d", "1h")) and len(feed.rows[0].cells["time"]) == len("Dec 26 07:00")


async def test_activity_without_a_call_is_one_line(fake):
    idle = {"name": "judge", "every": 60}
    cfg = config(with_agent(SHOP, HELPER, idle, {"name": "door", "runs": "door"}), with_agent(HELPERS, {"name": "judge"}))
    want = {
        "shop/door": "no runs in the last 24h",
        "shop/search": "no calls in the last 30m or 3d",
        "shop/helper": "no calls: agent on request",
        "shop/judge": "no calls: agent every 1m",
    }
    for process, text in want.items():
        assert shown("activity", await read("activity", process, cfg)).plain == text
    assert len((await read("activity", "helpers/judge", cfg)).rows) == 30


def reds(text):
    return [part.plain[s.start : s.end].strip() for part in text.split("\n") for s in part.spans if s.style == P["red"]]


async def test_activity_lists_an_agents_runs_newest_first_and_marks_the_selected_one(fake):
    feed = await read("activity", "shop/judge", config(with_agent(SHOP, HELPER, JUDGE)))
    assert [r.key for r in feed.rows] == [("run", "wrun_syn041"), ("run", "wrun_syn181")]
    assert [(r.cells["turns"], r.cells["tokens"], r.cells["cost"], r.cells["origin"]) for r in feed.rows] == [
        (1, 62895, 0.080718, "schedule"),
        (1, 23381, 0.0400026, "schedule"),
    ]
    assert [r.cells["age"] for r in feed.rows] == ["9h 45m", "21h 29m"]
    at = datetime.fromisoformat(feed.rows[0].raw["createdAt"]).astimezone()
    assert feed.rows[0].cells["start"] == at.strftime("%b %d %H:%M")
    assert feed.rows[0].command == "vercel agent-runs trace wrun_syn041 -p storefront --scope acme --json"
    text = registry()["activity"].render(feed.rows, {}, Context(process="shop/judge", run="wrun_syn181"), 70).plain.split("\n")
    assert text[0].split() == ["START", "AGE", "TURNS", "TOKENS", "COST", "ORIGIN", "RUN"] and len(text) == 3
    assert text[1].startswith("  ") and text[2].startswith("▸ ") and "62,895" in text[1] and "$0.0807" in text[1]
    assert [a[8] for a in fake.argvs() if a[1] == "agent-runs"] == ["24h", "PAGE_2"]


async def test_a_long_run_id_shows_its_end_and_keeps_its_key(fake, override):  # noqa: F811
    long = "wrun_01JXAAAAAAAAAAAAAASYN197ZZ"
    override("runs_helpers.json", recorded("runs_helpers.json").replace("wrun_syn197", long))
    feed = await read("activity", "helpers/clerk", config(with_agent(HELPERS, {"name": "clerk", "runs": "nightly"})))
    assert (feed.rows[0].cells["run"], feed.rows[0].key) == ("…SYN197ZZ", ("run", long))


async def test_an_agent_with_a_cron_lists_its_runs_then_its_calls(fake, monkeypatch):
    cfg = config(SHOP, with_agent(HELPERS, {"name": "judge", "runs": "nightly"}))
    feed = await read("activity", "helpers/judge", cfg)
    assert [r.key for r in feed.rows[:3]] == [("run", "wrun_syn197"), ("run", "wrun_syn198"), None]
    assert feed.rows[2].cells == {"line": "calls"} and [r.cells["status"] for r in feed.rows[3:]] == [200] * 30
    assert feed.rows[2].command == feed.rows[3].command == shlex.join(metrics_argv("30m", "1m"))
    lines = shown("activity", feed).split("\n")
    assert len(lines) == len(feed.rows) + 1 and {s.style for s in lines[3].spans} == {P["dim"]}

    monkeypatch.setenv("FSUP_FAKE_FAIL", "-p helpers --scope acme --since")
    feed = await read("activity", "helpers/judge", cfg)
    assert feed.error is None and len(feed.rows) == 32
    assert shown("activity", feed).plain.startswith("read failed: fake: failing on purpose: -p helpers --scope acme --since\ncalls\n")
    only = config(with_agent(HELPERS, {"name": "clerk", "runs": "nightly"}))
    assert (await read("activity", "helpers/clerk", only)).stale() == "failed: fake: failing on purpose: -p helpers --scope acme --since"


async def test_activity_lists_a_ticks_rows_with_a_failed_one_in_red(fake):
    feed = await read("activity", "shop/reader", config(ticks=[tick("reader", every=900)]))
    names = ("took", "ended", "cost", "turns", "events", "result")
    got = [tuple(r.cells[n] for n in names) for r in feed.rows]
    assert got[0] == ("35s", "ok", 1.34, 12, "timer", "two notes read and one of them filed the other was a copy")
    assert got[2:4] == [("-", "-", None, None, "", ""), ("12s", "rc 1", 0.25, 2, "timer", "the list did not load")]
    starts = [r.raw["start"] for r in feed.rows]
    assert starts == sorted(starts, reverse=True) and len(starts) == 6
    assert feed.rows[0].raw["result"].endswith("filed\nthe other was a copy") and {r.command for r in feed.rows} == {"tail -n 50 /state/ticks.jsonl"}
    text = shown("activity", feed)
    assert text.plain.split("\n")[0].split() == ["START", "TOOK", "END", "COST", "TURNS", "EVENTS", "RESULT"] and len(text.split("\n")) == 7
    assert reds(text) == ["rc 1"] and len([a for a in fake.argvs() if a[0] == "tail"]) == 1


async def test_a_failed_tick_without_a_code_and_an_unread_file(fake, override, monkeypatch):  # noqa: F811
    cfg = config(ticks=[tick("reader")])
    override("ticks.jsonl", '{"start": 9, "ok": false, "events": "by hand"}\n')
    feed = await read("activity", "shop/reader", cfg)
    assert reds(shown("activity", feed)) == ["failed"] and feed.rows[0].cells["events"] == "by hand"
    monkeypatch.setenv("FSUP_FAKE_FAIL", "ticks.jsonl")
    assert (await read("activity", "shop/reader", cfg)).stale() == "failed: fake: failing on purpose: ticks.jsonl"


TRACE = "vercel agent-runs trace wrun_syn041 -p storefront --scope acme --json"


async def traced(run, process="shop/judge", cfg=None):
    feed = Feed(registry()["trace"], {}, Runner(), cfg or config(with_agent(SHOP, HELPER, JUDGE)))
    await feed.refresh(Context(process=process, run=run), force=True)
    return feed


async def test_trace_shows_the_run_its_turns_and_its_tool_calls(fake):
    feed = await traced("wrun_syn041")
    lines = shown("trace", feed).plain.split("\n")
    start = datetime.fromisoformat(feed.rows[1].raw["startedAt"]).astimezone().strftime("%b %d %H:%M")
    assert lines[0] == f"judge  anthropic/claude-sonnet-5.5  {start}  1 turn  $0.0807"
    assert lines[1].split() == ["turn", "1", "completed", "24.8s", "62,895", "tokens", "$0.0807"]
    assert [line.split() for line in lines[2:6]] == [
        ["read_fault", "completed", "308ms"],
        ["read_runs", "completed", "141ms"],
        ["read_stream", "completed", "35ms"],
        ["judge_fault", "completed", "66ms"],
    ]
    assert lines[6:] == ["message text is not in the trace"] and len(feed.rows) == 7
    assert [shlex.join(a) for a in fake.argvs()] == [TRACE] == list({r.command for r in feed.rows})


async def test_trace_shows_a_failed_call_in_red_and_an_unfinished_turn(fake, override):  # noqa: F811
    said = json.loads(recorded("trace.json"))
    turn = said["trace"]["eve"]["turns"][0]
    turn["toolCalls"][1]["status"] = "failed"
    said["trace"]["eve"]["turns"].append({"id": "turn_1", "startedAt": turn["completedAt"], "completedAt": None, "status": "running", "toolCalls": None})
    said["meta"]["contentOmitted"] = False
    override("trace.json", json.dumps(said, indent=1))
    text = shown("trace", await traced("wrun_syn041"))
    assert reds(text) == ["read_runs", "failed"] and "not in the trace" not in text.plain
    assert "  2 turns  $0.0807" in text.plain and text.plain.split("\n")[-1].split() == ["turn", "2", "running", "-", "-", "tokens", "-"]
    override("trace.json", '{"trace": {"runId": "wrun_syn041", "framework": "unknown"}}')
    assert (await traced("wrun_syn041")).stale() == "failed: parse: vercel agent-runs trace: no turns list"


@pytest.mark.parametrize("run", ["wrun syn041", "-wrun_syn041", "--help", "wrun_syn041\n", "", "wrun;x", "wrün"])
async def test_trace_refuses_what_is_no_run_id_without_a_command(fake, run):
    feed = await traced(run)
    assert shown("trace", feed).plain == f"not a run id: {run.strip()}" and fake.argvs() == []


async def test_trace_asks_for_a_run_and_an_agent_that_has_runs(fake):
    assert (await traced(None)).waiting == "pick a run"
    assert shown("trace", await traced("wrun_syn041", "shop/helper")).plain == "shop/helper has no agent runs"
    assert fake.argvs() == []


async def test_enter_on_a_run_shows_its_trace_and_another_process_clears_it(fake, monkeypatch):
    copied = []
    monkeypatch.setattr("fsup.clipboard.copy", lambda text, app=None: copied.append(text) or "test")
    cfg = config(with_agent(SHOP, HELPER, JUDGE))
    cfg.keys, cfg.windows = resolve_keys({}), [{"name": "agents", "layout": "processes / (activity | trace)"}, {"name": "work", "layout": "pieces"}]
    app = FsupApp(cfg)
    async with app.run_test(size=(184, 50)) as pilot:
        listed, runs, trace = (app.feeds[("agents", name)] for name in ("processes", "activity", "trace"))
        assert await wait(app, pilot, lambda: listed.rows and trace.waiting == "pick a run" and not app.busy)
        await enter_on(app, pilot, "processes", ("process", "shop/judge"))
        assert await wait(app, pilot, lambda: len(runs.rows) == 2 and not app.busy)
        assert app.ctx.run is None and trace.waiting == "pick a run"
        lists = [a for a in fake.argvs() if a[1:3] == ["agent-runs", "list"]]
        assert len(lists) == 2

        await enter_on(app, pilot, "activity", ("run", "wrun_syn041"))
        assert (app.ctx.run, app.ctx.process, app.said) == ("wrun_syn041", "shop/judge", "selected run wrun_syn041")
        assert [text.plain.split()[-1] for text in app.panes[("agents", "activity")].lines() if text.plain.startswith("▸ ")] == ["wrun_syn041"]
        assert await wait(app, pilot, lambda: trace.rows and not app.busy)
        drawn = app.panes[("agents", "trace")].text.plain
        assert "turn 1" in drawn and all(name in drawn for name in ("read_fault", "read_runs", "read_stream", "judge_fault"))
        assert [a for a in fake.argvs() if a[1:3] == ["agent-runs", "list"]] == lists
        assert [shlex.join(a) for a in fake.argvs() if a[1:3] == ["agent-runs", "trace"]] == [TRACE]
        await pilot.press("C")
        app.focus_pane("trace")
        await pilot.press("C")
        assert copied == [TRACE, TRACE]

        app.go_window("work")
        assert await wait(app, pilot, lambda: app.feeds[("work", "pieces")].rows and not app.busy)
        await enter_on(app, pilot, "pieces", ("piece", "attentive"))
        assert (app.ctx.piece, app.ctx.process, app.ctx.run) == ("attentive", "shop/judge", "wrun_syn041")
        app.go_window("agents")
        await enter_on(app, pilot, "processes", ("process", "shop/judge"))
        assert app.ctx.run == "wrun_syn041"
        await enter_on(app, pilot, "processes", ("process", "shop/helper"))
        assert (app.ctx.piece, app.ctx.process, app.ctx.run) == ("attentive", "shop/helper", None)
        assert await wait(app, pilot, lambda: trace.waiting == "pick a run" and not trace.rows and not app.busy)
    await app.runner.close()


async def test_activity_whose_window_failed_is_a_failed_read(fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--since 30m")
    assert (await read("activity", "shop/guard", config(SHOP))).stale() == "failed: fake: failing on purpose: --since 30m"


async def test_enter_moves_both_panes_and_each_command_runs_once(fake, monkeypatch):
    copied = []
    monkeypatch.setattr("fsup.clipboard.copy", lambda text, app=None: copied.append(text) or "test")
    cfg = config(SHOP, with_agent(HELPERS, {"name": "judge", "runs": "nightly", "health": "/eve/judge/v1/health"}))
    cfg.keys, cfg.windows = resolve_keys({}), [{"name": "agents", "layout": "processes / (process | activity)"}]
    app = FsupApp(cfg)
    async with app.run_test(size=(184, 50)) as pilot:
        why, calls = (app.feeds[("agents", name)] for name in ("process", "activity"))
        assert await wait(app, pilot, lambda: len(app.polled) == 3 and not app.busy)
        assert why.waiting == calls.waiting == "pick a process"
        await enter_on(app, pilot, "processes", ("process", "shop/guard"))
        assert await wait(app, pilot, lambda: why.rows and len(calls.rows) == 31 and not app.busy)
        assert fields(why)["process"] == "shop/guard" and app.panes[("agents", "process")].flags == 0

        await enter_on(app, pilot, "processes", ("process", "helpers/nightly_clean"))
        assert await wait(app, pilot, lambda: len(calls.rows) == 3 and not app.busy)
        assert fields(why)["process"] == "helpers/nightly_clean" and app.panes[("agents", "process")].flags == 1
        ran = [tuple(a) for a in fake.argvs()]
        assert len(ran) == len(set(ran)) == 7

        app.focus_pane("process")
        pane = app.pane()
        pane.cursor = 0
        await pilot.press("C")
        pane.cursor = next(i for i, r in enumerate(pane.rows) if r.cells["field"] == "monitor")
        await pilot.press("C")
        at = pane.cursor
        await app.poll(("agents", "process"), force=True)
        assert copied == [f"{shlex.join(metrics_argv('3d', '1h'))}\n{SENTRY}", SENTRY] and pane.cursor == at
    await app.runner.close()


async def test_both_panes_opened_with_a_process_share_every_read(fake):
    cfg = config(SHOP, HELPERS)
    cfg.keys, cfg.windows = resolve_keys({}), [{"name": "agents", "layout": "processes / (process | activity)"}]
    app = FsupApp(cfg)
    app.ctx = Context(process="shop/guard")
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: len(app.polled) == 3 and not app.busy)
        ran = [tuple(a) for a in fake.argvs()]
        assert len(ran) == len(set(ran)) == 5 and all(f.rows for f in app.feeds.values())
    await app.runner.close()
