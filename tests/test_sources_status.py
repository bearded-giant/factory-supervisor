import json

from conftest import FACTORY, recorded

from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources.base import argvs
from fsup.sources.status import SOURCES

STATUS = SOURCES["status"]
RUN = ["factory:status", "--json", "--no-fetch", "--board", "factory", "--scope", "acme", "--repo", "acme/storefront"]


def parse(data=None):
    text = json.dumps(data) if data is not None else recorded("factory_status.json")
    return STATUS.parse([text], Context(), {}, None)


def test_argv_runs_the_script_in_the_checkout_with_the_factory_names(monkeypatch):
    monkeypatch.setenv("HOME", "/home/me")
    assert argvs(STATUS, {"checkout": "/src/storefront"}, Context(), FACTORY) == [["pnpm", "--silent", "--dir", "/src/storefront", *RUN]]
    got = argvs(STATUS, {"checkout": "~/src/storefront", "channel": "storefront/work"}, Context(), FACTORY)
    assert got == [["pnpm", "--silent", "--dir", "/home/me/src/storefront", *RUN, "--channel", "storefront/work"]]
    assert argvs(STATUS, {}, Context(), FACTORY) == "no value for {checkout}"


def test_verdict_row_then_one_row_a_piece_then_next():
    data = json.loads(recorded("factory_status.json"))
    rows = parse()
    assert rows[0].key is None and rows[0].cells["state"] == "running" and rows[0].flag is None
    pieces = rows[1:-1]
    assert [r.key for r in pieces] == [("piece", d["key"]) for d in data["rows"]]
    assert [r.command for r in pieces] == [d.get("next") for d in data["rows"]]
    parked = [r for r in pieces if r.cells["state"] == "parked"]
    assert parked and all(r.flag is None and r.cells["detail"] for r in parked)
    assert rows[-1].key is None and rows[-1].cells["detail"] == data["next"]


def test_held_and_stuck_flag_bad_and_so_do_blocked_and_failed_rows():
    data = json.loads(recorded("factory_status.json"))
    data["verdict"] = {"state": "held", "reason": "1 task blocked or failed, waiting on a person"}
    data["rows"][0]["state"], data["rows"][1]["state"] = "blocked", "failed"
    rows = parse(data)
    assert rows[0].flag == "bad" and rows[1].flag == "bad" and rows[2].flag == "bad"
    assert {r.flag for r in rows[3:]} == {None}
    data["verdict"]["state"] = "stuck"
    assert parse(data)[0].flag == "bad"
    data["verdict"]["state"] = "idle"
    assert parse(data)[0].flag is None


def test_render_one_head_line_then_one_line_a_row_verdict_first_next_last():
    rows = parse()
    lines = STATUS.render(rows, {}, Context(), 160).plain.splitlines()
    assert len(lines) == len(rows) + 1 and lines[0].startswith("PIECE")
    assert lines[1].split()[:2] == ["factory", "running"] and "8 pieces in flight" in lines[1] and "factory.live on, adapter on" in lines[1]
    assert any(" parked " in line for line in lines)
    assert lines[-1].split()[0] == "next" and "8 in flight" in lines[-1]


async def test_status_through_the_fake_pnpm(fake, cfg):
    feed = Feed(STATUS, {"checkout": "/src/storefront"}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error is None and len(feed.rows) == 2 + len(json.loads(recorded("factory_status.json"))["rows"])
    assert fake.argvs() == [["pnpm", "--silent", "--dir", "/src/storefront", *RUN]]
