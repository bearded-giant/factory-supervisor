import json
import shlex
import tomllib
from datetime import datetime, timedelta, timezone

import pytest
from conftest import recorded
from test_selection import wait
from test_sources_processes import (  # noqa: F401  pylint: disable=unused-import
    HELPERS,
    SHOP,
    SHOP_ROWS,
    cells,
    config,
    item_argv,
    override,
    read,
    tick,
)

from fsup.app import FsupApp
from fsup.config import CONFIG_TOML
from fsup.keys import resolve_keys
from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources import registry

LIMITS = tomllib.loads(CONFIG_TOML)["limits"]
LANES = list(LIMITS["lane"])
SANDBOXES = "vercel sandbox list --all --tag app=factory --project factory --scope acme"
LOGS = "vercel logs --since 10m --json --project factory --scope acme"
BOARDS = [f"vercel board tasks {channel} --state all --json -n 200 --name factory --scope acme" for channel in ("storefront/work", "factory/proof")]


def with_lanes(*projects, **more):
    cfg = config(*projects, **more)
    cfg.limits = LIMITS
    return cfg


def lanes(feed, *names):
    return {name: said for (group, name), said in cells(feed, *names).items() if group == "factory"}


async def pane(name, process, cfg):
    feed = Feed(registry()[name], {}, Runner(), cfg)
    await feed.refresh(Context(process=process), force=True)
    return feed


def closed(minutes, status="done"):
    at = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    said = {"timestamp": at.isoformat(), "requestId": f"tick-{minutes}", "requestPath": "/api/cron/tick", "message": json.dumps({"status": status})}
    return json.dumps({"data": said}) + "\n"


@pytest.fixture
def ticking(fake, override):  # noqa: F811
    override("tick_logs.jsonl", closed(4) + closed(9))
    override("edge_item_factory.json", recorded("edge_item_factory.json").replace("false", "true"))
    return override


def with_tasks(override, change):  # noqa: F811
    data = json.loads(recorded("board_tasks_work.json"))
    by_id = {item["message"]["id"]: item for item in data["tasks"]}
    override("board_tasks_work.json", json.dumps({**data, "tasks": change(by_id) or list(by_id.values())}))


async def test_lanes_equal_the_limits_pane_and_no_command_runs_twice(ticking, fake):
    cfg = with_lanes(SHOP)
    panes = ("processes", "tasks", "limits", "sandboxes", "prs", "switches", "ticks")
    cfg.keys, cfg.windows = resolve_keys({}), [{"name": "all", "layout": " / ".join(panes)}]
    app = FsupApp(cfg)
    async with app.run_test(size=(184, 80)) as pilot:
        listed, limits = (app.feeds[("all", name)] for name in ("processes", "limits"))

        def counted():
            return {r.cells["name"]: r.cells for r in limits.rows if r.cells["kind"] == "lane"}

        assert await wait(app, pilot, lambda: len(app.polled) == len(panes) and not app.busy and counted()["adapter"]["open"])
        want = {name: (f"{c['live']}/{c['live_runs']} runs {c['open']}/{c['open_pulls']} pulls",) for name, c in counted().items()}
        assert lanes(listed, "result") == want and want["adapter"] == ("1/4 runs 2/8 pulls",) and list(want) == LANES
        ran = [shlex.join(a) for a in fake.argvs()]
        assert len(ran) == len(set(ran)) and set(BOARDS) <= set(ran) and sum(" board tasks " in a for a in ran) == 2
    await app.runner.close()


async def test_a_lane_is_failed_only_while_its_task_still_stands(ticking, fake):
    names = ("state", "waits")
    got = lanes(await read(with_lanes()), *names)
    assert got == {"adapter": ("failed", "1 blocked, 1 failed"), **dict.fromkeys(LANES[1:], ("idle", ""))}

    with_tasks(ticking, lambda tasks: tasks.pop("msg_syn-okendo-plan_1") and None)
    feed = await read(with_lanes())
    row = feed.rows[0]
    assert (row.key, row.flag, row.flag_key, row.cells["waits"]) == (("process", "factory/adapter"), "bad", "process:factory/adapter", "1 blocked")

    def land(tasks):
        del tasks["msg_syn-okendo-plan_1"]
        done = json.loads(json.dumps(tasks["msg_syn-gorgias-plan_1"]))
        done["message"]["id"], done["message"]["labels"]["step"] = "msg_landed", "land"
        done["message"]["task"] = {"state": "completed"}
        tasks["msg_landed"] = done

    with_tasks(ticking, land)
    assert lanes(await read(with_lanes()), *names)["adapter"] == ("ok", "")


async def test_a_standing_task_past_the_fifth_page_is_found(ticking, fake):
    def many(tasks):
        blocked, done = tasks["msg_syn-gorgias-plan_1"], tasks["msg_syn-klaviyo-plan_1"]
        return [{**done, "message": {**done["message"], "id": f"msg_{n}"}} for n in range(1050)] + [blocked]

    with_tasks(ticking, many)
    assert lanes(await read(with_lanes()), "waits")["adapter"] == ("1 blocked",)
    assert sum("storefront/work" in a for a in fake.argvs()) == 6


async def test_a_lane_row_without_a_schedule_and_with_its_newest_start(ticking, fake):
    feed = await read(with_lanes())
    assert lanes(feed, "kind", "last", "every", "next", "cost")["adapter"] == ("lane", "1h 0m", "", "", None)
    assert lanes(feed, "last")["proof"] == ("2h 0m",) and lanes(feed, "last")["maint"] == ("",)
    shown = registry()["processes"].render(feed.rows, {}, Context(), 184).plain.split("\n")
    assert shown[1].split() == ["!", "factory", "adapter", "lane", "failed", "1h", "0m", *"1/4 runs 2/8 pulls 1 blocked, 1 failed - - -".split()]


async def test_factory_live_off_turns_every_lane_off(ticking, fake):
    item = json.loads(recorded("edge_item_factory.json"))
    item["value"]["live"] = False
    ticking("edge_item_factory.json", json.dumps(item))
    feed = await read(with_lanes(SHOP))
    assert lanes(feed, "state", "waits") == dict.fromkeys(LANES, ("off", "switch factory.live off"))
    assert [r.cells["name"] for r in feed.rows] == SHOP_ROWS + LANES and not any(r.flag for r in feed.rows[len(SHOP_ROWS) :])


async def test_a_lane_is_off_by_its_own_switch_unless_another_repo_keeps_it_on(ticking, fake):
    ticking("edge_item_factory.json", recorded("edge_item_factory.json"))
    got = lanes(await read(with_lanes()), "state", "waits")
    assert got["proof"] == ("off", "switch storefront.proof.live off") and got["build"][0] == "off" and got["maint"] == ("idle", "")
    item = json.loads(recorded("edge_item_factory.json"))
    item["value"]["another"] = {"proof": {"live": True}}
    ticking("edge_item_factory.json", json.dumps(item))
    got = lanes(await read(with_lanes()), "state")
    assert (got["proof"], got["build"]) == (("idle",), ("off",))


@pytest.mark.parametrize(
    "log, state, waits",
    [
        ((9,), "idle", ""),
        ((9, "off"), "idle", ""),
        ((12,), "late", "tick silent 12m"),
        ((1, "started"), "late", "tick silent 10m"),
        ("", "late", "tick silent 10m"),
        ("no log\n", "idle", "no signal: tick"),
    ],
)
async def test_a_lane_is_late_while_the_tick_is_silent(ticking, fake, log, state, waits):
    ticking("tick_logs.jsonl", closed(*log) if isinstance(log, tuple) else log)
    feed = await read(with_lanes())
    assert lanes(feed, "state", "waits")["maint"] == (state, waits) and lanes(feed, "state")["adapter"] == ("failed",)
    assert [r.flag for r in feed.rows if r.cells["name"] == "maint"] == ["warn" if state == "late" else None]


async def test_a_failed_board_read_touches_lane_rows_only(ticking, fake, monkeypatch):
    cfg = with_lanes(SHOP, HELPERS)
    plain = await read(config(SHOP, HELPERS))
    monkeypatch.setenv("FSUP_FAKE_FAIL", "board tasks")
    feed = await read(cfg)
    assert feed.error is None and lanes(feed, "state", "waits") == dict.fromkeys(LANES, ("unknown", "no signal: board"))
    names = ("state", "result", "waits")
    assert {k: v for k, v in cells(feed, *names).items() if k[0] != "factory"} == cells(plain, *names)


@pytest.mark.parametrize(
    "fail, adapter, maint",
    [
        ("sandbox list", ("ok", "-/4 runs 2/8 pulls", "no signal: runs"), ("unknown", "-/2 runs 0/5 pulls", "no signal: runs")),
        ("pr list", ("ok", "1/4 runs -/8 pulls", "no signal: pulls"), ("unknown", "0/2 runs -/5 pulls", "no signal: pulls")),
        ("edge-config", ("ok", "1/4 runs 2/8 pulls", "no signal: switch"), ("idle", "0/2 runs 0/5 pulls", "no signal: switch")),
    ],
)
async def test_another_failed_read_is_named_and_never_counted_as_none(ticking, fake, monkeypatch, fail, adapter, maint):
    with_tasks(ticking, lambda tasks: [tasks["msg_syn-klaviyo-plan_1"]])
    monkeypatch.setenv("FSUP_FAKE_FAIL", fail)
    got = lanes(await read(with_lanes()), "state", "result", "waits")
    assert (got["adapter"], got["maint"]) == (adapter, maint)


async def test_lanes_alone_read_only_the_factory(ticking, fake):
    feed = await read(with_lanes())
    assert feed.error is None and [r.cells["name"] for r in feed.rows] == LANES
    ran = [shlex.join(a) for a in fake.argvs()]
    assert len(ran) == len(set(ran)) == 7 and {SANDBOXES, LOGS, *BOARDS, shlex.join(item_argv("factory"))} <= set(ran)
    assert sorted(feed.rows[0].command.split("\n")) == sorted(ran)


async def test_a_lane_that_answers_keeps_the_pane_when_every_project_fails(ticking, fake, monkeypatch):
    ticking("edge_item_factory.json", recorded("edge_item_factory.json"))
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--json")
    feed = await read(with_lanes(SHOP))
    assert feed.error is None and lanes(feed, "state")["proof"] == ("off",) and lanes(feed, "state")["adapter"] == ("unknown",)
    ticking("edge_item_factory.json", "{}")
    assert (await read(with_lanes(SHOP))).error == "fake: failing on purpose: --json"


async def test_lanes_sit_under_a_project_called_factory_or_after_them_all(ticking, fake):
    factory = {**SHOP, "name": "factory", "cron": {"/api/cron/sync": {"name": "maint"}}}
    feed = await read(with_lanes(factory, HELPERS, ticks=[tick("clerk", "attic")]))
    names = [r.cells["name"] for r in feed.rows]
    own = [name if name != "sync" else "/api/cron/sync" for name in SHOP_ROWS]
    assert names[: len(own) + len(LANES)] == own + LANES and [r.cells["group"] for r in feed.rows[-5:]] == ["helpers"] * 4 + ["attic"]
    assert len({r.key for r in feed.rows}) == len(feed.rows)
    feed = await read(with_lanes(SHOP, ticks=[tick("clerk", "attic")]))
    assert [r.cells["name"] for r in feed.rows] == [*SHOP_ROWS, "clerk", *LANES]


async def test_the_process_pane_names_what_a_lane_holds(ticking, fake):
    feed = await pane("process", "factory/adapter", with_lanes(SHOP))
    got = [(r.cells["field"], r.cells["value"]) for r in feed.rows]
    pulls = [f"gh pr list -R acme/storefront --search head:factory/ --state {state}" for state in ("open -L 100", "all -L 30")]
    assert got[:5] == [
        ("process", "factory/adapter"),
        ("kind", "lane"),
        ("state", "failed"),
        ("why", "tasks still stand: 1 blocked, 1 failed"),
        ("runs", "1/4 syn-running-otter-AAAAAA"),
    ]
    assert got[5:7] == [("command", SANDBOXES), ("pulls", "2/8 #346 #357")]
    assert [value.partition(" --json")[0] for _, value in got[7:9]] == pulls
    assert got[9:12] == [("board", "gorgias-plan blocked, okendo-plan failed"), *(("command", board) for board in BOARDS)]
    switch = shlex.join(item_argv("factory"))
    assert got[12:] == [
        ("switch", "factory.live"),
        ("switch", "storefront.adapter.live"),
        ("command", switch),
        ("tick", "closed 4m ago"),
        ("command", LOGS),
    ]
    assert feed.rows[9].command == "\n".join(BOARDS) and feed.rows[2].flag == "bad" and len(feed.rows[0].command.split("\n")) == 7
    assert len(registry()["process"].render(feed.rows, {}, Context(), 100).plain.split("\n")) == 1 + len(feed.rows)


@pytest.mark.parametrize(
    "lane, fail, why, block",
    [
        ("maint", "", "no live run, no open pull", ("board", None, "no task stands blocked or failed")),
        ("maint", "board tasks", "no signal: board", ("board", "no signal", "read failed: fake: failing on purpose: board tasks")),
        ("maint", "edge-config", "no live run, no open pull", ("switch", "no signal", "read failed: fake: failing on purpose: edge-config")),
    ],
)
async def test_the_process_pane_says_why_a_read_is_missing(ticking, fake, monkeypatch, lane, fail, why, block):
    if fail:
        monkeypatch.setenv("FSUP_FAKE_FAIL", fail)
    feed = await pane("process", f"factory/{lane}", with_lanes())
    assert next(r.cells["value"] for r in feed.rows if r.cells["field"] == "why") == why
    assert block in [(r.cells["field"], r.cells.get("verdict"), r.cells["value"]) for r in feed.rows]


async def test_activity_of_a_lane_points_at_the_floor(ticking, fake):
    feed = await pane("activity", "factory/adapter", with_lanes(SHOP))
    text = registry()["activity"].render(feed.rows, {}, Context(), 100).plain
    assert text == "no calls: the floor window has the lane's work"
