import asyncio
import json
import tomllib
from dataclasses import asdict

import pytest
from conftest import FACTORY, recorded
from rich.text import Text

from fsup.app import FsupApp
from fsup.config import CONFIG_TOML, WINDOWS_TOML, Config, check_windows
from fsup.keys import resolve_keys
from fsup.model import Context, Row
from fsup.runner import Result, Runner
from fsup.selection import gather, resolve
from fsup.sources import registry
from fsup.sources.base import Source, argvs


@pytest.fixture
def data(cfg):
    cache = {
        ("vercel", "board", "tasks", "storefront/work", "--state", "all"): Result(recorded("board_tasks_work.json"), "", 0, 0),
        ("vercel", "board", "tasks", "factory/proof", "--state", "all"): Result(recorded("board_tasks_proof.json"), "", 0, 0),
        ("vercel", "sandbox", "list", "--all"): Result(recorded("sandbox_list.txt"), "", 0, 0),
        ("gh", "pr", "list", "-R"): Result(recorded("prs.json"), "", 0, 0),
        ("vercel", "logs"): Result("garbage", "", 0, 0),
        ("gh", "pr", "view"): Result("", "boom", 1, 0),
    }
    return gather(cache, cfg)


def test_gather_reads_tasks_sandboxes_prs(data):
    tasks, boxes, prs = data
    assert any(t["id"] == "msg_syn-klaviyo-build_1" for t in tasks)
    assert any(b["name"] == "syn-running-otter-AAAAAA" and b["tags"]["task"] == "msg_syn-klaviyo-build_1" for b in boxes)
    assert {"357", "346"} <= {str(p["number"]) for p in prs}


def test_piece_finds_claimed_task_sandbox_branch_pr(data):
    ctx = resolve("piece", "klaviyo", *data)
    assert (ctx.task, ctx.sandbox, ctx.branch, ctx.pr) == (
        "msg_syn-klaviyo-build_1",
        "syn-running-otter-AAAAAA",
        "factory/build/adapters-v1/klaviyo-klaviyo-source",
        None,
    )
    ctx = resolve("piece", "attentive", *data)
    assert ctx.branch == "factory/build/adapters-v1/attentive-attentive-source" and ctx.pr == "346" and ctx.sandbox is None


def test_task_sandbox_and_pr_walk_back_to_the_piece(data):
    assert resolve("task", "msg_syn-storefront-pr-346-fix-1_1", *data).piece == "attentive"
    ctx = resolve("sandbox", "syn-running-otter-AAAAAA", *data)
    assert (ctx.task, ctx.piece) == ("msg_syn-klaviyo-build_1", "klaviyo")
    ctx = resolve("pr", "357", *data)
    assert (ctx.branch, ctx.piece, ctx.pr) == ("factory/build/adapters-v1/judge_me-judge-me-source", "judge_me", "357")
    assert ctx.task is None


def test_unknown_values_leave_the_rest_empty(data):
    ctx = resolve("piece", "nope", *data)
    assert (ctx.piece, ctx.task, ctx.sandbox, ctx.pr, ctx.branch) == ("nope", None, None, None, None)


def config():
    starter = tomllib.loads(CONFIG_TOML)
    return Config(
        factory=dict(FACTORY),
        keys=resolve_keys({}),
        windows=check_windows(tomllib.loads(WINDOWS_TOML)["window"], "test"),
        source=starter["source"],
        limits=starter["limits"],
    )


async def wait(app, pilot, done, rounds=100):
    for _ in range(rounds):
        await pilot.pause(0.05)
        if done():
            return True
    return False


async def test_enter_on_a_piece_moves_every_pane(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    app = FsupApp(config())
    async with app.run_test(size=(184, 50)) as pilot:
        pieces = app.panes[("floor", "pieces")]
        assert await wait(app, pilot, lambda: pieces.rows and ("floor", "pieces") in app.polled)
        await pilot.press("tab")
        pieces.cursor = next(n for n, i in enumerate(pieces.shown) if pieces.rows[i].key == ("piece", "attentive"))
        await pilot.press("enter")
        assert app.ctx.pr == "346" and app.ctx.piece == "attentive"
        await pilot.press("2")
        feeds = {pid: app.feeds[("piece", pid)] for pid in app.pane_order()}
        assert await wait(app, pilot, lambda: feeds["pr"].rows and feeds["checks"].rows and feeds["tasks"].rows)
        assert any(r.cells.get("field") == "pull" and "346" in str(r.cells.get("value")) for r in feeds["pr"].rows)
        assert any("test-db" in str(r.cells) for r in feeds["checks"].rows)
        assert any("storefront-pr-346-fix-1" in str(r.cells) for r in feeds["tasks"].rows)
        assert "branch=factory/build/adapters-v1/attentive-attentive-source" in feeds["tasks"].argvs[0]
        assert feeds["runlog"].waiting == "pick a sandbox"
        assert "tasks · attentive" in str(app.panes[("piece", "tasks")].border_title)

        await pilot.press("1")
        pieces.cursor = next(n for n, i in enumerate(pieces.shown) if pieces.rows[i].key == ("piece", "klaviyo"))
        await pilot.press("enter", "2")
        assert await wait(app, pilot, lambda: app.ctx.sandbox == "syn-running-otter-AAAAAA")
        assert await wait(app, pilot, lambda: feeds["runlog"].rows and not feeds["runlog"].waiting)
        assert any("task #msg_syn-klaviyo-build_1" in str(r.cells) for r in feeds["runlog"].rows)
        assert feeds["pr"].waiting == "pick a pr"
    await app.runner.close()


async def test_a_refresh_keeps_the_cursor_on_the_same_field(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    app = FsupApp(config(), window="piece", piece="attentive")
    async with app.run_test(size=(184, 50)) as pilot:
        pane, feed = app.panes[("piece", "pr")], app.feeds[("piece", "pr")]
        assert await wait(app, pilot, lambda: feed.rows and not app.busy)
        app.focus_pane("pr")
        await pilot.press("j", "j", "j")
        before = feed.rows
        await app.poll(("piece", "pr"), force=True)
        assert feed.rows is not before and pane.rows is feed.rows
        assert pane.current_row().cells["field"] == "merge" and {r.key for r in pane.rows} == {("pr", "346")}
    await app.runner.close()


async def test_raw_follows_the_cursor_and_piece_flag_resolves(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    app = FsupApp(config(), window="runs", piece="klaviyo")
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: (app.ctx.task, app.ctx.sandbox) == ("msg_syn-klaviyo-build_1", "syn-running-otter-AAAAAA"))
        boxes = app.panes[("runs", "sandboxes")]
        assert await wait(app, pilot, lambda: boxes.rows)
        await pilot.press("g")
        raw = app.feeds[("runs", "raw")]
        assert await wait(app, pilot, lambda: raw.rows)
        assert any("syn-running-otter-AAAAAA" in str(r.cells) for r in raw.rows)
        await pilot.press("j")
        assert await wait(app, pilot, lambda: not any("syn-running-otter" in str(r.cells) for r in raw.rows))
    await app.runner.close()


async def test_enter_on_a_stopped_sandbox_shows_it_ended_and_never_reads_it(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    app = FsupApp(config(), window="runs")
    async with app.run_test(size=(184, 50)) as pilot:
        boxes = app.panes[("runs", "sandboxes")]
        assert await wait(app, pilot, lambda: boxes.rows)
        app.focus_pane("sandboxes")
        boxes.cursor = next(n for n, i in enumerate(boxes.shown) if boxes.rows[i].key == ("sandbox", "copper-allied-kingfisher-7LPoMQ"))
        await pilot.press("enter")
        assert app.ctx.sandbox == "copper-allied-kingfisher-7LPoMQ"
        log = app.feeds[("runs", "runlog")]
        assert await wait(app, pilot, lambda: log.rows and log.rows[0].raw.get("sandbox") == "copper-allied-kingfisher-7LPoMQ")
        assert [r.cells["line"] for r in log.rows] == ["run ended: log gone with the sandbox"] and log.error is None
        assert not [a for a in fake.argvs() if a[:3] == ["vercel", "sandbox", "read"]]
    await app.runner.close()


def test_gather_reads_every_page_of_tasks(cfg):
    from fsup.runner import Result  # pylint: disable=import-outside-toplevel

    page = lambda ids: Result(
        json.dumps({"tasks": [{"message": {"id": i, "labels": {}, "task": {"state": "ready"}}} for i in ids], "cursor": ids[-1]}), "", 0, 0
    )
    cache = {
        ("vercel", "board", "tasks", "storefront/work", "--state", "all", "--json", "-n", "200"): page(["a", "b"]),
        ("vercel", "board", "tasks", "storefront/work", "--state", "all", "--json", "-n", "200", "--after", "b"): page(["c"]),
    }
    assert {t["id"] for t in gather(cache, cfg)[0]} == {"a", "b", "c"}


async def test_a_capped_task_read_says_so_in_the_pane_title(fake, tmp_path, monkeypatch):
    from test_sources_board import big_board  # pylint: disable=import-outside-toplevel

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    big_board(tmp_path, monkeypatch, 2100)
    app = FsupApp(config())
    async with app.run_test(size=(184, 50)) as pilot:
        pane = app.panes[("floor", "pieces")]
        assert await wait(app, pilot, lambda: app.feeds[("floor", "pieces")].capped and "first 2000 tasks" in str(pane.pane_title), rounds=200)
    await app.runner.close()


def test_a_piece_that_needs_you_resolves_to_the_task_that_waits(data):
    tasks, boxes, prs = data
    oldest = next(t for t in tasks if t["name"] == "attentive-plan")
    assert resolve("piece", "attentive", tasks, boxes, prs).task != oldest["id"]
    oldest.update(state="blocked", blocked={"kind": "needs_input", "reason": "which host?"})
    assert resolve("piece", "attentive", tasks, boxes, prs).task == oldest["id"]


AGENTS_TOML = """
[[window]]
name = "agents"
layout = "processes / (pieces | follower)"

[window.pane.follower]
source = "cmd"
run = "echo {process}"

[[window]]
name = "piece"
layout = "tasks"
"""


def agents_config():
    starter, cfg = tomllib.loads(CONFIG_TOML), config()
    cfg.processes, cfg.projects = starter["processes"], starter["project"]
    cfg.windows = check_windows(tomllib.loads(AGENTS_TOML)["window"], "test")
    return cfg


async def enter_on(app, pilot, pid, key):
    app.focus_pane(pid)
    pane = app.pane()
    pane.cursor = next(n for n, i in enumerate(pane.shown) if pane.rows[i].key == key)
    await pilot.press("enter")


async def test_enter_on_a_process_keeps_the_piece_and_a_piece_keeps_the_process(fake):
    app = FsupApp(agents_config())
    async with app.run_test(size=(184, 50)) as pilot:
        pane = app.panes[("agents", "processes")]
        follower = app.feeds[("agents", "follower")]
        assert await wait(app, pilot, lambda: len(app.polled) == len(app.feeds) and not app.busy)
        assert follower.waiting == "pick a process" and app.tabs_line(184).plain.endswith("pull -   proc - ")
        await enter_on(app, pilot, "pieces", ("piece", "attentive"))
        assert app.win == "piece" and (app.ctx.piece, app.ctx.pr, app.ctx.process) == ("attentive", "346", None)
        await pilot.press("1")
        assert await wait(app, pilot, lambda: not app.busy)

        before, read = asdict(app.ctx), len(fake.argvs())
        for result in app.runner.cache.values():
            result.at = 0.0
        await enter_on(app, pilot, "processes", ("process", "shop/compare"))
        assert app.win == "agents" and asdict(app.ctx) == {**before, "process": "shop/compare"}
        assert app.said == "selected process shop/compare" and app.tabs_line(184).plain.endswith("pull #346   proc shop/compare ")
        assert [line.plain.split()[2] for line in pane.lines() if line.plain.startswith("▸ ")] == ["compare"]
        assert await wait(app, pilot, lambda: [r.cells["line"] for r in follower.rows] == ["shop/compare"])
        assert await wait(app, pilot, lambda: not app.busy) and fake.argvs()[read:] == []

        await enter_on(app, pilot, "processes", ("process", "shop/search"))
        assert [line.plain.split()[2] for line in pane.lines() if line.plain.startswith("▸ ")] == ["search"]
        await enter_on(app, pilot, "pieces", ("piece", "klaviyo"))
        assert (app.win, app.ctx.piece, app.ctx.process) == ("piece", "klaviyo", "shop/search")
        assert app.ctx.sandbox != before["sandbox"] or app.ctx.task != before["task"]
    await app.runner.close()


async def test_a_narrow_screen_cuts_the_process_before_the_pull(fake):
    app = FsupApp(agents_config(), poll=False)
    app.ctx = Context(piece="attentive", pr="346", process="shop/search")
    async with app.run_test(size=(70, 50)) as pilot:
        await pilot.pause()
        shown = app.tabs_bar.render_line(0).text
        assert "piece attentive" in shown and "pull #346" in shown and "shop/search" not in shown


def test_a_source_that_follows_the_process_asks_for_one(cfg):
    source = Source(name="lanes", what="", commands=[["lanes", "{process}"]], every=None, parse=None, render=None, follows=("process",))
    assert argvs(source, {}, Context(piece="attentive"), cfg.factory) == "pick a process"
    assert argvs(source, {}, Context(process="shop/search"), cfg.factory) == [["lanes", "shop/search"]]


async def test_p_selects_a_piece_as_enter_does_and_stays_on_the_window(fake):
    app = FsupApp(agents_config())
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: len(app.polled) == len(app.feeds) and not app.busy)
        await enter_on(app, pilot, "processes", ("process", "shop/search"))
        await enter_on(app, pilot, "pieces", ("piece", "attentive"))
        await pilot.press("1", "p", *"klaviyo", "enter")
        assert await wait(app, pilot, lambda: app.ctx.piece == "klaviyo" and not app.busy)
        assert (app.win, app.said) == ("agents", "selected piece klaviyo")
        by_p = (app.ctx, app.picked)
        await enter_on(app, pilot, "pieces", ("piece", "klaviyo"))
        assert by_p == (app.ctx, app.picked) and app.ctx.task == "msg_syn-klaviyo-build_1" and app.ctx.process == "shop/search"
    await app.runner.close()


def gated(name, gate):
    return Source(
        name=name,
        what="",
        commands=[["true"]],
        every=None,
        parse=None,
        render=lambda rows, *_: Text("\n".join(str(r.cells["line"]) for r in rows)),
        follows=(name,),
        gate=gate,
    )


async def test_a_pane_that_follows_the_process_through_a_gate_reads_again(fake):
    async def gate(_runner, ctx, _config):
        return [Row(cells={"line": ctx.process})]

    cfg = agents_config()
    cfg.windows = [{"name": "agents", "layout": "processes / process"}]
    app = FsupApp(cfg, sources={**registry(), "process": gated("process", gate)})
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: len(app.polled) == len(app.feeds) and not app.busy)
        await enter_on(app, pilot, "processes", ("process", "shop/search"))
        assert await wait(app, pilot, lambda: [r.cells["line"] for r in app.feeds[("agents", "process")].rows] == ["shop/search"])
    await app.runner.close()


@pytest.mark.parametrize("keys,left", [(("x",), None), ((",", *"desk", "enter"), ("desk", "task"))])
async def test_a_pane_closed_or_renamed_while_it_reads(fake, keys, left):
    go = asyncio.Event()

    async def gate(_runner, _ctx, _config):
        await go.wait()
        return [Row(cells={"line": "read"})]

    cfg = agents_config()
    cfg.windows = [{"name": "agents", "layout": "task / pieces"}]
    app = FsupApp(cfg, sources={**registry(), "task": gated("task", gate)})
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: ("agents", "task") in app.busy)
        await pilot.press(*keys)
        assert await wait(app, pilot, lambda: ("agents", "task") not in app.feeds)
        go.set()
        assert await wait(app, pilot, lambda: not app.busy, rounds=40)
        assert {k for k in app.polled if k[1] == "task"} == ({left} if left else set())
        assert not left or app.panes[left].rows
    await app.runner.close()


class HeldRunner(Runner):
    def __init__(self, token):
        super().__init__()
        self.token, self.reading, self.go = token, asyncio.Event(), asyncio.Event()

    async def run(self, argv, max_age=0.0):
        if argv[:3] == ["gh", "pr", "view"] and self.token in argv:
            self.reading.set()
            await self.go.wait()
        return await super().run(argv, max_age)


@pytest.mark.parametrize("on_screen", [True, False])
async def test_a_piece_picked_while_a_pane_reads_the_last_one_is_read_next(fake, on_screen):
    cfg = agents_config()
    cfg.windows[1]["layout"] = "tasks | pr"
    runner = HeldRunner("346")
    app = FsupApp(cfg, runner=runner)
    key = ("piece", "pr")
    pulls = lambda: [a[3] for a in fake.argvs() if a[:3] == ["gh", "pr", "view"]]
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: ("agents", "pieces") in app.polled and not app.busy)
        await enter_on(app, pilot, "pieces", ("piece", "attentive"))
        await asyncio.wait_for(runner.reading.wait(), 5)
        await pilot.press("1")
        if on_screen:
            await enter_on(app, pilot, "pieces", ("piece", "judge_me"))
        else:
            await pilot.press("p", *"judge", "enter")
        assert await wait(app, pilot, lambda: app.ctx.pr == "357") and key in app.busy
        runner.go.set()
        if not on_screen:
            assert await wait(app, pilot, lambda: key not in app.busy) and pulls() == ["346"]
            await pilot.press("2")
        assert await wait(app, pilot, lambda: pulls() == ["346", "357"] and key not in app.busy, rounds=40)
        assert any("357" in str(r.cells.get("value")) for r in app.feeds[key].rows if r.cells.get("field") == "pull")
    await app.runner.close()


async def test_a_task_found_while_a_pane_reads_is_read_next(fake):
    seen, go = [], asyncio.Event()

    async def gate(_runner, ctx, _config):
        seen.append(ctx.task)
        await go.wait()
        return [Row(cells={"line": ctx.task})]

    cfg = agents_config()
    cfg.windows = [{"name": "agents", "layout": "pieces / task"}]
    app = FsupApp(cfg, sources={**registry(), "task": gated("task", gate)}, piece="klaviyo")
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: app.ctx.task and seen)
        go.set()
        assert await wait(app, pilot, lambda: seen == [None, "msg_syn-klaviyo-build_1"] and not app.busy, rounds=40)
        assert [r.cells["line"] for r in app.feeds[("agents", "task")].rows] == ["msg_syn-klaviyo-build_1"]
    await app.runner.close()
