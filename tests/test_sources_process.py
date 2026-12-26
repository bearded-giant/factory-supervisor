import json
import shlex

import pytest
from conftest import recorded
from test_selection import enter_on, wait
from test_sources_processes import COUNT, HELPER, HELPERS, JUDGE, SHOP, config, metrics_argv, override, with_agent  # noqa: F401  pylint: disable=unused-import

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
    assert lines[3].split() == ["state", "ok"] and lines[4] == "why        last check-in ok, 1m ago"
    near = shlex.join(metrics_argv("30m", "1m", 'projectName:"storefront"'))
    want = ["calls      good: 200, 1m ago", f"command    {near}", "monitor    good: ok, 1m ago", f"command    {SENTRY}"]
    assert lines[-4:] == want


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
    cfg = config(with_agent(SHOP, HELPER, JUDGE), with_agent(HELPERS, {"name": "judge"}))
    want = {
        "shop/search": "no calls in the last 30m or 3d",
        "shop/helper": "no calls: agent on request",
        "shop/judge": "no calls: agent every 1m",
    }
    for process, text in want.items():
        assert shown("activity", await read("activity", process, cfg)).plain == text
    assert len((await read("activity", "helpers/judge", cfg)).rows) == 30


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
