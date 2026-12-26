import json
import re
import shlex
from collections import Counter
from datetime import datetime

from rich.text import Text

from fsup.flows import text
from fsup.model import Row
from fsup.processes import BAD_RUNS, COUNT, MISSED, bare, own_calls, own_runs, run_list, tick_rows, window, with_agents
from fsup.runner import age
from fsup.sources.base import Source
from fsup.sources.board import one_line
from fsup.sources.ops import epoch
from fsup.sources.processes import (
    EVERY,
    FAR,
    FRESH,
    NEAR,
    RUNS_AGE,
    SLOW,
    STATE_COLOR,
    attempt,
    calls_argv,
    commands,
    more_runs,
    processes_gate,
    read,
    runs_argv,
    scope_of,
    tail_argv,
)
from fsup.sources.spend import count, money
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
RUN_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
CLOCK = "%b %d %H:%M"


def trace_argv(run: str, vercel: str, scope: str) -> list:
    return ["vercel", "agent-runs", "trace", run, "-p", vercel, "--scope", scope, "--json"]


def local(at: float | None, form: str = CLOCK) -> str:
    return datetime.fromtimestamp(at).strftime(form) if at else "-"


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
    if said["note"]:
        return {"field": name, "value": said["note"]}
    if said["ok"] is not None:
        verdict = "good" if said["ok"] else "bad"
    else:
        verdict = "missed" if name == "monitor" and said["result"] == MISSED else "unclear" if said["last"] else "silent"
    result = said["result"] or (f"no call in {age(said['silent'])}" if said["silent"] else "no result" if name == "ticks" else "no status")
    # a flow's time is its mark's, not the time of what its units say
    return {"field": name, "verdict": verdict, "value": result + (f", {age(now - said['last'])} ago" if said["last"] and name != "flow" else "")}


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
        ("every", age(every) if every else None if raw["schedule"] or raw["kind"] == "lane" else "on request"),
        ("next", cells["next"]),
        ("cost", None if cells["cost"] is None else f"{money(cells['cost'])} in 24h"),
        ("path", raw["path"]),
        ("slug", raw["monitor"]),
    ]
    out = [Row(cells={"field": k, "value": v}, raw=raw, command=signal_commands(row)) for k, v in pairs if v]
    for shown in out:
        if shown.cells["field"] == "state":
            shown.flag, shown.flag_key = row.flag, row.flag_key
    for name, got in raw["reads"].items():
        said, paths = raw["signals"].get(name), got.get("paths")
        own = {"id": raw["id"], "signal": name, **(said or {}), **got}
        block = [{"field": "switch", "verdict": ON[on], "value": entry} for entry, on in (paths or {}).items()]
        block = block or [signal_cells(name if paths is None else "switch", said, got["error"], raw["at"])]
        block += [{"field": "mark", "value": f"{mark}: {text(value)}"} for mark, value in got.get("marks", {}).items()]
        out += [Row(cells=part, raw=own, command=got["command"]) for part in block]
        out += [Row(cells={"field": "command", "value": command}, raw=own, command=command) for command in (got["command"] or "").splitlines()]
    for shown in out:
        shown.key = row.key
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
            cells={"time": local(epoch(at), form), "status": int(status) if status.isdigit() else None, "count": n},
            raw={"timestamp": at, "httpStatus": status, "count": n},
            command=command,
        )
        for (at, status), n in sorted(seen.items(), reverse=True)
    ]


def run_rows(raw: dict, scope: str, text: str) -> list:
    def started(r: dict) -> float:
        return epoch(r.get("startedAt") or r.get("createdAt")) or 0

    rows = []
    for r in sorted(own_runs(raw["runs"], run_list(text)), key=started, reverse=True):
        at, used = started(r), r.get("usage") or {}
        cells = {
            "start": local(at),
            "age": age(raw["at"] - at) if at else "-",
            "turns": r.get("turns"),
            "tokens": used.get("totalTokens"),
            "cost": used.get("costUsd"),
            "origin": (r.get("provenance") or {}).get("origin"),
            # ids made on one day start alike, so a long one keeps its end
            "run": r["id"] if len(r["id"]) <= 16 else f"…{r['id'][-8:]}",
        }
        command = shlex.join(trace_argv(r["id"], raw["vercel"], scope))
        rows.append(Row(cells=cells, key=("run", r["id"]), raw=r, command=command, links={"process": raw["id"]}))
    return rows


def ended(tick: dict) -> str:
    if tick.get("ok") is False:
        return f"rc {tick['rc']}" if tick.get("rc") else "failed"
    return "ok" if tick.get("ok") is True else "-"


def tick_table(command: str, text: str) -> list:
    rows = []
    for r in sorted(tick_rows(text), key=lambda r: r["start"], reverse=True):
        events = r.get("events") or []
        cells = {
            "start": local(r["start"]),
            "took": age(r["secs"]) if r.get("secs") is not None else "-",
            "ended": ended(r),
            "cost": r.get("cost"),
            "turns": r.get("turns"),
            "events": one_line(", ".join(map(str, events)) if isinstance(events, list) else events),
            "result": one_line(r.get("result")),
        }
        rows.append(Row(cells=cells, raw=r, command=command))
    return rows


async def ran(runner, raw: dict, scope: str) -> list | str:
    argv = runs_argv(raw["vercel"], scope)
    got, error = attempt(await read(runner, argv, RUNS_AGE, more_runs), run_rows, raw, scope)
    return error or got or note("no runs in the last 24h", shlex.join(argv))


async def called(runner, row: Row, rows: list, config) -> list | str:
    raw = row.raw
    listed = {(r.raw["vercel"], bare(r.raw["path"])) for r in rows if r.raw.get("path")}
    for span, max_age, form in ((NEAR, FRESH, "%H:%M"), (FAR, SLOW, CLOCK)):
        argv = calls_argv([p["vercel"] for p in config.projects], scope_of(config), *span)
        seen, error = attempt(await read(runner, argv, max_age), window)
        if error:
            return error
        mine = own_calls(raw["vercel"], raw["path"], seen, listed)
        if mine:
            return call_rows(mine, form, shlex.join(argv))
    return note(f"no calls in the last {NEAR[0]} or {FAR[0]}", signal_commands(row))


async def activity_gate(runner, ctx, config):
    row, rows = await selected(runner, ctx, config)
    if not row:
        return rows
    raw = row.raw
    if raw["kind"] == "lane":
        return note("no calls: the floor window has the lane's work", signal_commands(row))
    if raw["file"]:
        argv = tail_argv(raw["file"])
        got, error = attempt(await read(runner, argv, FRESH), tick_table, shlex.join(argv))
        return error or got
    parts = [await ran(runner, raw, scope_of(config))] if raw["runs"] else []
    parts += [await called(runner, row, rows, config)] if raw["path"] else []
    if not parts:
        return note(f"no calls: {raw['kind']} " + (f"every {age(raw['every'])}" if raw["every"] else "on request"), signal_commands(row))
    errors = [part for part in parts if isinstance(part, str)]
    if len(errors) == len(parts):
        return errors[0]
    parts = [note(f"read failed: {part}") if isinstance(part, str) else part for part in parts]
    return parts[0] if len(parts) == 1 else [*parts[0], *note("calls", parts[1][0].command), *parts[1]]


def call_line(c: dict) -> Text:
    status = c["status"]
    color = P["dim"] if status is None else P["red"] if status >= 400 else P["green"]
    return line((c["time"], 14, P["sub"]), ("-" if status is None else status, 8, color), (c["count"], 0, P["text"]))


def run_line(c: dict, picked: bool) -> Text:
    mark = ("▸" if picked else "", 2, P["mauve"])
    spent = (count(c["turns"]), 6, P["text"]), (count(c["tokens"]), 11, P["sub"]), (money(c["cost"], 4), 9, P["teal"])
    return line(mark, (c["start"], 13, P["sub"]), (c["age"], 8, P["text"]), *spent, (c["origin"] or "-", 9, P["sub"]), (c["run"], 0, P["dim"]))


def tick_line(c: dict, wide: int) -> Text:
    color = {"ok": P["green"], "-": P["dim"]}.get(c["ended"], P["red"])
    spent = (money(c["cost"]), 8, P["teal"]), (count(c["turns"]), 6, P["text"])
    told = (c["events"] or "-", wide, P["sub"]), (c["result"], 0, P["text"])
    return line((c["start"], 13, P["sub"]), (c["took"], 7, P["text"]), (c["ended"], 8, color), *spent, *told)


def render_activity(rows: list, opts: dict, ctx, width: int) -> Text:
    first, wide = rows[0].cells if rows else {}, max([len(r.cells.get("events", "")) for r in rows] + [6]) + 2
    if "line" in first:
        lines = []
    elif "run" in first:
        lines = [head(("", 2), ("START", 13), ("AGE", 8), ("TURNS", 6), ("TOKENS", 11), ("COST", 9), ("ORIGIN", 9), ("RUN", 0))]
    elif "ended" in first:
        lines = [head(("START", 13), ("TOOK", 7), ("END", 8), ("COST", 8), ("TURNS", 6), ("EVENTS", wide), ("RESULT", 0))]
    else:
        lines = [head(("TIME", 14), ("STATUS", 8), ("COUNT", 0))]
    for r in rows:
        c = r.cells
        if "line" in c:
            lines.append(line((c["line"], 0, P["dim"])))
        elif "run" in c:
            lines.append(run_line(c, r.key == ("run", ctx.run)))
        else:
            lines.append(tick_line(c, wide) if "ended" in c else call_line(c))
    return Text("\n").join(lines)


def took(part: dict) -> str:
    start, end = epoch(part.get("startedAt")), epoch(part.get("completedAt"))
    if not start or not end:
        return "-"
    return f"{(end - start) * 1000:.0f}ms" if end - start < 1 else f"{end - start:.1f}s" if end - start < 60 else age(end - start)


def trace_rows(run: str, command: str, text: str) -> list:
    data = json.loads(text)
    trace = data.get("trace") if isinstance(data, dict) else None
    turns = (trace.get("eve") or {}).get("turns") if isinstance(trace, dict) else None
    if not isinstance(turns, list):
        raise ValueError("vercel agent-runs trace: no turns list")
    about, starts = trace.get("metadata") or {}, [at for t in turns if (at := epoch(t.get("startedAt")))]
    costs = [t["costUsd"] for t in turns if t.get("costUsd") is not None]
    cells = {"agent": about.get("agentName"), "model": about.get("model"), "start": local(min(starts, default=None)), "turns": len(turns)}
    cells["cost"] = sum(costs) if costs else None
    out = [Row(cells=cells, key=("run", run), raw=about)]
    for n, t in enumerate(turns, 1):
        tokens = (t.get("usage") or {}).get("totalTokens")
        out.append(Row(cells={"turn": n, "status": t.get("status"), "took": took(t), "tokens": tokens, "cost": t.get("costUsd")}, raw=t))
        out += [Row(cells={"tool": c.get("name"), "status": c.get("status"), "took": took(c)}, raw=c) for c in t.get("toolCalls") or []]
    if (data.get("meta") or {}).get("contentOmitted"):
        out += note("message text is not in the trace")
    for row in out:
        row.command = command
    return out


async def trace_gate(runner, ctx, config):
    if not RUN_ID.fullmatch(ctx.run):
        return note(f"not a run id: {one_line(ctx.run)}")
    owner = next((p for project in config.projects for p in with_agents(project, []) if p.id == ctx.process and p.runs), None)
    if not owner:
        return note(f"{ctx.process} has no agent runs")
    argv = trace_argv(ctx.run, owner.vercel, scope_of(config))
    got, error = attempt(await read(runner, argv, FRESH), trace_rows, ctx.run, shlex.join(argv))
    return error or got


def part_line(c: dict, wide: int) -> Text:
    failed = c["status"] in BAD_RUNS
    how = (c["status"] or "-", 11, P["red"] if failed else P["green"] if c["status"] == "completed" else P["yellow"]), (c["took"], 8, P["text"])
    if "tool" in c:
        return line(("", 2, None), (c["tool"] or "-", wide, P["red"] if failed else P["text"]), *how)
    return line((f"turn {c['turn']}", 9, f"bold {P['blue']}"), *how, (f"{count(c['tokens'])} tokens  ", 0, P["sub"]), (money(c["cost"], 4), 0, P["teal"]))


def render_trace(rows: list, opts: dict, ctx, width: int) -> Text:
    wide, lines = max((len(r.cells.get("tool") or "") for r in rows), default=0) + 2, []
    for r in rows:
        c = r.cells
        if "line" in c:
            lines.append(line((c["line"], 0, P["dim"])))
        elif "agent" in c:
            turns = f"{c['turns']} turn{'' if c['turns'] == 1 else 's'}  "
            about = (f"{c['agent'] or '-'}  ", 0, f"bold {P['text']}"), (f"{c['model'] or '-'}  {c['start']}  ", 0, P["sub"])
            lines.append(line(*about, (turns, 0, P["text"]), (money(c["cost"], 4), 0, P["teal"])))
        else:
            lines.append(part_line(c, wide))
    return Text("\n").join(lines)


SOURCES = {
    "process": Source(
        name="process",
        what="the selected process: why its state, signal by signal",
        commands=commands(OWN),
        every=EVERY,
        parse=lambda outputs, ctx, opts, config: [],
        render=render_process,
        follows=("process",),
        gate=process_gate,
    ),
    "activity": Source(
        name="activity",
        what="runs, ticks and calls of the selected process",
        commands=[calls_argv([OWN], "{scope}", *NEAR), calls_argv([OWN], "{scope}", *FAR), runs_argv(OWN, "{scope}"), tail_argv("<file>")],
        every=EVERY,
        parse=lambda outputs, ctx, opts, config: [],
        render=render_activity,
        follows=("process",),
        gate=activity_gate,
    ),
    "trace": Source(
        name="trace",
        what="the selected agent run: its turns and tool calls",
        commands=[trace_argv("{run}", OWN, "{scope}")],
        every=EVERY,
        parse=lambda outputs, ctx, opts, config: [],
        render=render_trace,
        follows=("run", "process"),
        gate=trace_gate,
    ),
}
