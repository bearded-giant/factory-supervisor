import tomllib
from dataclasses import replace

import pytest
from rich.text import Text
from test_app import tab_count
from test_selection import enter_on, wait
from test_sources_flow import FAULTS, READ
from test_sources_process import home  # noqa: F401  pylint: disable=unused-import
from test_sources_processes import HELPERS, JUDGE, SHOP, config, with_agent

from fsup import cli
from fsup.app import FsupApp
from fsup.config import CONFIG_TOML, PINNED, ConfigError, check_windows, config_dir, load, windows_toml
from fsup.keys import resolve_keys
from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources import registry
from fsup.sources.base import Source
from fsup.theme import P

GUARD_TOML = """
[[window]]
name = "agents"
layout = "processes / process"

[[window]]
name = "guard"
layout = "process / (flow | units)"

[window.pane.process]
process = "shop/guard"

[window.pane.flow]
process = "shop/guard"
title = "faults of {process}"

[window.pane.units]
process = "shop/guard"
"""
PINS = ("process", "flow", "units")


def guard_app(ran=None):
    cfg = config(SHOP, HELPERS)
    cfg.flows = {"faults": {**FAULTS, "read": f"sh -c 'echo ran >> {ran}; {READ}'" if ran else READ}}
    cfg.keys, cfg.windows = resolve_keys({}), check_windows(tomllib.loads(GUARD_TOML)["window"], "test")
    return FsupApp(cfg)


def held(app):
    rows = {name: app.feeds[("guard", name)].rows for name in PINS}
    return [rows["process"][0].cells["value"], rows["flow"][0].key, rows["units"][0].cells["id"]]


async def test_pinned_panes_hold_their_process_whatever_is_selected(fake, tmp_path):
    ran = tmp_path / "ran"
    app = guard_app(ran)
    want = ["shop/guard", ("unit", "faults:41"), "41"]
    async with app.run_test(size=(184, 50)) as pilot:
        # hidden, with nothing selected: read as the list is, and flagged on its own tab
        assert await wait(app, pilot, lambda: len(app.polled) == len(app.feeds) and not app.busy)
        assert app.win == "agents" and app.ctx.process is None and held(app) == want
        assert not any(app.feeds[("guard", name)].waiting for name in PINS) and app.feeds[("agents", "process")].waiting == "pick a process"
        assert tab_count(app, "guard") == ("!1", f"bold {P['red']}")
        first = fake.argvs()
        assert len(first) == len({tuple(a) for a in first}) == 5 and ran.read_text() == "ran\n"

        polled, rows = dict(app.polled), {name: app.feeds[("guard", name)].rows for name in PINS}
        for result in app.runner.cache.values():
            result.at -= 30
        await enter_on(app, pilot, "processes", ("process", "shop/sync"))
        follower = app.feeds[("agents", "process")]
        assert await wait(app, pilot, lambda: follower.rows and not app.busy)
        assert follower.rows[0].cells["value"] == "shop/sync" and held(app) == want
        assert all(app.polled[("guard", name)] == polled[("guard", name)] and app.feeds[("guard", name)].rows is rows[name] for name in PINS)
        assert fake.argvs() == first

        await pilot.press("2")
        titles = [str(app.panes[("guard", name)].border_title) for name in PINS]
        assert ["process · guard" in titles[0], "faults of shop/guard" in titles[1], "units · guard" in titles[2]] == [True] * 3
        assert not any("▸" in app.panes[("guard", name)].text.plain for name in PINS)
        app.ctx = replace(app.ctx, unit="faults:39")
        app.paint(("guard", "units"))
        assert [line.plain.split()[1] for line in app.panes[("guard", "units")].lines() if line.plain.startswith("▸")] == ["39"]
        assert [app.panes[("guard", name)].flags for name in PINS] == [1, 1, 1] and app.flag_count("guard") == 1
    await app.runner.close()


async def test_a_pinned_pane_without_that_process_or_its_flow_says_so(fake):
    cfg = config(SHOP)
    for name in PINNED:
        feed = Feed(registry()[name], {"process": "shop/gone"}, Runner(), cfg)
        await feed.refresh(Context(process="shop/guard"), force=True)
        said = "no flow for shop/gone" if name in ("flow", "units") else "no process shop/gone"
        assert [r.cells for r in feed.rows] == [{"line": said}] and feed.waiting is None


async def test_a_pinned_activity_still_marks_the_selected_run(fake):
    feed = Feed(registry()["activity"], {"process": "shop/judge"}, Runner(), config(with_agent(SHOP, JUDGE)))
    ctx = Context(process="shop/guard", run="wrun_syn181")
    await feed.refresh(ctx, force=True)
    text = feed.source.render(feed.rows, {}, ctx, 100).plain.split("\n")
    assert [line.split()[-1] for line in text if line.startswith("▸")] == ["wrun_syn181"] and feed.source.follows == ()


async def test_a_render_that_reads_the_process_reads_the_pinned_one(cfg):
    drawn = Source("lanes", "", [["echo", "{process}"]], None, lambda *_: [], lambda rows, opts, ctx, width: Text(ctx.process), follows=("process",))
    feed = Feed(drawn, {"process": "shop/guard"}, Runner(), cfg)
    await feed.refresh(Context(process="shop/sync"), force=True)
    assert feed.source.render([], {}, Context(process="shop/sync"), 80).plain == "shop/guard" and feed.argvs == [["echo", "shop/guard"]]


async def test_enter_on_a_run_of_a_pinned_pane_selects_its_process_too(fake):
    cfg = config(with_agent(SHOP, JUDGE), HELPERS)
    pane = {"activity": {"process": "shop/judge"}}
    cfg.keys, cfg.windows = resolve_keys({}), check_windows([{"name": "judge", "layout": "processes / (activity | trace)", "pane": pane}], "test")
    app = FsupApp(cfg)
    async with app.run_test(size=(184, 50)) as pilot:
        runs, trace = (app.feeds[("judge", name)] for name in ("activity", "trace"))
        assert await wait(app, pilot, lambda: runs.rows and trace.waiting and not app.busy)
        assert {tuple(r.links.items()) for r in runs.rows} == {(("process", "shop/judge"),)}
        app.ctx.unit = "faults:41"
        await enter_on(app, pilot, "activity", ("run", "wrun_syn041"))
        assert (app.ctx.process, app.ctx.run, app.ctx.unit, app.said) == ("shop/judge", "wrun_syn041", None, "selected run wrun_syn041")
        assert await wait(app, pilot, lambda: trace.rows and not app.busy)
        assert trace.rows[0].key == ("run", "wrun_syn041") and trace.rows[0].cells["agent"] == "judge"

        app.ctx.unit = "faults:41"
        await enter_on(app, pilot, "activity", ("run", "wrun_syn181"))
        assert (app.ctx.process, app.ctx.run, app.ctx.unit) == ("shop/judge", "wrun_syn181", "faults:41")
        await enter_on(app, pilot, "processes", ("process", "helpers/judge"))
        assert (app.ctx.process, app.ctx.run, app.ctx.unit) == ("helpers/judge", None, None)
        assert await wait(app, pilot, lambda: trace.waiting == "pick a run" and not app.busy)
        await enter_on(app, pilot, "activity", ("run", "wrun_syn041"))
        assert (app.ctx.process, app.ctx.run) == ("shop/judge", "wrun_syn041")
        assert await wait(app, pilot, lambda: trace.rows and not app.busy)
    await app.runner.close()


@pytest.mark.parametrize("name", ["units", "flow"])
async def test_enter_on_a_unit_of_a_pinned_pane_selects_its_process_too(fake, name):
    app = guard_app()
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: len(app.polled) == len(app.feeds) and not app.busy)
        await enter_on(app, pilot, "processes", ("process", "shop/sync"))
        app.ctx.run = "wrun_syn041"
        await pilot.press("2")
        await enter_on(app, pilot, name, ("unit", "faults:41" if name == "flow" else "faults:40"))
        assert (app.ctx.process, app.ctx.unit, app.ctx.run) == ("shop/guard", "faults:41" if name == "flow" else "faults:40", None)
        assert app.tabs_line(184).plain.endswith("proc shop/guard ")
    await app.runner.close()


def test_only_what_follows_the_process_alone_can_be_pinned():
    assert set(PINNED) == {name for name, source in registry().items() if source.follows == ("process",)}


@pytest.mark.parametrize(
    "source, process, said",
    [
        ("trace", '"shop/guard"', "source 'trace' takes no process; process, activity, flow, units do"),
        ("unit", '"shop/guard"', "source 'unit' takes no process; process, activity, flow, units do"),
        ("processes", '"shop/guard"', "source 'processes' takes no process; process, activity, flow, units do"),
        ("process", '"guard"', "process 'guard' must be \"<group>/<name>\""),
        ("process", '"/guard"', "process '/guard' must be \"<group>/<name>\""),
        ("process", '"shop/"', "process 'shop/' must be \"<group>/<name>\""),
        ("process", '""', "process '' must be \"<group>/<name>\""),
        ("process", "1", 'process 1 must be "<group>/<name>"'),
    ],
)
def test_a_pin_of_another_shape_or_on_another_source_is_refused(tmp_path, source, process, said):
    windows = f'[[window]]\nname = "own"\nlayout = "mine"\n[window.pane.mine]\nsource = "{source}"\nprocess = {process}\n'
    with pytest.raises(ConfigError) as e:
        check_windows(tomllib.loads(windows)["window"], "test")
    assert str(e.value) == f"test: window 'own' pane 'mine': {said}"
    path = tmp_path / "config.toml"
    path.write_text(CONFIG_TOML + f"\n[source.{source}]\nprocess = {process}\n")
    with pytest.raises(ConfigError) as e:
        load(path)
    assert str(e.value) == f"{path}: [source.{source}]: {said}"


async def test_saving_the_windows_keeps_the_pin_and_adds_no_title(home, fake):  # noqa: F811
    path = config_dir() / "windows.toml"
    path.write_text(GUARD_TOML)
    windows = tomllib.loads(GUARD_TOML)["window"]
    app = FsupApp(load(), poll=False)
    async with app.run_test(size=(184, 50)) as pilot:
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.said.startswith("saved 2 windows")
    assert tomllib.loads(path.read_text())["window"] == windows and load().windows == windows
    assert windows_toml(windows).count('process = "shop/guard"') == 3


async def pick_source(pilot, key, source, options=None):
    await pilot.press(key)
    await pilot.pause()
    picker = pilot.app.screen
    prefill = picker.extra.value
    picker.finder.value = source
    if options is not None:
        picker.extra.value = options
    await pilot.pause()
    await pilot.press("enter")
    await pilot.pause()
    return prefill


async def test_a_split_takes_a_pin(fake):
    app = guard_app()
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: len(app.polled) == len(app.feeds) and not app.busy)
        assert await pick_source(pilot, "|", "activity", "process=shop/guard") == ""
        assert app.said == "new pane activity" and app.window()["pane"]["activity"] == {"process": "shop/guard"}
        feed = app.feeds[("agents", "activity")]
        assert await wait(app, pilot, lambda: feed.rows and not app.busy)
        assert len(feed.rows) == 31 and app.ctx.process is None and "activity · guard" in str(app.pane().border_title)
    await app.runner.close()


async def test_a_pinned_pane_changes_its_source_and_keeps_no_default_title(home, fake):  # noqa: F811
    (config_dir() / "windows.toml").write_text(GUARD_TOML)
    app = FsupApp(load())
    async with app.run_test(size=(184, 50)) as pilot:
        await pilot.press("2")
        assert await wait(app, pilot, lambda: app.feeds[("guard", "process")].rows and not app.busy)
        assert await pick_source(pilot, "s", "activity") == "process=shop/guard"
        assert app.window()["pane"]["process"] == {"source": "activity", "process": "shop/guard"}
        assert "activity · guard" in str(app.pane().border_title)
        assert await pick_source(pilot, "s", "budgets") == "process=shop/guard"
        assert await wait(app, pilot, lambda: app.feeds[("guard", "process")].rows and not app.busy)
        assert "guard" not in str(app.pane().border_title)
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert await pick_source(pilot, "s", "process", "process=guard") == "process=shop/guard"
        assert await wait(app, pilot, lambda: app.feeds[("guard", "process")].rows and not app.busy)
        assert app.pane().text.plain == "no process guard"
        path = config_dir() / "windows.toml"
        saved = path.read_text()
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.said == "could not save: windows.toml: window 'guard' pane 'process': process 'guard' must be \"<group>/<name>\""
        assert path.read_text() == saved and load().windows[1]["pane"]["process"] == {"source": "budgets"}
    await app.runner.close()


async def test_a_save_the_next_start_would_refuse_keeps_the_file(home, fake):  # noqa: F811
    path = config_dir() / "windows.toml"
    path.write_text(GUARD_TOML)
    app = FsupApp(load(), poll=False)
    async with app.run_test(size=(184, 50)) as pilot:
        await pick_source(pilot, "|", "cmd", "")
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.said == """could not save: windows.toml: window 'agents' pane 'cmd': a cmd pane needs run = "...\""""
        assert path.read_text() == GUARD_TOML and list(path.parent.glob("*.tmp")) == []
        assert app.pane_order() == ["processes", "cmd", "process"]
        await pick_source(pilot, "s", "cmd", "'run=echo hello'")
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert app.said.startswith("saved 2 windows")
    assert load().windows[0]["pane"] == {"cmd": {"run": "echo hello"}}


def test_the_cli_takes_the_pin_as_an_option(home, capsys):  # noqa: F811
    assert cli.main(["pane", "process", "-o", "process=shop/guard"]) == 0
    by_option = capsys.readouterr().out
    assert by_option.split("\n")[1].split() == ["process", "shop/guard"]
    assert cli.main(["pane", "process", "-o", "process=shop/guard", "--process", "shop/sync"]) == 0
    assert capsys.readouterr().out.split("\n")[1].split() == ["process", "shop/guard"]
