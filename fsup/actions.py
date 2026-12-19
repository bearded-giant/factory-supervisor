import asyncio
import copy
import json
import os
import shlex
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from fsup.model import Context
from fsup.runner import PAGES, child_io, first_line, said
from fsup.sources.actions_log import log_path
from fsup.sources.base import BOARD, fill, template_values
from fsup.sources.board import budget_rest, last_said, next_after

ITEM = ["vercel", "api", "/v1/edge-config/{edge_config}/item/factory", "--raw", "--scope", "{scope}"]
PATCH = ["vercel", "api", "/v1/edge-config/{edge_config}/items", "-X", "PATCH", "--input", "{input}", "--scope", "{scope}"]
# a page of 200 tasks is one JSON line far past asyncio's 64 KiB default
LINE_LIMIT = 2**24
LISTING = ["vercel", "board", "tasks", "--state", "{state}", "--json", "-n", "200", *BOARD]
# the text goes in on stdin: any first character, any number of lines
REPLY = ["vercel", "board", "reply", "{task}", "-", *BOARD]
RESET = ["vercel", "board", "label", "{task}", "runs=0", *BOARD]
UNBLOCK = ["vercel", "board", "tasks", "unblock", "{task}", *BOARD]
REOPEN = ["vercel", "board", "tasks", "reopen", "{task}", *BOARD]
CANCEL = ["vercel", "board", "tasks", "cancel", "{task}", "{text}", *BOARD]
CANCELABLE = ("ready", "waiting", "claimed", "blocked", "failed")
AFTER = "After: the task is ready again, or waiting while a task it needs has not completed."
LIFTS_REST = "this lifts the lane's budget rest: the next tick may start runs there"


@dataclass
class Outcome:
    ok: bool
    lines: list = field(default_factory=list)
    code: int | None = None
    after: Any = None


@dataclass
class Preview:
    action: str
    title: str
    target: str
    word: str
    before: Any = None
    after: Any = None
    rows: list = field(default_factory=list)
    argvs: list = field(default_factory=list)
    data: dict = field(default_factory=dict)
    error: str | None = None
    reply: bool = False
    text_hint: str = ""
    text_error: Callable | None = None
    perform: Callable | None = None


def argv(template: list, factory: dict, **values) -> list:
    return [fill(tok, {**template_values(Context(), factory), **values}) for tok in template]


async def call(cmd: list, on_line: Callable | None = None, timeout: float = 120.0, apart: bool = False, stdin: str | None = None) -> tuple:
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE if apart else asyncio.subprocess.STDOUT,
            **{**child_io(), **({"stdin": asyncio.subprocess.PIPE} if stdin is not None else {})},
            limit=LINE_LIMIT,
        )
    except OSError as e:
        return 127, [f"{cmd[0]}: {e.strerror or e}"], []
    lines, errs = [], []

    async def pump(stream, into):
        async for raw in stream:
            line = raw.decode(errors="replace").rstrip("\n")
            into.append(line)
            if on_line and into is lines:
                on_line(line)

    async def feed():
        try:
            proc.stdin.write(stdin.encode())
            await proc.stdin.drain()
            proc.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass

    jobs = [pump(proc.stdout, lines), *([pump(proc.stderr, errs)] if apart else []), *([feed()] if stdin is not None else [])]
    try:
        await asyncio.wait_for(asyncio.gather(*jobs), timeout)
        code = await proc.wait()
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, lines + [f"timed out after {timeout:g}s"], errs
    return code, lines, errs


async def read_json(cmd: list, noun: str) -> tuple:
    code, lines, errs = await call(cmd, apart=True)
    if code:
        return None, first_line("\n".join(errs + lines)) or f"exit {code}"
    try:
        return json.loads("\n".join(lines)), None
    except ValueError as e:
        return None, f"{noun} did not read as JSON: {e}"


def log(config, preview: Preview, outcome: Outcome, cmds: list) -> None:
    path = log_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "action": preview.action,
        "target": preview.target,
        "before": preview.before,
        "after": outcome.after if outcome.after is not None else preview.after,
        "argv": cmds,
        "exit": outcome.code,
    }
    if preview.data.get("text"):
        entry["text"] = preview.data["text"]
    if not outcome.ok:
        entry["error"] = next((line for line in reversed(outcome.lines) if line.strip()), "failed")
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, default=str) + "\n")


def dig(value: dict, path: list):
    for key in path:
        value = value[key]
    return value


def flipped(value: dict, path: list) -> dict:
    out = copy.deepcopy(value)
    node = out
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = not node[path[-1]]
    return out


async def read_item(config) -> tuple:
    return await read_json(argv(ITEM, config.factory), "the item")


async def plan_switch(config, path: list) -> Preview:
    dotted = "factory.live" if path == ["live"] else ".".join(path)
    item, err = await read_item(config)
    if err:
        return Preview("switch", f"switch {dotted}", dotted, "", error=err)
    value = item.get("value") or {}
    try:
        on = dig(value, path)
    except (KeyError, TypeError):
        return Preview("switch", f"switch {dotted}", dotted, "", error=f"no {dotted} in the Edge Config item factory")
    if not isinstance(on, bool):
        return Preview("switch", f"switch {dotted}", dotted, "", error=f"{dotted} is {on!r}, not true or false")
    word = "pause" if on else "resume"
    lane = path[1] if len(path) == 3 else None
    if path == ["live"]:
        effect = ["The next tick logs off and starts nothing." if on else "The next tick may start runs again.", "Live runs go to their end."]
    else:
        effect = [
            f"The next tick starts nothing on lane {lane}. Other lanes go on." if on else f"The next tick may start runs on lane {lane} again.",
            "Live runs go to their end.",
        ]
    shown = [argv(ITEM, config.factory), argv(PATCH, config.factory, input="<file>")]
    preview = Preview(
        word,
        f"{word} {dotted}",
        dotted,
        word,
        before=on,
        after=not on,
        rows=effect,
        argvs=shown,
        data={"value": value, "path": path, "new": flipped(value, path)},
    )
    preview.perform = lambda p, on_line: run_switch(config, p)
    return preview


async def run_switch(config, preview: Preview) -> tuple:
    item, err = await read_item(config)
    cmds = [argv(ITEM, config.factory)]
    if err:
        return Outcome(False, [f"re-read failed, nothing written: {err}"]), cmds
    if item.get("value") != preview.data["value"]:
        return Outcome(False, ["the item changed since this dialog opened; nothing written", f"now: {json.dumps(item.get('value'))}"]), cmds
    body = {"items": [{"operation": "update", "key": "factory", "value": preview.data["new"]}]}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(body, f)
    try:
        cmd = argv(PATCH, config.factory, input=f.name)
        cmds.append(cmd)
        code, lines, _ = await call(cmd)
    finally:
        os.unlink(f.name)
    return Outcome(code == 0, lines, code, after=preview.after), cmds


async def task_ids(cmd: list, noun: str) -> tuple:
    ids, cmds = set(), []
    while cmd:
        if len(cmds) == PAGES:
            return None, cmds, f"{noun} runs past {PAGES} pages"
        cmds.append(cmd)
        listing, err = await read_json(cmd, noun)
        if err:
            return None, cmds, err
        ids |= {(t.get("message") or {}).get("id") for t in listing.get("tasks", [])}
        cmd = next_after(cmd, listing)
    return ids, cmds, None


def listing(state: str) -> Callable:
    async def ids(config) -> tuple:
        return await task_ids(argv(LISTING, config.factory, state=state), f"the {state} list")

    return ids


async def plan_unblock(config, task: dict | None) -> Preview:
    if not task:
        return Preview("unblock", "unblock", "", "unblock", error="no task here: put the cursor on a blocked task in tasks, pieces or stages")
    name, tid = task.get("name") or task["id"], task["id"]
    if task.get("state") != "blocked":
        return Preview("unblock", f"unblock {name}", name, "unblock", error=f"{name} is {task.get('state') or 'not blocked'}, not blocked")
    reset = task.get("runs", 0) >= task.get("tries", 2)
    rows = [
        f"{name}   blocked   try {task.get('runs', 0)} of {task.get('tries', 2)}",
        task.get("reason") or "",
        *([last_said(task)] if last_said(task) else []),
        AFTER + (" Tries go back to 0." if reset else ""),
    ]
    shown = [argv(REPLY, config.factory, task=tid)] + ([argv(RESET, config.factory, task=tid)] if reset else []) + [argv(UNBLOCK, config.factory, task=tid)]
    preview = Preview(
        "unblock",
        f"unblock {name}",
        name,
        "unblock",
        before=f"runs {task.get('runs', 0)}" if reset else "blocked",
        after="runs 0" if reset else "ready",
        rows=rows,
        argvs=shown,
        data={"task": tid, "reset": reset},
        reply=True,
    )
    preview.perform = lambda p, on_line: run_task(config, p, "blocked", lambda: steps(config, p, UNBLOCK))
    return preview


async def plan_reopen(config, task: dict | None) -> Preview:
    if not task:
        return Preview("reopen", "reopen", "", "reopen", error="no task here: put the cursor on a failed task in tasks, pieces or stages")
    name, tid = task.get("name") or task["id"], task["id"]
    if task.get("state") != "failed":
        return Preview("reopen", f"reopen {name}", name, "reopen", error=f"{name} is {task.get('state') or 'not failed'}, not failed")
    # the tick's two-try block takes a task back at once while runs sits at tries
    reset = task.get("runs", 0) >= task.get("tries", 2)
    rows = [
        f"{name}   failed   try {task.get('runs', 0)} of {task.get('tries', 2)}",
        task.get("reason") or "",
        *([last_said(task)] if last_said(task) else []),
        AFTER + (" Tries go back to 0." if reset else ""),
    ]
    if budget_rest(task.get("budget"), time.time()):
        rows.append(LIFTS_REST)
    shown = [argv(REPLY, config.factory, task=tid)] + ([argv(RESET, config.factory, task=tid)] if reset else []) + [argv(REOPEN, config.factory, task=tid)]
    preview = Preview(
        "reopen",
        f"reopen {name}",
        name,
        "reopen",
        before=f"runs {task.get('runs', 0)}" if reset else "failed",
        after="runs 0" if reset else "ready",
        rows=rows,
        argvs=shown,
        data={"task": tid, "reset": reset},
        reply=True,
    )
    preview.perform = lambda p, on_line: run_task(config, p, "failed", lambda: steps(config, p, REOPEN))
    return preview


def steps(config, preview: Preview, verb: list) -> list:
    tid = preview.data["task"]
    return (
        ([(argv(REPLY, config.factory, task=tid), preview.data["text"])] if preview.data.get("text") else [])
        + ([(argv(RESET, config.factory, task=tid), None)] if preview.data["reset"] else [])
        + [(argv(verb, config.factory, task=tid), None)]
    )


async def run_task(config, preview: Preview, state: str, todo: Callable) -> tuple:
    ids, cmds, err = await listing(state)(config)
    if err:
        return Outcome(False, [f"re-read failed, nothing written: {err}"]), cmds
    if preview.data["task"] not in ids:
        return Outcome(False, [f"{preview.target} is no longer {state}; nothing written"]), cmds
    lines = []
    for cmd, text in todo():
        cmds.append(cmd)
        code, out, _ = await call(cmd, stdin=text)
        lines += [f"$ {shlex.join(cmd)}"] + [said(x) for x in out]
        if code:
            return Outcome(False, lines, code), cmds
    return Outcome(True, lines, 0, after=preview.after), cmds


async def plan_reply(config, task: dict | None) -> Preview:
    if not task:
        return Preview("reply", "reply", "", "reply", error="no task here: put the cursor on a task row in tasks, needs you, feed or replies")
    name, tid = task.get("name") or task["id"], task["id"]
    rows = [
        f"{name}   {task.get('state') or '-'}",
        *([last_said(task)] if last_said(task) else []),
        "After: the reply is on the task's thread. Nothing else changes: no task is unblocked, reopened or claimed.",
    ]
    preview = Preview(
        "reply",
        f"reply on {name}",
        name,
        "reply",
        rows=rows,
        argvs=[argv(REPLY, config.factory, task=tid)],
        data={"task": tid},
        reply=True,
        text_hint="the reply; enter is a new line, tab moves on",
        text_error=lambda text: None if text else "write the reply first",
    )
    preview.perform = lambda p, on_line: run_reply(config, p)
    return preview


async def run_reply(config, preview: Preview) -> tuple:
    cmd = argv(REPLY, config.factory, task=preview.data["task"])
    code, out, _ = await call(cmd, stdin=preview.data["text"])
    return Outcome(code == 0, [f"$ {shlex.join(cmd)}"] + [said(x) for x in out], code), [cmd]


def reason_error(text: str) -> str | None:
    if not text:
        return "write the reason first"
    # the reason is an argument, and vercel board tasks cancel has no stdin form
    return "a reason cannot start with -: vercel would read it as a flag" if text.startswith("-") else None


async def plan_cancel(config, task: dict | None) -> Preview:
    if not task:
        return Preview("cancel", "cancel", "", "cancel", error="no task here: put the cursor on a task row in tasks, needs you, feed or replies")
    name, tid, state = task.get("name") or task["id"], task["id"], task.get("state") or ""
    if state not in CANCELABLE:
        return Preview(
            "cancel", f"cancel {name}", name, "cancel", error=f"{name} is {state or 'in no state'}: only a task that has not finished can be canceled"
        )
    rows = [
        f"{name}   {state}   try {task.get('runs', 0)} of {task.get('tries', 2)}",
        task.get("reason") or "",
        *([last_said(task)] if last_said(task) else []),
        "After: the task is canceled and any claim on it ends.",
        "fsup stops no run: a sandbox already working on it goes on to its end or its time limit.",
    ]
    preview = Preview(
        "cancel",
        f"cancel {name}",
        name,
        "cancel",
        before=state,
        after="canceled",
        rows=rows,
        argvs=[argv(CANCEL, config.factory, task=tid, text="<reason>")],
        data={"task": tid},
        reply=True,
        text_hint="why, in a line: the board keeps it on the task",
        text_error=reason_error,
    )
    preview.perform = lambda p, on_line: run_task(
        config, p, state, lambda: [(argv(CANCEL, config.factory, task=tid, text=" ".join(p.data["text"].split())), None)]
    )
    return preview


def plan_hard_stop(config, live: list, factory_live: bool | None) -> Preview:
    path = (config.actions or {}).get("hard_stop") or ""
    if not path or not Path(path).is_file() or not os.access(path, os.X_OK):
        return Preview("hard stop", "hard stop", "factory", "hard stop", error=f"[actions] hard_stop {path or '(empty)'} is not an executable file")
    rows = [
        "1  turn factory.live off",
        f"2  stop every running or pending sandbox tagged {config.factory.get('tag')}   {len(live)} live",
    ]
    rows += [f"     {b.get('name', ''):<34}{(b.get('tags') or {}).get('job', ''):<16}{(b.get('tags') or {}).get('lane', '')}" for b in live]
    rows += [
        "3  a second pass a few seconds later, for a sandbox created meanwhile",
        "",
        "A stopped run does not finish its task. The script's lines and exit code show here as it runs.",
    ]
    preview = Preview("hard stop", "hard stop", "factory.live", "hard stop", before=factory_live, after=False, rows=rows, argvs=[[path]])
    preview.perform = lambda p, on_line: run_hard_stop(path, on_line)
    return preview


async def run_hard_stop(path: str, on_line: Callable | None) -> tuple:
    code, lines, _ = await call([path], on_line, timeout=600)
    if code:
        lines.append(f"exit {code}: a run is still live or a stop failed")
    return Outcome(code == 0, lines, code, after=False if code == 0 else None), [[path]]


async def perform(config, preview: Preview, on_line: Callable | None = None) -> Outcome:
    outcome, cmds = await preview.perform(preview, on_line)
    log(config, preview, outcome, cmds)
    return outcome
