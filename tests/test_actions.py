import json
import shutil
import stat
import tomllib

import pytest
from conftest import FACTORY, HERE, recorded

from fsup import actions
from fsup.app import FsupApp
from fsup.config import CONFIG_TOML, WINDOWS_TOML, Config, check_windows
from fsup.dialog import Confirm
from fsup.keys import resolve_keys

STOP = str(HERE / "fake_bin" / "hard_stop.sh")
ITEM = json.loads(recorded("edge_item_factory.json"))
GORGIAS = {"id": "msg_syn-gorgias-plan_1", "name": "gorgias-plan", "state": "blocked", "runs": 2, "tries": 2, "reason": "needs_input"}


@pytest.fixture
def cfg_on(fake, tmp_path, monkeypatch):
    assert shutil.which("vercel").startswith(str(HERE / "fake_bin")), "actions tests run only against the fake CLI"
    assert shutil.which("gh").startswith(str(HERE / "fake_bin"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("VERCEL_TOKEN", "stale")
    starter = tomllib.loads(CONFIG_TOML)
    return Config(
        factory=dict(FACTORY),
        limits=starter["limits"],
        source=starter["source"],
        actions={"enabled": True, "hard_stop": STOP},
        keys=resolve_keys({}),
        windows=check_windows(tomllib.loads(WINDOWS_TOML)["window"], "test"),
    )


def leaves(value, path=()):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from leaves(v, path + (k,))
    else:
        yield path, value


def logged(tmp_path):
    path = tmp_path / "state" / "factory-supervisor" / "actions.log"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


async def test_switch_patch_changes_one_leaf(cfg_on, fake, tmp_path):
    preview = await actions.plan_switch(cfg_on, ["storefront", "adapter", "live"])
    assert (preview.word, preview.before, preview.after, preview.error) == ("pause", True, False, None)
    out = await actions.perform(cfg_on, preview)
    assert out.ok
    calls = fake.entries()
    assert [c["argv"][:2] for c in calls] == [["api", "/v1/edge-config/ecfg_X/item/factory"]] * 2 + [["api", "/v1/edge-config/ecfg_X/items"]]
    patch = calls[-1]
    assert patch["argv"] == ["api", "/v1/edge-config/ecfg_X/items", "-X", "PATCH", "--input", patch["argv"][5], "--scope", "acme"]
    assert all(c["vercel_token"] is None for c in calls)
    body = json.loads(patch["input"])
    assert body["items"][0]["operation"] == "update" and body["items"][0]["key"] == "factory"
    before, after = dict(leaves(ITEM["value"])), dict(leaves(body["items"][0]["value"]))
    assert before.keys() == after.keys()
    assert [k for k in before if before[k] != after[k]] == [("storefront", "adapter", "live")]
    entry = logged(tmp_path)[-1]
    assert (entry["action"], entry["target"], entry["before"], entry["after"], entry["exit"]) == ("pause", "storefront.adapter.live", True, False, 0)


async def test_switch_aborts_when_the_item_changed(cfg_on, fake, tmp_path, monkeypatch):
    preview = await actions.plan_switch(cfg_on, ["live"])
    changed = json.loads(json.dumps(ITEM))
    changed["value"]["storefront"]["proof"]["live"] = True
    (tmp_path / "override").mkdir()
    (tmp_path / "override" / "edge_item_factory.json").write_text(json.dumps(changed))
    monkeypatch.setenv("FSUP_FAKE_OVERRIDE", str(tmp_path / "override"))
    out = await actions.perform(cfg_on, preview)
    assert not out.ok and "changed since this dialog opened" in out.lines[0]
    assert not any("PATCH" in c["argv"] for c in fake.entries())
    assert logged(tmp_path)[-1]["exit"] is None


async def test_switch_resume_word_and_bad_path(cfg_on):
    preview = await actions.plan_switch(cfg_on, ["storefront", "proof", "live"])
    assert (preview.word, preview.before, preview.after) == ("resume", False, True)
    assert (await actions.plan_switch(cfg_on, ["nope", "x", "live"])).error == "no nope.x.live in the Edge Config item factory"


async def test_unblock_order_reply_reset_unblock(cfg_on, fake, tmp_path):
    preview = await actions.plan_unblock(cfg_on, GORGIAS)
    assert preview.data["reset"] and preview.word == "unblock"
    preview.data["text"] = "use the public REST reference"
    out = await actions.perform(cfg_on, preview)
    assert out.ok
    board = ["--name", "factory", "--scope", "acme"]
    assert fake.argvs() == [
        ["vercel", "board", "tasks", "--state", "blocked", "--json", "-n", "200", *board],
        ["vercel", "board", "reply", "msg_syn-gorgias-plan_1", "-", *board],
        ["vercel", "board", "label", "msg_syn-gorgias-plan_1", "runs=0", *board],
        ["vercel", "board", "tasks", "unblock", "msg_syn-gorgias-plan_1", *board],
    ]
    assert [e.get("stdin") for e in fake.entries()] == [None, "use the public REST reference", None, None]
    assert logged(tmp_path)[-1]["argv"][-1][:4] == ["vercel", "board", "tasks", "unblock"]
    assert logged(tmp_path)[-1]["text"] == "use the public REST reference"


async def test_switch_reads_stdout_alone_under_a_stderr_hint(cfg_on, fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_HINT", "1")
    for path in (["live"], ["storefront", "adapter", "live"]):
        preview = await actions.plan_switch(cfg_on, path)
        assert preview.error is None
        assert (await actions.perform(cfg_on, preview)).ok
    assert sum("PATCH" in c["argv"] for c in fake.entries()) == 2


async def test_unblock_reads_stdout_alone_under_a_stderr_hint(cfg_on, fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_HINT", "1")
    preview = await actions.plan_unblock(cfg_on, GORGIAS)
    preview.data["text"] = "hi"
    out = await actions.perform(cfg_on, preview)
    assert out.ok
    assert [a[2] for a in fake.argvs()] == ["tasks", "reply", "label", "tasks"]


async def test_read_failures_show_the_first_line_that_is_not_the_hint(cfg_on, fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_HINT", "1")
    monkeypatch.setenv("FSUP_FAKE_FAIL", "item/factory")
    assert (await actions.plan_switch(cfg_on, ["live"])).error == "fake: failing on purpose: item/factory"
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--state blocked")
    preview = await actions.plan_unblock(cfg_on, GORGIAS)
    preview.data["text"] = ""
    out = await actions.perform(cfg_on, preview)
    assert not out.ok and out.lines == ["re-read failed, nothing written: fake: failing on purpose: --state blocked"]


async def test_unblock_without_reply_or_reset(cfg_on, fake):
    preview = await actions.plan_unblock(cfg_on, {**GORGIAS, "runs": 1})
    preview.data["text"] = ""
    assert (await actions.perform(cfg_on, preview)).ok
    assert [a[2] for a in fake.argvs()] == ["tasks", "tasks"] and fake.argvs()[-1][3] == "unblock"


async def test_unblock_stops_at_first_failure(cfg_on, fake, monkeypatch):
    preview = await actions.plan_unblock(cfg_on, GORGIAS)
    preview.data["text"] = "hi"
    monkeypatch.setenv("FSUP_FAKE_FAIL", "runs=0")
    out = await actions.perform(cfg_on, preview)
    assert not out.ok and out.code == 1 and "failing on purpose" in out.lines[-1]
    assert [a[2] for a in fake.argvs()] == ["tasks", "reply", "label"]


async def test_unblock_guards(cfg_on, fake):
    gone = await actions.plan_unblock(cfg_on, {**GORGIAS, "id": "msg_nope"})
    gone.data["text"] = ""
    out = await actions.perform(cfg_on, gone)
    assert not out.ok and "no longer blocked" in out.lines[0] and len(fake.argvs()) == 1
    assert (await actions.plan_unblock(cfg_on, {**GORGIAS, "state": "ready"})).error == "gorgias-plan is ready, not blocked"
    assert "no task here" in (await actions.plan_unblock(cfg_on, None)).error


async def test_hard_stop_streams_lines_and_exit_code(cfg_on, fake, monkeypatch, tmp_path):
    preview = actions.plan_hard_stop(cfg_on, [{"name": "syn-running-otter-AAAAAA", "tags": {"job": "adapter-build", "lane": "adapter"}}], True)
    assert preview.argvs == [[STOP]] and "1 live" in preview.rows[1]
    seen = []
    out = await actions.perform(cfg_on, preview, seen.append)
    assert out.ok and seen == ["factory.live: true -> false", "stopping syn-running-otter-AAAAAA", "second pass: nothing new"]
    monkeypatch.setenv("FSUP_FAKE_STOP_EXIT", "3")
    out = await actions.perform(cfg_on, actions.plan_hard_stop(cfg_on, [], True))
    assert not out.ok and out.code == 3 and out.lines[-1] == "exit 3: a run is still live or a stop failed"
    assert [e["exit"] for e in logged(tmp_path)] == [0, 3]


async def test_hard_stop_keeps_stdout_and_stderr_in_one_stream(cfg_on, tmp_path):
    script = tmp_path / "stop.sh"
    script.write_text("#!/bin/sh\necho out one\necho err one >&2\necho out two\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    cfg_on.actions["hard_stop"] = str(script)
    seen = []
    out = await actions.perform(cfg_on, actions.plan_hard_stop(cfg_on, [], True), seen.append)
    assert out.ok and seen == out.lines == ["out one", "err one", "out two"]


def test_hard_stop_needs_an_executable(cfg_on, tmp_path):
    cfg_on.actions["hard_stop"] = str(tmp_path / "missing.sh")
    assert "is not an executable file" in actions.plan_hard_stop(cfg_on, [], True).error


async def settle(pilot, app, done, rounds=120):
    for _ in range(rounds):
        await pilot.pause(0.05)
        if done():
            return True
    return False


async def test_dialog_gate_then_run_once(cfg_on, fake, tmp_path):
    app = FsupApp(cfg_on, window="tick")
    async with app.run_test(size=(184, 50)) as pilot:
        switches = app.panes[("tick", "switches")]
        assert await settle(pilot, app, lambda: switches.rows)
        app.focus_pane("switches")
        switches.cursor = next(n for n, i in enumerate(switches.shown) if switches.rows[i].cells["path"] == "storefront.adapter.live")
        await pilot.press("t")
        assert await settle(pilot, app, lambda: isinstance(app.screen, Confirm))
        await pilot.press(*"pau", "enter")
        await pilot.pause(0.2)
        assert app.screen.state == "ask" and not any("PATCH" in c["argv"] for c in fake.entries())
        await pilot.press("escape")
        assert not isinstance(app.screen, Confirm)
        await pilot.press("t")
        assert await settle(pilot, app, lambda: isinstance(app.screen, Confirm))
        await pilot.press(*"pause", "enter")
        assert await settle(pilot, app, lambda: app.screen.state == "done")
        assert app.screen.outcome.ok and sum("PATCH" in c["argv"] for c in fake.entries()) == 1
        await pilot.press("enter")
        assert sum("PATCH" in c["argv"] for c in fake.entries()) == 1
        await pilot.press("escape")
        feed = app.feeds[("tick", "actions")]
        assert await settle(pilot, app, lambda: feed.rows)
        assert feed.rows[0].cells["action"] == "pause" and feed.rows[0].cells["result"] == "ok"
    await app.runner.close()


async def test_unblock_dialog_takes_a_reply(cfg_on, fake):
    app = FsupApp(cfg_on, window="floor")
    async with app.run_test(size=(184, 50)) as pilot:
        needs = app.panes[("floor", "needs-you")]
        assert await settle(pilot, app, lambda: needs.rows and app.gathered[0])
        app.focus_pane("needs-you")
        await pilot.press("u")
        assert await settle(pilot, app, lambda: isinstance(app.screen, Confirm))
        assert app.screen.preview.target == "gorgias-plan"
        await pilot.press(*"read the docs", "tab", *"unblock", "enter")
        assert await settle(pilot, app, lambda: app.screen.state == "done")
        writes = [a[:5] for a in fake.argvs() if a[2] in ("reply", "label") or a[3:4] == ["unblock"]]
        assert writes == [
            ["vercel", "board", "reply", "msg_syn-gorgias-plan_1", "-"],
            ["vercel", "board", "label", "msg_syn-gorgias-plan_1", "runs=0"],
            ["vercel", "board", "tasks", "unblock", "msg_syn-gorgias-plan_1"],
        ]
    await app.runner.close()


async def test_unblock_dialog_sends_many_lines_and_a_leading_dash_on_stdin(cfg_on, fake):
    app = FsupApp(cfg_on, window="floor")
    async with app.run_test(size=(184, 50)) as pilot:
        needs = app.panes[("floor", "needs-you")]
        assert await settle(pilot, app, lambda: needs.rows and app.gathered[0])
        app.focus_pane("needs-you")
        await pilot.press("u")
        assert await settle(pilot, app, lambda: isinstance(app.screen, Confirm))
        await pilot.press(*"-rf is fine", "enter", *"second line", "tab", *"unblock", "enter")
        assert await settle(pilot, app, lambda: app.screen.state == "done")
        replies = [e for e in fake.entries() if e["argv"][:2] == ["board", "reply"]]
        assert [(e["argv"][2:4], e["stdin"]) for e in replies] == [(["msg_syn-gorgias-plan_1", "-"], "-rf is fine\nsecond line")]
    await app.runner.close()


async def test_keys_off_without_the_switch(cfg_on, fake):
    cfg_on.actions["enabled"] = False
    app = FsupApp(cfg_on, window="tick")
    async with app.run_test(size=(184, 50)) as pilot:
        await pilot.press("P", "ctrl+x")
        assert app.said.startswith("actions are off") and not isinstance(app.screen, Confirm)
    assert not fake.entries() or not any(c["prog"] == "hard_stop" or "PATCH" in c["argv"] for c in fake.entries())
    await app.runner.close()


async def test_unblock_guard_reads_every_page_of_the_blocked_list(cfg_on, fake, tmp_path, monkeypatch):
    base = json.loads(recorded("board_tasks_work.json"))["tasks"][0]
    tasks = []
    for i in range(450):
        t = json.loads(json.dumps(base))
        t["message"]["id"] = f"msg_blk{i:04d}_1"
        t["message"]["task"].update(state="blocked")
        tasks.append(t)
    over = tmp_path / "over"
    over.mkdir()
    (over / "board_tasks_work.json").write_text(json.dumps({"tasks": tasks, "cursor": "0"}))
    (over / "board_tasks_proof.json").write_text(json.dumps({"tasks": [], "cursor": "0"}))
    monkeypatch.setenv("FSUP_FAKE_OVERRIDE", str(over))
    preview = await actions.plan_unblock(cfg_on, {**GORGIAS, "id": "msg_blk0420_1", "runs": 0})
    preview.data["text"] = ""
    out = await actions.perform(cfg_on, preview)
    assert out.ok, out.lines
    reads = [a for a in fake.argvs() if a[:5] == ["vercel", "board", "tasks", "--state", "blocked"]]
    assert len(reads) == 3 and reads[1][reads[1].index("--after") + 1] == "msg_blk0199_1"
    assert fake.argvs()[-1][:5] == ["vercel", "board", "tasks", "unblock", "msg_blk0420_1"]


OKENDO = {
    "id": "msg_syn-okendo-plan_1",
    "name": "okendo-plan",
    "state": "failed",
    "runs": 2,
    "tries": 2,
    "reason": "budget: project factory is over its daily limit",
    "budget": "d-2026-12-17",
}
BOARD_FLAGS = ["--name", "factory", "--scope", "acme"]


async def test_reopen_order_reply_reset_reopen(cfg_on, fake, tmp_path):
    preview = await actions.plan_reopen(cfg_on, OKENDO)
    assert (preview.word, preview.reply, preview.data["reset"], preview.error) == ("reopen", True, True, None)
    assert OKENDO["reason"] in preview.rows and "okendo-plan   failed   try 2 of 2" in preview.rows
    assert any("ready again, or waiting while a task it needs has not completed" in r for r in preview.rows)
    assert not any("budget rest" in r for r in preview.rows)
    assert [a[:4] for a in preview.argvs] == [
        ["vercel", "board", "reply", OKENDO["id"]],
        ["vercel", "board", "label", OKENDO["id"]],
        ["vercel", "board", "tasks", "reopen"],
    ]
    preview.data["text"] = "the limit is raised"
    out = await actions.perform(cfg_on, preview)
    assert out.ok, out.lines
    assert fake.argvs() == [
        ["vercel", "board", "tasks", "--state", "failed", "--json", "-n", "200", *BOARD_FLAGS],
        ["vercel", "board", "reply", OKENDO["id"], "-", *BOARD_FLAGS],
        ["vercel", "board", "label", OKENDO["id"], "runs=0", *BOARD_FLAGS],
        ["vercel", "board", "tasks", "reopen", OKENDO["id"], *BOARD_FLAGS],
    ]
    assert logged(tmp_path)[-1]["argv"][-1][:4] == ["vercel", "board", "tasks", "reopen"]


async def test_reopen_without_reply_or_reset(cfg_on, fake):
    preview = await actions.plan_reopen(cfg_on, {**OKENDO, "runs": 1})
    preview.data["text"] = ""
    assert (await actions.perform(cfg_on, preview)).ok
    assert [a[2:5] for a in fake.argvs()] == [["tasks", "--state", "failed"], ["tasks", "reopen", OKENDO["id"]]]


async def test_reopen_guards(cfg_on, fake):
    gone = await actions.plan_reopen(cfg_on, {**OKENDO, "id": "msg_nope"})
    gone.data["text"] = "x"
    out = await actions.perform(cfg_on, gone)
    assert not out.ok and "no longer failed" in out.lines[0] and len(fake.argvs()) == 1
    assert (await actions.plan_reopen(cfg_on, {**OKENDO, "state": "ready"})).error == "okendo-plan is ready, not failed"
    assert "no task here" in (await actions.plan_reopen(cfg_on, None)).error


async def test_reopen_names_a_current_budget_rest(cfg_on):
    from datetime import datetime, timezone  # pylint: disable=import-outside-toplevel

    today = f"d-{datetime.now(timezone.utc).date().isoformat()}"
    preview = await actions.plan_reopen(cfg_on, {**OKENDO, "budget": today})
    assert "this lifts the lane's budget rest: the next tick may start runs there" in preview.rows


async def test_reopen_dialog_from_needs_you(cfg_on, fake):
    app = FsupApp(cfg_on, window="floor")
    async with app.run_test(size=(184, 50)) as pilot:
        needs = app.panes[("floor", "needs-you")]
        assert await settle(pilot, app, lambda: any(needs.rows[i].cells.get("name") == "okendo-plan" for i in needs.shown) and app.gathered[0])
        app.focus_pane("needs-you")
        needs.cursor = next(n for n, i in enumerate(needs.shown) if needs.rows[i].cells.get("name") == "okendo-plan")
        await pilot.press("U")
        assert await settle(pilot, app, lambda: isinstance(app.screen, Confirm))
        assert app.screen.preview.target == "okendo-plan" and app.screen.preview.word == "reopen"
        await pilot.press("tab", *"reop", "enter")
        await pilot.pause(0.2)
        assert app.screen.state == "ask" and not [a for a in fake.argvs() if a[3:4] == ["reopen"]]
        await pilot.press(*"en", "enter")
        assert await settle(pilot, app, lambda: app.screen.state == "done")
        assert [a[3:5] for a in fake.argvs() if a[3:4] == ["reopen"]] == [["reopen", OKENDO["id"]]]
    await app.runner.close()


async def test_reopen_key_is_off_with_the_other_actions(cfg_on, fake):
    cfg_on.actions["enabled"] = False
    app = FsupApp(cfg_on, window="floor")
    async with app.run_test(size=(184, 50)) as pilot:
        await pilot.press("U")
        await pilot.pause(0.1)
        assert app.said.startswith("actions are off") and not isinstance(app.screen, Confirm)
    assert not any(a[3:4] == ["reopen"] for a in fake.argvs())
    await app.runner.close()


async def test_unblock_and_reopen_dialogs_show_the_latest_reply(cfg_on):
    said = {"last": {"text": "raise the limit and I can go on", "by": {"profile": "builder-1"}}}
    reopen = await actions.plan_reopen(cfg_on, {**OKENDO, **said})
    unblock = await actions.plan_unblock(cfg_on, {**OKENDO, "state": "blocked", **said})
    assert "↳ builder-1: raise the limit and I can go on" in reopen.rows and "↳ builder-1: raise the limit and I can go on" in unblock.rows
    assert not any(r.startswith("↳") for r in (await actions.plan_reopen(cfg_on, OKENDO)).rows)


READY = {"id": "msg_syn-storefront-pr-346-fix-1_1", "name": "storefront-pr-346-fix-1", "state": "ready", "runs": 0, "tries": 2, "reason": ""}


async def test_reply_posts_on_the_thread_and_changes_nothing_else(cfg_on, fake, tmp_path):
    preview = await actions.plan_reply(cfg_on, READY)
    assert (preview.word, preview.reply, preview.error, preview.before, preview.after) == ("reply", True, None, None, None)
    assert preview.text_error("") == "write the reply first" and preview.text_error("-x\ny") is None
    assert preview.argvs == [["vercel", "board", "reply", READY["id"], "-", *BOARD_FLAGS]]
    preview.data["text"] = "start from the new head\nthen ask for a review"
    out = await actions.perform(cfg_on, preview)
    assert out.ok, out.lines
    assert fake.argvs() == [["vercel", "board", "reply", READY["id"], "-", *BOARD_FLAGS]]
    assert fake.entries()[0]["stdin"] == "start from the new head\nthen ask for a review"
    entry = logged(tmp_path)[-1]
    assert (entry["action"], entry["target"], entry["exit"], entry["text"]) == ("reply", READY["name"], 0, preview.data["text"])
    assert (await actions.plan_reply(cfg_on, None)).error.startswith("no task here")


async def test_cancel_guards_on_the_state_then_cancels_with_the_reason(cfg_on, fake, tmp_path):
    preview = await actions.plan_cancel(cfg_on, READY)
    assert (preview.word, preview.reply, preview.error, preview.before, preview.after) == ("cancel", True, None, "ready", "canceled")
    assert preview.text_error("") == "write the reason first" and "cannot start with -" in preview.text_error("-x") and preview.text_error("ok") is None
    assert [a[:5] for a in preview.argvs] == [["vercel", "board", "tasks", "cancel", READY["id"]]]
    preview.data["text"] = "superseded:\n  the pull request closed"
    out = await actions.perform(cfg_on, preview)
    assert out.ok, out.lines
    assert fake.argvs() == [
        ["vercel", "board", "tasks", "--state", "ready", "--json", "-n", "200", *BOARD_FLAGS],
        ["vercel", "board", "tasks", "cancel", READY["id"], "superseded: the pull request closed", *BOARD_FLAGS],
    ]
    entry = logged(tmp_path)[-1]
    assert (entry["action"], entry["target"], entry["before"], entry["after"], entry["exit"]) == ("cancel", READY["name"], "ready", "canceled", 0)


async def test_cancel_refuses_a_finished_task_and_a_state_that_moved(cfg_on, fake):
    for state in ("completed", "canceled"):
        assert f"is {state}" in (await actions.plan_cancel(cfg_on, {**READY, "state": state})).error
    moved = await actions.plan_cancel(cfg_on, {**READY, "state": "claimed"})
    moved.data["text"] = "x"
    out = await actions.perform(cfg_on, moved)
    assert not out.ok and "no longer claimed; nothing written" in out.lines[0]
    assert not [a for a in fake.argvs() if a[3:4] == ["cancel"]]


async def test_a_replies_from_a_task_row_and_needs_text(cfg_on, fake):
    app = FsupApp(cfg_on, window="floor")
    async with app.run_test(size=(184, 50)) as pilot:
        needs, pieces = app.panes[("floor", "needs-you")], app.panes[("floor", "pieces")]
        assert await settle(pilot, app, lambda: needs.rows and pieces.rows and app.gathered[0])
        app.focus_pane("pieces")
        await pilot.press("a")
        assert not isinstance(app.screen, Confirm) and "waits on you: a works on a task row" in app.said
        app.focus_pane("needs-you")
        await pilot.press("a")
        assert await settle(pilot, app, lambda: isinstance(app.screen, Confirm))
        assert app.screen.preview.target == "gorgias-plan"
        await pilot.press("tab", *"reply", "enter")
        await pilot.pause(0.3)
        assert app.screen.state == "ask" and "write the reply first" in str(app.screen.note.content) and app.screen.focused is app.screen.reply
        await pilot.press(*"go on", "tab", "enter")
        assert await settle(pilot, app, lambda: app.screen.state == "done")
        replies = [e for e in fake.entries() if e["argv"][:2] == ["board", "reply"]]
        assert [(e["argv"][2], e["stdin"]) for e in replies] == [("msg_syn-gorgias-plan_1", "go on")]
        assert not [a for a in fake.argvs() if a[2] == "label" or a[3:4] in (["unblock"], ["reopen"], ["cancel"])]
    await app.runner.close()


async def test_shift_x_cancels_the_cursor_task_with_a_reason(cfg_on, fake):
    app = FsupApp(cfg_on, window="floor")
    async with app.run_test(size=(184, 50)) as pilot:
        needs = app.panes[("floor", "needs-you")]
        assert await settle(pilot, app, lambda: any(needs.rows[i].cells.get("name") == "okendo-plan" for i in needs.shown) and app.gathered[0])
        app.focus_pane("needs-you")
        needs.cursor = next(n for n, i in enumerate(needs.shown) if needs.rows[i].cells.get("name") == "okendo-plan")
        await pilot.press("X")
        assert await settle(pilot, app, lambda: isinstance(app.screen, Confirm))
        assert (app.screen.preview.target, app.screen.preview.before) == ("okendo-plan", "failed")
        await pilot.press(*"superseded", "tab", *"cancel", "enter")
        assert await settle(pilot, app, lambda: app.screen.state == "done")
        assert [a[:6] for a in fake.argvs() if a[3:4] == ["cancel"]] == [["vercel", "board", "tasks", "cancel", "msg_syn-okendo-plan_1", "superseded"]]
    await app.runner.close()


async def test_enter_on_a_stages_cell_opens_its_piece_and_says_what_to_press(cfg_on, fake):
    app = FsupApp(cfg_on, window="floor")
    async with app.run_test(size=(184, 50)) as pilot:
        stages = app.panes[("floor", "stages")]
        assert await settle(pilot, app, lambda: stages.rows and app.gathered[0])
        assert app.focus_of["floor"] == "stages"
        await pilot.press("enter")
        assert await settle(pilot, app, lambda: app.ctx.piece == "gorgias")
        assert app.ctx.task == "msg_syn-gorgias-plan_1" and app.win == "piece"
        assert await settle(pilot, app, lambda: app.feeds[("piece", "replies")].rows)
        bar = app.query_one("#keys").render().plain
        assert "gorgias: gorgias-plan is blocked: u unblock, a reply, X cancel" in bar and "? keys" in bar and "q quit" in bar
        tasks = app.panes[("piece", "tasks")]
        assert await settle(pilot, app, lambda: tasks.rows and tasks.current_key() == ("task", "msg_syn-gorgias-plan_1"))
        assert app.focus_of["piece"] == "tasks" and len(tasks.rows) > 0
        await pilot.press("X")
        assert await settle(pilot, app, lambda: isinstance(app.screen, Confirm))
        assert app.screen.preview.target == "gorgias-plan"
        await pilot.press("escape")
        assert app.panes[("floor", "pieces")].current_key() == ("piece", "gorgias")
        await pilot.press("1", "h", "enter")
        assert await settle(pilot, app, lambda: app.ctx.piece == "omnisend")
        assert app.win == "piece" and "is blocked" not in app.said
        await pilot.press("1", "l", "X")
        assert await settle(pilot, app, lambda: isinstance(app.screen, Confirm))
        assert (app.screen.preview.action, app.screen.preview.target) == ("cancel", "gorgias-plan")
        await pilot.press("escape")
        await pilot.press("h", "X")
        await pilot.pause(0.2)
        assert not isinstance(app.screen, Confirm) and "no task in omnisend waits on you" in app.said
        app.focus_pane("needs-you")
        await pilot.press("enter")
        assert await settle(pilot, app, lambda: app.ctx.task == "msg_syn-gorgias-plan_1")
        assert app.win == "floor"
    await app.runner.close()
