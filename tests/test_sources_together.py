import shlex
import tomllib

import pytest
from test_selection import enter_on, wait
from test_sources_flow import FAULTS, READ, answer  # noqa: F401  pylint: disable=unused-import
from test_sources_lanes import BOARDS, LANES, LOGS, SANDBOXES, ticking, with_lanes  # noqa: F401  pylint: disable=unused-import
from test_sources_processes import HELPER, HELPERS, JUDGE, SHOP, item_argv, metrics_argv, override, read, runs_argv, tick, with_agent  # noqa: F401

from fsup.app import FsupApp
from fsup.config import WINDOWS_TOML
from fsup.keys import resolve_keys

MONITORS = "sentry monitor list 'acme/*' --json --fresh"
NEAR = shlex.join(metrics_argv("30m", "1m"))
FAR = shlex.join(metrics_argv("3d", "1h"))
SWITCHED = {**SHOP, "edge_config": "ecfg_shop", "cron": {"/api/cron/guard": {"switch": ["shop:judges.live"]}}}


def every_kind(answer):  # noqa: F811
    parcels = answer(lambda data: {"late": [{"no": 7, "at": "van"}, {"no": 8, "at": "van"}]})
    cfg = with_lanes(
        with_agent(SWITCHED, HELPER, {**JUDGE, "health": "/eve/down/v1/health"}),
        with_agent(HELPERS, {"name": "clerk", "health": "/eve/v1/health", "runs": "door"}),
        ticks=[tick("reader"), tick("porter", file="/state/gone.jsonl")],
    )
    cfg.flows = {
        "faults": FAULTS,
        "parcels": {"process": "shop/reader", "unit": "parcel", "read": parcels, "rows": "late", "id": "no", "step": "at", "steps": ["van"]},
    }
    return cfg, parcels


def said(row):
    out = {}
    for name, got in row.raw["reads"].items():
        s = row.raw["signals"].get("switch" if name.startswith("switch") else name)
        out[name] = (got["error"] or got.get("paths") or (s["result"] or s["note"] if s else None), got["command"])
    return out


async def test_every_kind_of_row_holds_its_own_signals(fake, ticking, answer):  # noqa: F811
    cfg, parcels = every_kind(answer)
    feed = await read(cfg)
    rows = {r.raw["id"]: r for r in feed.rows}
    got = {name: said(row) for name, row in rows.items()}
    down, shop, helpers = (
        f"curl -fsS -m 10 https://{url}/v1/health" for url in ("shop.example.com/eve/down", "shop.example.com/eve", "helpers.example.com/eve")
    )
    want = {
        "shop/guard": {
            "calls": ("200", NEAR),
            "monitor": ("ok", MONITORS),
            "flow": ("1 held", READ),
            "switch shop": ({"shop:judges.live": True}, shlex.join(item_argv("shop", "ecfg_shop"))),
        },
        "shop/sync": {"calls": ("200", NEAR), "monitor": ("disabled in sentry", MONITORS)},
        "shop/judge": {"monitor": ("ok", MONITORS), "health": ("503", down), "runs": ("2 runs", shlex.join(runs_argv("storefront", "--since", "24h")))},
        "shop/helper": {"health": ("ready", shop)},
        "shop/reader": {"ticks": ("two notes read and one o", "tail -n 50 /state/ticks.jsonl"), "flow": ("2 parcels", parcels)},
        "shop/porter": {"ticks": ("read failed: tail: /state/gone.jsonl: No such file or directory", "tail -n 50 /state/gone.jsonl")},
        "helpers/nightly_clean": {"calls": ("503", FAR), "monitor": ("disabled in sentry", MONITORS)},
        "helpers/clerk": {"health": ("ready", helpers), "runs": ("0 runs", shlex.join(runs_argv("helpers", "--since", "24h")))},
        "factory/adapter": {
            "runs": ("1/4 syn-running-otter-AAAAAA", SANDBOXES),
            "pulls": ("2/8 #346 #357", got["factory/adapter"]["pulls"][1]),
            "board": ("gorgias-plan blocked, okendo-plan failed", "\n".join(BOARDS)),
            "switch": ({"factory.live": True, "storefront.adapter.live": True}, shlex.join(item_argv("factory", "ecfg_X"))),
            "tick": ("closed 4m ago", LOGS),
        },
    }
    assert {name: got[name] for name in want} == want
    assert got["factory/adapter"]["pulls"][1].startswith("gh pr list -R acme/storefront ")
    assert {name: row.cells["state"] for name, row in rows.items() if row.cells["state"] != "ok"} == {
        **dict.fromkeys(("shop/guard", "shop/judge", "helpers/nightly_clean", "factory/adapter"), "failed"),
        **dict.fromkeys(("shop/helper", "helpers/clerk", *(f"factory/{name}" for name in LANES[1:])), "idle"),
        "shop/search": "late",
        "shop/porter": "unknown",
    }
    crons = {"compare", "guard", "intake", "import", "notes", "search", "sync", "notify"}
    assert {r.cells["name"] for r in feed.rows if r.cells["group"] == "shop"} == crons | {"helper", "judge", "reader", "porter"}
    assert len(feed.rows) == 12 + 5 + len(LANES) and all(row.raw["reads"] for row in feed.rows)


@pytest.mark.parametrize("whole", [True, False])
async def test_enter_on_a_process_goes_to_the_window_that_holds_it(fake, ticking, answer, whole):  # noqa: F811
    cfg, _ = every_kind(answer)
    windows = tomllib.loads(WINDOWS_TOML)["window"]
    cfg.keys, cfg.windows = resolve_keys({}), windows if whole else [w for w in windows if w["name"] == "agents"]
    app = FsupApp(cfg, window="agents")
    async with app.run_test(size=(184, 50)) as pilot:
        assert await wait(app, pilot, lambda: app.feeds[("agents", "processes")].rows and not app.busy)
        for process, name in (
            ("shop/sync", "agents"),
            ("factory/build", "floor"),
            ("shop/judge", "agents"),
            ("shop/guard", "process"),
            ("shop/reader", "process"),
        ):
            app.go_window("agents")
            await enter_on(app, pilot, "processes", ("process", process))
            assert (app.ctx.process, app.win, app.said) == (process, name if whole else "agents", f"selected process {process}")
        if whole:
            assert await wait(app, pilot, lambda: [r.cells["id"] for r in app.feeds[("process", "units")].rows] == ["7", "8"])
    await app.runner.close()
