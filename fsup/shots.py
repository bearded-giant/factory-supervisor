import os
import shutil
import tempfile
import tomllib
from pathlib import Path

from textual.geometry import Offset
from textual.selection import Selection

from fsup.app import FsupApp, help_overlay
from fsup.config import CONFIG_TOML, WINDOWS_TOML, Config, check_flows, check_projects, check_windows
from fsup.dialog import Confirm
from fsup.keys import resolve_keys

REPO = Path(__file__).resolve().parent.parent
FAKE_BIN = REPO / "tests" / "fake_bin"
SIZE = (184, 50)
STOP_SHOWN = "factory/apps/factory/scripts/hard_stop.sh"
FACTORY = {
    "scope": "acme",
    "board": "factory",
    "channels": ["storefront/work", "factory/proof"],
    "project": "factory",
    "tag": "app=factory",
    "repo": "acme/storefront",
    "branch_prefix": "factory/",
    "edge_config": "ecfg_X",
    "healthz": "https://factory.example.com/healthz",
}
FLOW_FILE = "flow_faults.json"
FLOW = {
    "process": "shop/guard",
    "unit": "fault",
    "read": f"cat {FLOW_FILE}",
    "rows": "body.faults",
    "id": "id",
    "step": "status",
    "steps": ["new", "held", "packing", "sent"],
    "needs": ["held"],
    "done": ["sent"],
    "show": ["class", "boxes", "rule"],
    "task": "task_id",
    "pr": "pr",
    "marks": "body.guard",
}


def sample_config() -> Config:
    starter = tomllib.loads(CONFIG_TOML)
    return Config(
        factory=dict(FACTORY),
        limits=starter["limits"],
        source={**starter["source"], "status": {"checkout": "~/src/storefront"}},
        actions={"enabled": True, "hard_stop": STOP_SHOWN},
        keys=resolve_keys({}),
        windows=check_windows(tomllib.loads(WINDOWS_TOML)["window"], "default windows"),
        processes=starter["processes"],
        projects=check_projects(
            [*starter["project"], {"name": "helpers", "vercel": "helpers", "agent": [{"name": "judge", "runs": "nightly"}]}], "starter config"
        ),
        flows=check_flows({"faults": FLOW}, ["shop"], "sample config"),
    )


def use_fake_factory(state: Path) -> None:
    if not FAKE_BIN.is_dir():
        raise SystemExit("fsup shots runs from the repo checkout: tests/fake_bin is missing")
    os.environ["PATH"] = f"{FAKE_BIN}{os.pathsep}{os.environ.get('PATH', '')}"
    os.environ["XDG_STATE_HOME"] = str(state)
    os.environ.pop("FSUP_FAKE_FAIL", None)
    # the flow is read by its bare name from this folder, so no shot shows a path of the machine it was made on
    shutil.copy2(FAKE_BIN.parent / "recorded" / FLOW_FILE, state)
    stop = state / STOP_SHOWN
    stop.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FAKE_BIN / "hard_stop.sh", stop)


async def settle(app: FsupApp, pilot, rounds: int = 80) -> None:
    for _ in range(rounds):
        await pilot.pause(0.05)
        mine = [(k, f) for k, f in app.feeds.items() if k[0] == app.win]
        if all(k in app.polled and k not in app.busy and (f.rows or not f.source.stream) for k, f in mine):
            break
    await pilot.pause(0.2)


def row_index(app: FsupApp, win: str, pid: str, kind: str, value: str) -> int | None:
    pane = app.panes[(win, pid)]
    return next((n for n, i in enumerate(pane.shown) if pane.rows[i].key == (kind, value)), None)


async def shoot(out: Path, piece: str = "attentive") -> list:
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    written = []
    with tempfile.TemporaryDirectory() as state:
        use_fake_factory(Path(state))
        here = os.getcwd()
        os.chdir(state)
        try:
            return await shoot_in(out, written, piece)
        finally:
            os.chdir(here)


async def shoot_in(out: Path, written: list, piece: str) -> list:
    app = FsupApp(sample_config())
    async with app.run_test(size=SIZE) as pilot:

        async def snap(name: str) -> None:
            await pilot.pause(0.2)
            app.save_screenshot(f"{name}.svg", path=str(out))
            written.append(out / f"{name}.svg")

        async def window(name: str, focus: str) -> None:
            app.go_window(name)
            app.focus_pane(focus)
            await settle(app, pilot)

        await window("floor", "pieces")
        at = row_index(app, "floor", "pieces", "piece", piece)
        if at is not None:
            app.pane().cursor = at
            await app.select(app.pane().current_key())
            await window("floor", "pieces")
        await snap("01-floor")
        for name, win, focus in (
            ("02-piece", "piece", "runlog"),
            ("03-runs", "runs", "sandboxes"),
            ("04-review", "review", "prs"),
            ("05-tick", "tick", "ticks"),
            ("06-spend", "spend", "requests"),
        ):
            await window(win, focus)
            await snap(name)

        await window("runs", "sandboxes")
        app.pane().to("top")
        await app.select(app.pane().current_key())
        app.focus_pane("runlog")
        await settle(app, pilot)
        app.zoomed = True
        app.show()
        pane = app.pane()
        pane.term = "task"
        pane.rebuild()
        pane.paint()
        await pilot.pause(0.2)
        app.screen.selections = {pane.body: Selection(Offset(0, 2), Offset(40, 4))}
        await pilot.pause(0.2)
        picked = app.screen.get_selected_text() or ""
        app.say(f"copied {len(picked.splitlines())} lines, {len(picked)} chars")
        await snap("07-zoom-find-select")
        app.screen.clear_selection()
        pane.clear()
        app.zoomed = False
        app.show()

        await window("floor", "pieces")
        await app.push_screen(help_overlay(app.config.keys, SIZE[0]))
        await snap("08-keys")
        app.pop_screen()

        await pilot.press("|")
        await pilot.pause(0.2)
        await snap("09-split-pick-source")
        await pilot.press("escape")

        async def dialog(name: str, win: str, focus: str, key: str, typed: list, row=None) -> None:
            await window(win, focus)
            if row:
                pane = app.pane()
                pane.cursor = next((n for n, i in enumerate(pane.shown) if row(pane.rows[i])), 0)
                pane.paint()
            await pilot.press(key)
            for _ in range(40):
                await pilot.pause(0.05)
                if isinstance(app.screen, Confirm):
                    break
            await pilot.press(*typed)
            await snap(name)
            await pilot.press("escape")

        await dialog("10-confirm-pause", "tick", "switches", "t", list("pau"), lambda r: r.cells.get("path") == "storefront.adapter.live")
        await dialog("11-confirm-unblock", "floor", "needs-you", "u", [*"Use the public REST reference and add that host.", "tab", *"unblock"])
        await dialog("12-confirm-hard-stop", "runs", "sandboxes", "ctrl+x", [])
        await dialog(
            "13-confirm-reopen",
            "floor",
            "needs-you",
            "U",
            [*"The daily limit is raised.", "tab", *"reopen"],
            lambda r: r.cells.get("name") == "okendo-plan",
        )
        await window("plan", "status")
        await snap("14-plan")
        await dialog(
            "15-confirm-reply",
            "floor",
            "needs-you",
            "a",
            [*"Start from the new head and make the one-line change.", "tab", *"reply"],
            lambda r: r.cells.get("name") == "gorgias-plan",
        )
        await dialog(
            "16-confirm-cancel", "floor", "needs-you", "X", [*"superseded by a new plan", "tab", *"cancel"], lambda r: r.cells.get("name") == "okendo-plan"
        )
        await window("history", "issues")
        await snap("17-history")

        async def enter(win: str, focus: str, kind: str, value: str) -> None:
            await window(win, focus)
            app.pane().cursor = row_index(app, win, focus, kind, value) or 0
            await pilot.press("enter")
            await settle(app, pilot)

        await enter("agents", "processes", "process", "helpers/judge")
        await enter("agents", "activity", "run", "wrun_syn197")
        await snap("18-agents")
        await enter("agents", "processes", "process", "shop/guard")
        await enter("process", "units", "unit", "faults:39")
        await snap("19-process")
    await app.runner.close()
    return written
