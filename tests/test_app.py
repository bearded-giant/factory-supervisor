import json
import time
import tomllib

import pytest
from conftest import FACTORY, recorded
from rich.text import Text
from test_selection import enter_on, wait
from test_sources_processes import override  # noqa: F401  pylint: disable=unused-import
from textual.widgets import Input

from fsup.app import FsupApp, Overlay, Picker, help_overlay
from fsup.config import CONFIG_TOML, SOURCE_NAMES, WINDOWS_TOML, Config, check_windows, config_dir, init, load
from fsup.keys import resolve_keys
from fsup.model import Context, Row
from fsup.runner import Result, Runner
from fsup.shots import sample_config
from fsup.sources.base import Source
from fsup.theme import P

PIECES = ["attentive", "judge_me", "omnisend"]


def stub(name):
    def parse(outputs, ctx, opts, config):
        if name in ("pieces", "stages"):
            return [Row(cells={"piece": p, "stage": "review"}, key=("piece", p), flag="bad" if p == "attentive" else None, flag_key=p) for p in PIECES]
        if name == "sandboxes":
            return [Row(cells={"name": "s1"}, key=("sandbox", "s1"), raw={"name": "s1"})]
        return [Row(cells={"line": f"{name} {i}"}, raw={"i": i}) for i in range(3)]

    def render(rows, opts, ctx, width):
        return Text("\n").join([Text(name.upper())] + [Text(" ".join(str(v) for v in r.cells.values())) for r in rows])

    return Source(name=name, what=f"stub {name}", commands=[], every=None, parse=parse, render=render)


def make(**kw):
    cfg = Config(
        factory=dict(FACTORY), keys=resolve_keys({}), windows=check_windows(tomllib.loads(WINDOWS_TOML)["window"], "test"), actions=kw.pop("actions", {})
    )
    return FsupApp(cfg, sources={n: stub(n) for n in SOURCE_NAMES}, **kw)


async def settle(pilot):
    for _ in range(4):
        await pilot.pause()


async def test_windows_by_number_and_brackets():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        assert app.win == "floor" and app.focus_of["floor"] == "stages"
        await pilot.press("2")
        assert app.win == "piece" and app.focus_of["piece"] == "tasks"
        await pilot.press("]")
        assert app.win == "runs"
        await pilot.press("[", "[")
        assert app.win == "floor"
        assert [b.display for b in app.query(".window")] == [True] + [False] * 9
        await pilot.press("9")
        assert app.win == "agents" and app.focus_of["agents"] == "processes"
        await pilot.press("0")
        assert app.win == "process" and app.focus_of["process"] == "flow"
        await pilot.press("]")
        assert app.win == "floor"
        await pilot.press("[")
        assert app.win == "process"
        await pilot.press("1")
        app.windows = app.windows[:8]
        await pilot.press("9", "0")
        assert app.win == "floor"


async def test_tab_cycles_and_hjkl_by_geometry():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("tab")
        assert app.focus_of["floor"] == "pieces"
        await pilot.press("L")
        assert app.focus_of["floor"] in ("needs-you", "replies", "feed")
        await pilot.press("J", "J")
        assert app.focus_of["floor"] == "feed"
        await pilot.press("K")
        assert app.focus_of["floor"] == "replies"
        await pilot.press("K")
        assert app.focus_of["floor"] == "needs-you"
        await pilot.press("H")
        assert app.focus_of["floor"] == "pieces"
        await pilot.press("K")
        assert app.focus_of["floor"] == "stages"
        await pilot.press("shift+tab")
        assert app.focus_of["floor"] == "feed"
        assert app.pane().has_class("-active")


async def test_zoom_hides_the_rest():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("2", "z")
        await settle(pilot)
        shown = [p.pid for (w, _), p in app.panes.items() if w == "piece" and p.region.width]
        assert shown == ["tasks"] and app.pane().zoomed
        assert app.pane().region.width > 150
        await pilot.press("escape")
        await settle(pilot)
        assert not app.zoomed and len([p for (w, _), p in app.panes.items() if w == "piece" and p.region.width]) == 6


async def test_rows_arrive_and_flags_count():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        assert len(app.panes[("floor", "pieces")].rows) == 3
        assert app.flag_count("floor") == 1
        assert "!1" in app.query_one("#tabs").render().plain


async def test_help_and_palette():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("?")
        assert isinstance(app.screen, Overlay)
        await pilot.press("x")
        assert not isinstance(app.screen, Overlay)
        await pilot.press(":")
        assert isinstance(app.screen, Picker)
        await pilot.press(*"pane_zoom", "enter")
        await settle(pilot)
        assert not isinstance(app.screen, Picker) and app.zoomed


async def test_enter_and_double_click_select_and_piece_picker():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("tab", "j", "enter")
        assert app.ctx.piece == "judge_me"
        assert "judge_me" in app.query_one("#tabs").render().plain
        await pilot.press("p")
        assert isinstance(app.screen, Picker)
        await pilot.press(*"omni", "enter")
        await settle(pilot)
        assert app.ctx.piece == "omnisend"
        await pilot.press("3")
        await settle(pilot)
        pane = app.panes[("runs", "sandboxes")]
        await pilot.click(pane, offset=(4, 2), times=2)
        assert app.ctx.sandbox == "s1"


async def test_click_focuses_pane_and_tab_click_goes_to_window():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.click(app.panes[("floor", "feed")], offset=(5, 2))
        assert app.focus_of["floor"] == "feed"
        start, _, name = app.tab_spans[3]
        await pilot.click("#tabs", offset=(start + 1, 0))
        assert app.win == name == "review"


async def test_find_input_takes_letters_then_escape_clears():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("tab", "/")
        assert isinstance(app.focused, Input)
        await pilot.press(*"jud")
        assert app.win == "floor" and app.pane().term == "jud"
        await pilot.press("escape")
        assert app.pane().term == "" and not isinstance(app.focused, Input)


@pytest.mark.parametrize("key", ["t", "P", "u", "ctrl+x"])
async def test_actions_off_by_default(key):
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press(key)
        assert app.said == "actions are off: [actions] enabled = true in config.toml"


async def test_read_only_beats_config():
    app = make(actions={"enabled": True}, read_only=True)
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        assert not app.actions_on
        await pilot.press("P")
        assert "read-only" in app.said


def test_open_flags_window_and_piece():
    app = make(window="tick", piece="omnisend")
    assert app.win == "tick" and app.ctx.piece == "omnisend"
    with pytest.raises(ValueError, match="no window named 'nope'"):
        make(window="nope")


async def test_quit():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("q")
        await settle(pilot)
    assert app.return_code in (0, None)


async def test_every_default_window_reads_the_fake_factory(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    cfg = Config(
        factory=dict(FACTORY),
        keys=resolve_keys({}),
        windows=check_windows(tomllib.loads(WINDOWS_TOML)["window"], "test"),
        source={"budgets": {"keys": ["factory-storefront-build"]}},
        limits=tomllib.loads(CONFIG_TOML)["limits"],
        projects=tomllib.loads(CONFIG_TOML)["project"],
    )
    app = FsupApp(cfg)
    async with app.run_test(size=(184, 50)) as pilot:
        for n, win in enumerate(app.windows, 1):
            await pilot.press(str(n % 10))
            for _ in range(80):
                await pilot.pause(0.05)
                mine = [(k, f) for k, f in app.feeds.items() if k[0] == win["name"]]
                if all(k in app.polled and (f.rows or not f.source.stream) for k, f in mine):
                    break
            for pid in app.pane_order():
                feed, pane = app.feeds[(win["name"], pid)], app.panes[(win["name"], pid)]
                assert feed.error is None, (win["name"], pid, feed.error)
                assert feed.rows or feed.waiting or pid in ("raw", "actions"), (win["name"], pid)
                assert pane.body.render().plain.strip(), (win["name"], pid)
        assert app.flag_count("floor") >= 2
        await pilot.press("1", "tab", "enter")
        await pilot.pause(0.3)
        assert app.ctx.piece
    await app.runner.close()


async def test_split_picks_a_source_with_options_then_close():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("tab", "|")
        assert isinstance(app.screen, Picker)
        await pilot.press(*"prs")
        assert [m[0] for m in app.screen.matches][:1] == ["prs"]
        await pilot.press("tab", *"every=30 title=pulls", "enter")
        await settle(pilot)
        win = app.window("floor")
        assert win["layout"] == "stages:22 / ((pieces | prs):58 | (needs-you:28 / replies:44 / feed))"
        assert win["pane"]["prs"] == {"every": 30.0, "title": "pulls"}
        assert app.focus_of["floor"] == "prs" and app.feeds[("floor", "prs")].every == 30.0
        assert app.panes[("floor", "prs")].rows
        await pilot.press("-", *"sandboxes", "enter")
        await settle(pilot)
        assert win["layout"] == "stages:22 / ((pieces | (prs / sandboxes)):58 | (needs-you:28 / replies:44 / feed))"
        await pilot.press("x")
        await settle(pilot)
        assert win["layout"] == "stages:22 / ((pieces | prs):58 | (needs-you:28 / replies:44 / feed))" and ("floor", "sandboxes") not in app.feeds


@pytest.mark.parametrize(
    "text, want",
    [
        ("process", ["process", "processes", "process-log-of", "activity", "flow"]),
        ("PROCESS ", ["process", "processes", "process-log-of", "activity", "flow"]),
        ("proc", ["processes", "process", "process-log-of", "activity", "flow"]),
        ("run", ["activity", "trace"]),
        ("of the", ["activity", "flow"]),
        ("the process", ["activity", "flow"]),
        ("", ["activity", "flow", "processes", "process", "trace", "process-log-of"]),
        ("nope", []),
    ],
)
async def test_the_picker_puts_an_exact_name_first_then_a_name_that_starts_so(text, want):
    app, items = make(), [
        ("activity", "runs of the process"),
        ("flow", "steps of the process"),
        ("processes", "every row"),
        ("process", "why its state"),
        ("trace", "one run"),
        ("process-log-of", "lines"),
    ]
    async with app.run_test(size=(184, 50)) as pilot:
        app.push_screen(Picker("pick", items), lambda _: None)
        await pilot.pause()
        app.screen.finder.value = text
        await pilot.pause()
        assert [name for name, _ in app.screen.matches] == want
        assert app.screen.choice() == (want[0] if want else None)


async def test_bad_option_says_why():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("|", *"prs", "tab", *"nope=1", "enter")
        await settle(pilot)
        assert "option 'nope=1'" in app.said and "prs" not in app.window("floor")["layout"]


async def test_change_source_keeps_the_pane_name():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("3", "s", *"checks", "enter")
        await settle(pilot)
        assert app.window("runs")["pane"]["sandboxes"] == {"source": "checks"}
        assert app.feeds[("runs", "sandboxes")].source.name == "checks"


async def test_grow_and_shrink_keep_pane_state():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("tab")
        pane = app.pane()
        pane.move(2)
        width = pane.region.width
        await pilot.press(">", ">")
        await settle(pilot)
        assert app.window("floor")["layout"] == "stages:22 / (pieces:68 | (needs-you:28 / replies:44 / feed))"
        assert app.pane() is pane and pane.cursor == 2 and pane.region.width > width
        await pilot.press("<")
        assert "pieces:63" in app.window("floor")["layout"]


async def test_last_pane_and_last_window_stay():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("c", *"app", "enter")
        await settle(pilot)
        assert app.win == "win" and app.window()["layout"] == "app"
        await pilot.press("x")
        assert app.said == "the last pane in a window cannot close"
        await pilot.press(",")
        await pilot.press(*["backspace"] * 3, *"health", "enter")
        await settle(pilot)
        assert app.win == "health" and ("health", "app") in app.feeds and ("health", "app") in app.panes
        await pilot.press("&")
        await settle(pilot)
        assert app.win == "process" and all(w["name"] != "health" for w in app.windows) and not any(k[0] == "health" for k in app.feeds)


async def test_save_then_reload_and_a_bad_file_keeps_state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    init()
    cfg = load()
    app = FsupApp(cfg, sources={n: stub(n) for n in SOURCE_NAMES})
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("tab", "|", *"prs", "enter")
        await settle(pilot)
        await pilot.press("ctrl+s")
        assert app.said.startswith("saved 10 windows")
        saved = (config_dir() / "windows.toml").read_text()
        assert 'layout = "stages:22 / ((pieces | prs):58 | (needs-you:28 / replies:44 / feed))"' in saved
        (config_dir() / "windows.toml").write_text(saved.replace("(pieces | prs):58", "(pieces | prs | budgets):58"))
        await pilot.press("ctrl+r")
        await settle(pilot)
        assert app.said.startswith("reloaded config.toml and 10 windows")
        assert ("floor", "budgets") in app.feeds and app.panes[("floor", "budgets")].rows
        assert app.win == "floor" and app.focus_of["floor"] == "prs"
        (config_dir() / "windows.toml").write_text(saved.replace('layout = "budgets:26', 'layout = "budgets:26 |'))
        await pilot.press("ctrl+r")
        await settle(pilot)
        assert app.said.startswith("kept the old config:") and "window 'spend' layout" in app.said
        assert ("floor", "budgets") in app.feeds
        (config_dir() / "config.toml").write_text(CONFIG_TOML + 'quit = "Q"\n')
        (config_dir() / "windows.toml").write_text(saved)
        await pilot.press("ctrl+r")
        await settle(pilot)
        assert app.by_key.get("Q") == "quit" and "q" not in app.by_key


def test_help_columns_line_up_and_the_box_fits_the_text():
    box = help_overlay(resolve_keys({}), 184)
    lines = box.body.plain.splitlines()
    col = next(line for line in lines if "MOVE" in line).index("MOVE")
    two_columns = [line for line in lines if len(line) > col and not line.lstrip().startswith(("Mouse", "Keys"))]
    assert two_columns and all(line[col - 2 : col] == "  " for line in two_columns)
    assert box.box_width == max(map(len, lines)) + 6 <= 180
    assert help_overlay(resolve_keys({}), 120).box_width == 116


async def test_tabs_and_status_have_room_and_a_gap_between_sections():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        tabs, status, stage = (app.query_one(q).region for q in ("#tabs", "#status", "#stage"))
        assert (tabs.height, status.height) == (3, 3)
        assert status.y == tabs.bottom + 1 and stage.y == status.bottom + 1


def test_a_tail_event_marks_the_board_reads_old_and_due():
    app = make()
    app.tail_seen = "2026-12-19T00:00:00.000Z"
    feed = app.feeds[("floor", "feed")]
    feed.rows = [Row(cells={"time": "2026-12-18T23:59:59.000Z"})]
    assert not app.tail_moved(feed)
    feed.rows.insert(0, Row(cells={"time": "2026-12-19T00:00:01.250Z"}))
    assert app.tail_moved(feed) and not app.tail_moved(feed)
    now = time.time()
    board, read, pulls = ("vercel", "board", "tasks", "storefront/work"), ("vercel", "board", "read", "msg_1"), ("gh", "pr", "list")
    app.runner.cache = {k: Result("", "", 0, now) for k in (board, read, pulls)}
    app.polled = {key: now for key in app.feeds}
    app.board_moved()
    assert (app.runner.cache[board].at, app.runner.cache[read].at, app.runner.cache[pulls].at) == (0.0, 0.0, now)
    due = {key for key in app.feeds if key not in app.polled}
    assert due == {(w, p) for (w, p), f in app.feeds.items() if f.source.name in ("tasks", "pieces", "stages", "replies")} and ("floor", "needs-you") in due


async def test_a_new_board_event_rereads_the_board_panes_at_once(fake, tmp_path, monkeypatch):
    app = FsupApp(sample_config(), runner=Runner(backoff=0.2), window="floor")

    def reads():
        return sum(a[:3] == ["vercel", "board", "tasks"] for a in fake.argvs())

    async with app.run_test(size=(184, 50)) as pilot:
        for _ in range(200):
            await pilot.pause(0.05)
            if app.feeds[("floor", "feed")].rows and ("floor", "pieces") in app.polled and not app.busy:
                break
        before = reads()
        lines = recorded("board_tail.jsonl").splitlines()
        event = {**json.loads(lines[-1]), "cursor": "c9.new", "createdAt": "2999-01-01T00:00:00.000Z"}
        over = tmp_path / "over"
        over.mkdir()
        (over / "board_tail.jsonl").write_text("\n".join([*lines, json.dumps(event)]) + "\n")
        monkeypatch.setenv("FSUP_FAKE_OVERRIDE", str(over))
        for _ in range(120):
            await pilot.pause(0.05)
            if reads() > before:
                break
        assert before and reads() > before
    await app.runner.close()


async def test_i_copies_the_id_of_the_row(monkeypatch):
    got = []
    monkeypatch.setattr("fsup.clipboard.copy", lambda text, app=None: got.append(text) or "test")
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        await pilot.press("tab", "j", "i")
        assert got == ["judge_me"] and app.said == "copied piece judge_me (test)"


async def test_a_window_with_only_yellow_flags_counts_in_yellow():
    app = make()
    async with app.run_test(size=(184, 50)) as pilot:
        await settle(pilot)
        assert (app.flag_count("floor"), app.flag_level("floor")) == (1, "bad")
        for feed in app.feeds.values():
            for row in feed.rows:
                row.flag = "warn" if row.flag else None
        for key in app.feeds:
            app.paint(key)
        app.paint_frame()
        assert (app.flag_count("floor"), app.flag_level("floor")) == (1, "warn")
        assert app.panes[("floor", "pieces")].worst == "warn"
        spans = [s for s in app.query_one("#tabs").render().spans if "!1" == app.query_one("#tabs").render().plain[s.start : s.end].strip()]
        assert spans and "rgb(249,226,175)" in str(spans[0].style)


def tab_count(app, name):
    line = app.tabs_line(184)
    start, end = next(s[:2] for s in app.tab_spans if s[2] == name)
    return next(((line.plain[s.start : s.end].strip(), s.style) for s in line.spans if start < s.start < end), None)


def agents_app(*projects):
    cfg = sample_config()
    cfg.projects = [p for p in cfg.projects if p["name"] in projects]
    cfg.limits, cfg.flows = {}, {}
    return FsupApp(cfg)


@pytest.mark.parametrize("project, process, color", [("helpers", "helpers/nightly_clean", "red"), ("shop", "shop/search", "yellow")])
async def test_the_agents_tab_counts_a_failed_process_in_red_and_a_late_one_in_yellow_once(fake, project, process, color):
    app = agents_app(project)
    listed, why, calls = (app.feeds[("agents", name)] for name in ("processes", "process", "activity"))
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: listed.rows)
        assert app.win == "floor" and tab_count(app, "agents") == ("!1", f"bold {P[color]}")
        await pilot.press("9")
        assert await wait(app, pilot, lambda: why.waiting and calls.waiting)
        assert app.pane().pid == "processes" and app.pane().cursor == 0 and app.ctx.process is None
        assert all(app.panes[("agents", name)].body.render().plain.endswith("\npick a process") for name in ("process", "activity"))
        await enter_on(app, pilot, "processes", ("process", process))
        assert await wait(app, pilot, lambda: why.rows and calls.rows)
        assert app.panes[("agents", "process")].flags == 1 and tab_count(app, "agents") == ("!1", f"bold {P[color]}")
    await app.runner.close()


async def test_a_process_pane_left_behind_keeps_no_old_flag_on_the_tab(fake, override):  # noqa: F811
    app = agents_app("helpers")
    listed, why = (app.feeds[("agents", name)] for name in ("processes", "process"))
    async with app.run_test(size=(184, 50)) as pilot:
        await pilot.press("9")
        assert await wait(app, pilot, lambda: listed.rows)
        await enter_on(app, pilot, "processes", ("process", "helpers/nightly_clean"))
        assert await wait(app, pilot, lambda: why.rows and not app.busy)
        await pilot.press("1")
        override("cron_calls_3d.json", recorded("cron_calls_3d.json").replace('"503"', '"200"'))
        app.runner.cache.clear()
        await app.poll(("agents", "processes"))
        assert [r.flag for r in listed.rows] == [None] * 4 and any(r.flag for r in why.rows)
        assert tab_count(app, "agents") is None
    await app.runner.close()


def test_a_narrow_tabs_line_drops_what_is_not_selected_then_the_run():
    app = make()
    app.ctx = Context(piece="attentive", sandbox="syn-running-otter-AAAAAA", process="helpers/nightly_clean")
    assert app.tabs_line(196).plain.endswith("piece attentive   run syn-running-otter-AAAAAA   pull -   proc helpers/nightly_clean ")
    assert app.tabs_line(184).plain.endswith("piece attentive   run syn-running-otter-AAAAAA   proc helpers/nightly_clean ")
    app.ctx.pr = "346"
    assert app.tabs_line(166).plain.endswith("piece attentive   pull #346   proc helpers/nightly_clean ")
    assert {app.tabs_line(width).cell_len for width in (184, 166, 162)} == {184, 166, 162}
