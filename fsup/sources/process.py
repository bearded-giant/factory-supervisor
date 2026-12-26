import shlex
from collections import Counter
from datetime import datetime

from rich.text import Text

from fsup.model import Row
from fsup.processes import COUNT, MISSED, bare, own_calls, window
from fsup.runner import age
from fsup.sources.base import Source
from fsup.sources.ops import epoch
from fsup.sources.processes import (
    EVERY,
    FAR,
    FRESH,
    NEAR,
    SLOW,
    STATE_COLOR,
    attempt,
    calls_argv,
    crons_argv,
    health_argv,
    item_argv,
    monitors_argv,
    processes_gate,
    read,
    runs_argv,
    scope_of,
    tail_argv,
)
from fsup.theme import P, head, line

# naming the process in a command is what makes a pane with none selected ask for one
OWN = "<project of {process}>"
VERDICT_COLOR = {
    "good": P["green"],
    "bad": P["red"],
    "missed": P["yellow"],
    "no signal": P["peach"],
    "on": P["green"],
    "off": P["dim"],
    "not found": P["peach"],
}
ON = {True: "on", False: "off", None: "not found"}


def note(text: str, command: str | None = None) -> list:
    return [Row(cells={"line": text}, command=command)]


def signal_commands(row: Row) -> str:
    return "\n".join(r["command"] for r in row.raw["reads"].values() if r["command"])


async def selected(runner, ctx, config) -> tuple:
    rows = await processes_gate(runner, ctx, config)
    if isinstance(rows, str):
        return None, rows
    row = next((r for r in rows if r.key == ("process", ctx.process)), None)
    if row:
        return row, rows
    # a project whose cron list failed may well have this cron
    unread = next((r.raw["error"] for r in rows if not r.key and ctx.process.startswith(f"{r.raw['group']}/")), None)
    return None, unread or note(f"no process {ctx.process}", rows[0].command if rows else None)


def signal_cells(name: str, said: dict | None, error: str | None, now: float) -> dict:
    if not said:
        return {"field": name, "verdict": "no signal", "value": error}
    if said["ok"] is not None:
        verdict = "good" if said["ok"] else "bad"
    else:
        verdict = "missed" if name == "monitor" and said["result"] == MISSED else "unclear" if said["last"] else "silent"
    result = said["result"] or (f"no call in {age(said['silent'])}" if said["silent"] else "no result" if name == "ticks" else "no status")
    return {"field": name, "verdict": verdict, "value": result + (f", {age(now - said['last'])} ago" if said["last"] else "")}


async def process_gate(runner, ctx, config):
    row, rows = await selected(runner, ctx, config)
    if not row:
        return rows
    raw, cells, every = row.raw, row.cells, row.raw["every"]
    pairs = [
        ("process", raw["id"]),
        ("kind", raw["kind"]),
        ("state", cells["state"]),
        ("why", raw["why"]),
        ("schedule", raw["schedule"]),
        ("every", age(every) if every else None if raw["schedule"] else "on request"),
        ("next", cells["next"]),
        ("path", raw["path"]),
        ("slug", raw["monitor"]),
    ]
    out = [Row(cells={"field": k, "value": v}, raw=raw, command=signal_commands(row)) for k, v in pairs if v]
    # one key a pane: a refresh moves the cursor to the first row that has the key it was on
    out[0].key = row.key
    for shown in out:
        if shown.cells["field"] == "state":
            shown.flag, shown.flag_key = row.flag, row.flag_key
    for name, got in raw["reads"].items():
        said, paths = raw["signals"].get(name), got.get("paths")
        own = {"id": raw["id"], "signal": name, **(said or {}), **got}
        block = [{"field": "switch", "verdict": ON[on], "value": entry} for entry, on in (paths or {}).items()]
        block = block or [signal_cells(name if paths is None else "switch", said, got["error"], raw["at"])]
        out += [Row(cells=part, raw=own, command=got["command"]) for part in block]
        if got["command"]:
            out.append(Row(cells={"field": "command", "value": got["command"]}, raw=own, command=got["command"]))
    return out


def render_process(rows: list, opts: dict, ctx, width: int) -> Text:
    if rows and "line" in rows[0].cells:
        return line((rows[0].cells["line"], 0, P["dim"]))
    lines = [head(("FIELD", 11), ("VALUE", 0))]
    for r in rows:
        k, v, verdict = r.cells["field"], r.cells["value"], r.cells.get("verdict")
        if verdict:
            lines.append(line((k, 11, f"bold {P['blue']}"), (f"{verdict}: ", 0, VERDICT_COLOR.get(verdict, P["sub"])), (v, 0, P["text"])))
            continue
        style = f"bold {P['text']}" if k == "process" else STATE_COLOR[v] if k == "state" else P["dim"] if k == "command" else P["sub"]
        lines.append(line((k, 11, P["dim"]), (v, 0, style)))
    return Text("\n").join(lines)


def call_rows(mine: list, form: str, command: str) -> list:
    seen = Counter()
    for c in mine:
        seen[(c["timestamp"], str(c["httpStatus"]))] += c[COUNT]
    return [
        Row(
            cells={"time": datetime.fromtimestamp(epoch(at)).strftime(form), "status": int(status) if status.isdigit() else None, "count": n},
            raw={"timestamp": at, "httpStatus": status, "count": n},
            command=command,
        )
        for (at, status), n in sorted(seen.items(), reverse=True)
    ]


async def activity_gate(runner, ctx, config):
    row, rows = await selected(runner, ctx, config)
    if not row:
        return rows
    raw = row.raw
    if not raw["path"]:
        return note(f"no calls: {raw['kind']} " + (f"every {age(raw['every'])}" if raw["every"] else "on request"), signal_commands(row))
    listed = {(r.raw["vercel"], bare(r.raw["path"])) for r in rows if r.raw.get("path")}
    for span, max_age, form in ((NEAR, FRESH, "%H:%M"), (FAR, SLOW, "%b %d %H:%M")):
        argv = calls_argv([p["vercel"] for p in config.projects], scope_of(config), *span)
        seen, error = attempt(await read(runner, argv, max_age), window)
        if error:
            return error
        mine = own_calls(raw["vercel"], raw["path"], seen, listed)
        if mine:
            return call_rows(mine, form, shlex.join(argv))
    return note(f"no calls in the last {NEAR[0]} or {FAR[0]}", signal_commands(row))


def render_activity(rows: list, opts: dict, ctx, width: int) -> Text:
    if rows and "line" in rows[0].cells:
        return line((rows[0].cells["line"], 0, P["dim"]))
    lines = [head(("TIME", 14), ("STATUS", 8), ("COUNT", 0))]
    for r in rows:
        status = r.cells["status"]
        color = P["dim"] if status is None else P["red"] if status >= 400 else P["green"]
        lines.append(line((r.cells["time"], 14, P["sub"]), ("-" if status is None else status, 8, color), (r.cells["count"], 0, P["text"])))
    return Text("\n").join(lines)


SOURCES = {
    "process": Source(
        name="process",
        what="the selected process: why its state, signal by signal",
        commands=[
            crons_argv(OWN, "{scope}"),
            calls_argv([OWN], "{scope}", *NEAR),
            calls_argv([OWN], "{scope}", *FAR),
            monitors_argv("<org>"),
            health_argv("<host><path>"),
            runs_argv(OWN, "{scope}"),
            tail_argv("<file>"),
            item_argv("<edge_config>", "<item>", "{scope}"),
        ],
        every=EVERY,
        parse=lambda outputs, ctx, opts, config: [],
        render=render_process,
        follows=("process",),
        gate=process_gate,
    ),
    "activity": Source(
        name="activity",
        what="calls of the selected process, newest first",
        commands=[calls_argv([OWN], "{scope}", *NEAR), calls_argv([OWN], "{scope}", *FAR)],
        every=EVERY,
        parse=lambda outputs, ctx, opts, config: [],
        render=render_activity,
        follows=("process",),
        gate=activity_gate,
    ),
}
