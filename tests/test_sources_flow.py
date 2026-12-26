import json
from datetime import datetime, timedelta, timezone

import pytest
from conftest import RECORDED, recorded
from test_selection import enter_on, wait
from test_sources_process import blocks, fields
from test_sources_processes import HELPER, HELPERS, JUDGE, SHOP, cells, config, tick, with_agent

from fsup import cli
from fsup.app import FsupApp
from fsup.config import config_dir, init
from fsup.keys import resolve_keys
from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources import registry
from fsup.theme import P

READ = f"cat {RECORDED / 'flow_faults.json'}"
FAULTS = {
    "process": "shop/guard",
    "unit": "fault",
    "read": READ,
    "rows": "body.faults",
    "id": "id",
    "step": "status",
    "steps": ["new", "sent", "held", "packing"],
    "needs": ["held"],
    "done": ["sent"],
    "show": ["class", "boxes", "rule"],
    "task": "task_id",
    "pr": "pr",
    "marks": "body.guard",
}


def flowing(*projects, ticks=(), **changes):
    cfg = config(*(projects or (SHOP,)), ticks=ticks)
    cfg.flows = {"faults": {**FAULTS, **changes}}
    return cfg


async def read(name, cfg, **ctx):
    feed = Feed(registry()[name], {}, Runner(), cfg)
    await feed.refresh(Context(**ctx), force=True)
    return feed


def shown(name, feed, **ctx):
    return registry()[name].render(feed.rows, {}, Context(**ctx), 100)


@pytest.fixture
def answer(tmp_path):
    def write(change=None, text=None):
        data = json.loads(recorded("flow_faults.json"))
        data = change(data) if change else data
        path = tmp_path / "answer.json"
        path.write_text(json.dumps(data) if text is None else text)
        return f"cat {path}"

    return write


def ago(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def marking(**marks):
    def change(data):
        data["body"]["guard"][0].update(marks)
        data["body"]["faults"] = [f for f in data["body"]["faults"] if f["status"] != "held"]
        return data

    return change


async def test_flow_puts_each_unit_in_its_step(fake, answer):
    feed = await read("flow", flowing(), process="shop/guard")
    lines = shown("flow", feed, process="shop/guard", unit="faults:42").split("\n")
    assert lines[0].plain.split() == ["NEW", "2", "HELD", "1", "PACKING", "0", "SENT", "2", "OTHER", "1"]
    assert [line.plain.split() for line in lines[1:]] == [["39", "late", "41", "wet", "38", "torn", "40", "torn"], ["▸", "42", "late", "43", "wet"]]
    held = lines[0].plain.index("HELD")
    assert lines[1].plain.index("41") == held and lines[1].plain.index("40") == lines[0].plain.index("OTHER")
    colors = {lines[0].plain[s.start : s.end].split()[0]: s.style for s in lines[0].spans}
    assert colors["HELD"] == f"bold {P['red']}" and colors["SENT"] == f"bold {P['dim']}"
    assert [next(s.style for s in lines[1].spans if s.start <= lines[1].plain.index(n) < s.end) for n in ("41", "38")] == [f"bold {P['red']}", P["dim"]]
    assert [(r.key, r.flag, r.flag_key) for r in feed.rows] == [
        (("unit", "faults:41"), "bad", "process:shop/guard"),
        (("unit", "faults:42"), None, "process:shop/guard"),
    ]
    assert feed.rows[1].picks == [("new", "42", ("unit", "faults:42")), ("sent", "43", ("unit", "faults:43"))]
    listed = await read("flow", flowing(read=answer(lambda data: body(faults=data["body"]["faults"][:2])(data))), process="shop/guard")
    assert shown("flow", listed).split("\n")[0].plain.split() == ["NEW", "1", "HELD", "0", "PACKING", "0", "SENT", "1"]


async def test_units_lead_with_what_waits_and_end_with_what_is_done(fake):
    feed = await read("units", flowing(), process="shop/guard")
    assert [(r.cells["id"], r.cells["step"], r.flag) for r in feed.rows] == [
        ("41", "held", "bad"),
        ("39", "new", None),
        ("42", "new", None),
        ("40", "lost", None),
        ("38", "sent", None),
        ("43", "sent", None),
    ]
    assert {r.flag_key for r in feed.rows} == {"process:shop/guard"} and {r.command for r in feed.rows} == {READ}
    lines = shown("units", feed, unit="faults:40").split("\n")
    assert lines[0].plain.split() == ["ID", "STEP", "CLASS", "BOXES", "RULE", "TASK", "PR"] and len(lines) == 7
    assert lines[1].plain.split() == ["!", "41", "held", "wet", "3", "C4:", "a", "wet", "pallet", "-", "-"]
    assert lines[2].plain.rstrip().endswith("msg_syn-fault-39  #346") and lines[4].plain.startswith("▸ 40")
    assert {s.style for s in lines[5].spans if lines[5].plain[s.start : s.end].strip()} == {P["dim"]}
    bare = await read("units", flowing(task="gone", show=[]), process="shop/guard")
    assert shown("units", bare).split("\n")[0].plain.split() == ["ID", "STEP", "PR"]


async def test_unit_shows_every_field(fake):
    feed = await read("unit", flowing(), unit="faults:41")
    assert [(r.cells["field"], r.cells["value"]) for r in feed.rows] == [
        ("id", "41"),
        ("status", "held"),
        ("class", "wet"),
        ("boxes", "3"),
        ("rule", "C4: a wet pallet"),
        ("task_id", "-"),
        ("pr", "-"),
        ("seen_at", "2026-12-26T19:40:00Z"),
        ("vans", '["blue","green"]'),
        ("stop", '{"dock":4}'),
    ]
    assert [r.cells["field"] for r in feed.rows if r.flag] == ["status"] and {r.key for r in feed.rows} == {("unit", "faults:41")}
    assert len(shown("unit", feed).split("\n")) == 11
    for unit in ("faults:99", "orders:41", "41"):
        assert shown("unit", await read("unit", flowing(), unit=unit)).plain == f"no unit {unit}"


async def test_a_process_without_a_flow_and_a_flow_without_a_unit_are_one_line(fake, answer):
    empty = answer(lambda data: {"body": {"faults": [], "guard": []}})
    for name in ("flow", "units"):
        assert shown(name, await read(name, flowing(), process="shop/sync")).plain == "no flow for shop/sync"
        assert shown(name, await read(name, flowing(read=empty), process="shop/guard")).plain == "no fault in flow faults"
        assert (await read(name, flowing())).waiting == "pick a process"
    assert (await read("unit", flowing())).waiting == "pick a unit"


async def test_a_step_can_be_named_line(fake, answer):
    said = answer(lambda data: {"body": {"faults": [{"id": 1, "status": "line"}], "guard": []}})
    feed = await read("flow", flowing(read=said, steps=["line"], needs=[], done=[]), process="shop/guard")
    assert shown("flow", feed).plain.split() == ["LINE", "1", "1"]


def without(key):
    def change(data):
        del data["body"]["faults"][2][key]
        return data

    return change


def body(**changes):
    return lambda data: {"body": {**data["body"], **changes}}


@pytest.mark.parametrize(
    "change, options, said",
    [
        (lambda data: data["body"]["faults"], {}, "the answer is a list, not an object"),
        (None, {"rows": "body.gone"}, "rows 'body.gone' is not in the answer"),
        (None, {"rows": "body.faults.id"}, "rows 'body.faults.id' is not in the answer"),
        (None, {"rows": "body"}, "rows 'body' is an object, not a list"),
        (body(faults=None), {}, "rows 'body.faults' is null, not a list"),
        (body(faults=[{"id": 1, "status": "new"}, "two"]), {}, "rows 'body.faults': row 2 is a string, not an object"),
        (without("id"), {}, "rows 'body.faults': row 3 has no id 'id'"),
        (without("status"), {}, "rows 'body.faults': row 3 has no step 'status'"),
        (None, {"marks": "body.gone"}, "marks 'body.gone' is not in the answer"),
        (body(guard=True), {}, "marks 'body.guard' is a boolean, not an object"),
        (body(guard=[1]), {}, "marks 'body.guard' is a list without an object"),
        (None, {"last": "gone"}, "last 'gone' is not one of the marks"),
        (None, {"last": "reading"}, "last 'reading' is true, not a time"),
        (body(guard={"at": "soon"}), {"last": "at"}, "last 'at' is soon, not a time"),
        (body(guard={"at": "0001-01-01T00:00:00Z"}), {"last": "at"}, "last 'at' is 0001-01-01T00:00:00Z, not a time"),
        (body(guard={"at": float("inf")}), {"last": "at"}, "last 'at' is Infinity, not a time"),
    ],
)
async def test_an_answer_of_another_shape_says_which(fake, answer, change, options, said):
    cfg = flowing(read=answer(change), **options)
    for name, ctx in (("flow", {"process": "shop/guard"}), ("units", {"process": "shop/guard"}), ("unit", {"unit": "faults:41"})):
        assert (await read(name, cfg, **ctx)).stale() == f"failed: parse: {said}"
    feed = await read("process", cfg, process="shop/guard")
    assert feed.error is None and blocks(feed)["flow"][:2] == ("no signal", f"read failed: parse: {said}")


async def test_no_json_and_no_command(fake, answer):
    broken = await read("flow", flowing(read=answer(text="Oops")), process="shop/guard")
    assert broken.stale().startswith("failed: parse: not JSON: Expecting value")
    gone = await read("flow", flowing(read="no-such-command --json"), process="shop/guard")
    assert gone.stale() == "failed: no-such-command: No such file or directory"


async def test_a_unit_that_waits_fails_its_process_and_no_other(fake):
    names = ("state", "result", "waits")
    plain, more = cells(await read("processes", config(SHOP, HELPERS)), *names), await read("processes", flowing(SHOP, HELPERS))
    got = cells(more, *names)
    assert got.pop(("shop", "guard")) == ("failed", "1 held", "1 held") and plain.pop(("shop", "guard"))[0] == "ok" and got == plain
    row = next(r for r in more.rows if r.cells["name"] == "guard")
    assert (row.flag, row.flag_key) == ("bad", "process:shop/guard") and more.rows[0] is row
    assert row.command.split("\n")[-1] == READ


async def test_the_process_pane_shows_the_flow_and_its_marks(fake):
    feed = await read("process", flowing(last="read_through"), process="shop/guard")
    assert fields(feed)["why"] == "1 held in its flow" and blocks(feed)["flow"] == ("bad", "1 held", READ)
    at = next(i for i, r in enumerate(feed.rows) if r.cells["field"] == "flow")
    assert [(r.cells["field"], r.cells["value"]) for r in feed.rows[at + 1 :]] == [
        ("mark", "read_through: 2026-12-26T20:25:00Z"),
        ("mark", "reading: true"),
        ("mark", "looked_at: -"),
        ("command", READ),
    ]
    assert len(shown("process", feed).split("\n")) == len(feed.rows) + 1


async def test_a_failed_flow_read_leaves_the_other_signals(fake):
    cfg = flowing(SHOP, HELPERS, read="cat /no/such/file")
    plain, more = await read("processes", config(SHOP, HELPERS)), await read("processes", cfg)
    names = ("state", "result")
    assert more.error is None and cells(more, *names) == cells(plain, *names)
    assert cells(more, "waits")[("shop", "guard")] == ("no signal: flow",)
    got = blocks(await read("process", cfg, process="shop/guard"))
    assert got["flow"] == ("no signal", "read failed: cat: /no/such/file: No such file or directory", "cat /no/such/file")
    assert got["calls"][0] == got["monitor"][0] == "good"


@pytest.mark.parametrize("form", [lambda s: ago(s), lambda s: int(datetime.now().timestamp() - s), lambda s: int((datetime.now().timestamp() - s) * 1000)])
async def test_the_last_mark_drives_late(fake, answer, form):
    project = with_agent(SHOP, {"name": "judge", "health": JUDGE["health"], "every": 60, "monitor": "shop-gone"})
    options = {"process": "shop/judge", "last": "read_through"}
    late = await read("processes", flowing(project, read=answer(marking(read_through=form(900))), **options))
    assert cells(late, "state", "last", "waits")[("shop", "judge")] == ("late", "15m", "no run for 15m, every 1m")
    fresh = flowing(project, read=answer(marking(read_through=form(70))), **options)
    assert cells(await read("processes", fresh), "state", "last", "waits")[("shop", "judge")] == ("ok", "1m", "")
    assert fields(await read("process", fresh, process="shop/judge"))["why"] == "last mark 1m ago"
    never = await read("processes", flowing(project, read=answer(marking(read_through=None)), **options))
    assert cells(never, "state", "last")[("shop", "judge")] == ("idle", "")


async def test_a_flow_that_answers_when_nothing_else_does(fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--json")
    feed = await read("processes", flowing(with_agent(SHOP, {"name": "judge"}), process="shop/judge"))
    assert feed.error is None and cells(feed, "state", "waits")[("shop", "judge")] == ("failed", "1 held")


async def test_a_flow_on_a_tick(fake):
    cfg = flowing(ticks=[tick("reader")], process="shop/reader")
    cfg.projects = []
    assert cells(await read("processes", cfg), "state", "waits") == {("shop", "reader"): ("failed", "1 held")}


async def test_every_pane_shares_one_read(fake, tmp_path):
    ran = tmp_path / "ran"
    cfg = flowing(with_agent(SHOP, HELPER), read=f"sh -c 'echo ran >> {ran}; {READ}'")
    cfg.keys, cfg.windows = resolve_keys({}), [{"name": "process", "layout": "(processes | process) / (flow | units | unit)"}]
    app = FsupApp(cfg)
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: len(app.polled) == 5 and not app.busy)
        assert [app.feeds[("process", name)].waiting for name in ("flow", "units", "unit")] == ["pick a process", "pick a process", "pick a unit"]
        await enter_on(app, pilot, "processes", ("process", "shop/guard"))
        assert await wait(app, pilot, lambda: app.feeds[("process", "units")].rows and app.feeds[("process", "flow")].rows and not app.busy)
        assert ran.read_text() == "ran\n" and [app.panes[("process", name)].flags for name in ("flow", "units", "processes")] == [1, 1, 2]
        assert app.flag_count("process") == 2
    await app.runner.close()


FLOW_TOML = "[flow.faults]\n" + "".join(f"{key} = {json.dumps(value)}\n" for key, value in FAULTS.items()) + "\n"


@pytest.fixture
def home(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    init()
    path = config_dir() / "config.toml"
    whole = path.read_text()

    def write(old="", new=""):
        assert old in FLOW_TOML
        path.write_text(whole.replace("[keys]\n", FLOW_TOML.replace(old, new) + "[keys]\n"))

    write()
    return write


def test_units_as_json(home, capsys):
    assert cli.main(["pane", "units", "--process", "shop/guard", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 6 and rows[1] == {
        "cells": {
            "id": "39",
            "step": "new",
            "kind": "step",
            "show": {"class": "late", "boxes": 4, "rule": "A1: two late vans"},
            "task": "msg_syn-fault-39",
            "pr": 346,
        },
        "key": ["unit", "faults:39"],
        "flag": None,
        "flag_key": "process:shop/guard",
        "url": None,
    }
    assert cli.main(["pane", "unit", "--unit", "faults:41"]) == 0
    assert "status   held\n" in capsys.readouterr().out


def test_doctor_checks_each_flow(home, capsys, monkeypatch):
    assert cli.main(["doctor"]) in (0, 1)
    assert "ok    flows     every [flow] names a process and its read answers" in capsys.readouterr().out
    home('"shop/guard"', '"shop/gard"')
    assert cli.main(["doctor"]) == 1
    assert "FAIL  flows     faults: no cron, agent or tick shop/gard\n" in capsys.readouterr().out
    monkeypatch.setenv("FSUP_FAKE_FAIL", "crons list")
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "FAIL  projects" in out and "ok    flows" in out
    monkeypatch.delenv("FSUP_FAKE_FAIL")
    home('"body.faults"', '"body.gone"')
    assert cli.main(["doctor"]) == 1
    assert "FAIL  flows     faults: parse: rows 'body.gone' is not in the answer\n" in capsys.readouterr().out
