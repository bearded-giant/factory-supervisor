import asyncio
import shlex
import time

from rich.text import Text

from fsup.model import Row
from fsup.processes import GRACE, calls, cron_processes, crons, monitor, process_rows
from fsup.runner import first_line
from fsup.sources.base import Source
from fsup.sources.spend import money
from fsup.theme import FLAG_COLOR, P, head, line

EVERY = 60
# the same share of the interval a Feed allows: a read kept for all of it would serve two polls
FRESH = EVERY * 0.9
SLOW = 600.0
NEAR = ("30m", "1m")
FAR = ("3d", "1h")
NO_ROWS = "no [[project]] in config.toml, or none of them has a cron"
COLUMNS = ("group", "name", "kind", "state", "last", "result", "every", "next", "cost", "waits")
ORDER = {"failed": 0, "late": 1}
STATE_COLOR = {"failed": P["red"], "late": P["yellow"], "ok": P["green"], "idle": P["sub"], "off": P["dim"], "unknown": P["peach"]}


def crons_argv(vercel: str, scope: str) -> list:
    return ["vercel", "crons", "list", "-p", vercel, "--scope", scope, "--json"]


def calls_argv(vercels: list, scope: str, since: str, granularity: str) -> list:
    groups = [tok for name in ("projectName", "requestPath", "httpStatus") for tok in ("--group-by", name)]
    named = " OR ".join(f'projectName:"{name}"' for name in vercels)
    window = ["--since", since, "--granularity", granularity, *groups, "-q", f'clientUserAgent:"vercel-cron/1.0" AND ({named})', "-n", "100", "--json"]
    return ["vercel", "metrics", "vercel.function_invocation.count", "--all", "--scope", scope, *window]


def monitors_argv(org: str) -> list:
    return ["sentry", "monitor", "list", f"{org}/*", "--json", "--fresh"]


def scope_of(config) -> str:
    return config.processes.get("scope") or config.factory["scope"]


async def read(runner, argv: list, max_age: float):
    result = await runner.run(argv, max_age)
    # the runner keeps a failed read as long as a good one, and ten minutes is too long to show it
    return await runner.run(argv, FRESH) if result.code else result


def attempt(result, reader, *args) -> tuple:
    if result.code:
        return None, first_line(result.stderr) or f"exit {result.code}"
    try:
        return reader(*args, result.stdout), None
    except Exception as e:  # pylint: disable=broad-exception-caught
        return None, f"parse: {e}"


def listed(project: dict, text: str) -> list:
    return cron_processes([project], {project["vercel"]: crons(text)})


def unlisted(project: dict, error: str) -> Row:
    cells = {**dict.fromkeys(COLUMNS, ""), "group": project["name"], "kind": "cron", "state": "unknown", "cost": None, "waits": error}
    return Row(cells=cells, raw={"group": project["name"], "vercel": project["vercel"], "error": error})


async def processes_gate(runner, ctx, config):
    projects, scope, org = config.projects, scope_of(config), config.processes.get("sentry")
    if not projects:
        return []
    grace = config.processes.get("grace", GRACE)
    vercels = [p["vercel"] for p in projects]
    wanted = [(crons_argv(name, scope), SLOW) for name in vercels]
    wanted += [(calls_argv(vercels, scope, *NEAR), FRESH), (calls_argv(vercels, scope, *FAR), SLOW)]
    wanted += [(monitors_argv(org), FRESH)] if org else []
    results = await asyncio.gather(*(read(runner, argv, max_age) for argv, max_age in wanted))
    lists = [attempt(result, listed, project) for project, result in zip(projects, results)]
    found = [p for own, _ in lists for p in own or []]
    windows = [(r.stdout, attempt(r, lambda text: calls(found, text, None, grace))[1]) for r in results[len(projects) :][:2]]
    checked, sentry_error = attempt(results[-1], monitor, found) if org else (None, None)
    errors = [e for _, e in lists + windows] + ([sentry_error] if org else [])
    if all(errors):
        return errors[0]
    signals = {"calls": calls(found, *(None if e else text for text, e in windows), grace)}
    if org:
        signals["monitor"] = checked or {}
    now, rows = time.time(), []
    for project, (own, error) in zip(projects, lists):
        rows += [unlisted(project, error)] if error else sorted(process_rows(own, signals, now, grace), key=lambda r: ORDER.get(r.cells["state"], 2))
    for row in rows:
        gone = ["calls"] if row.key and row.raw["id"] not in signals["calls"] else []
        gone += ["sentry"] if sentry_error and row.raw.get("monitor") else []
        if gone and not row.cells["waits"]:
            row.cells["waits"] = f"no signal: {', '.join(gone)}"
        row.command = "\n".join(shlex.join(argv) for argv, _ in wanted)
    return rows


def render_processes(rows: list, opts: dict, ctx, width: int) -> Text:
    if not rows:
        return head((NO_ROWS, 0))
    body = [[money(r.cells[c]) if c == "cost" else r.cells[c] or "-" for c in COLUMNS[:-1]] + [r.cells["waits"]] for r in rows]
    widths = [max(len(title), *(len(cells[i]) for cells in body)) + 2 for i, title in enumerate(COLUMNS)]
    widths[-1] = 0
    out = [head(("", 2), *zip([title.upper() for title in COLUMNS], widths))]
    for r, cells in zip(rows, body):
        color = STATE_COLOR[r.cells["state"]]
        styles = [P["sub"], f"bold {P['text']}", P["dim"], color, P["text"], P["sub"], P["sub"], P["sub"], P["teal"], FLAG_COLOR.get(r.flag, P["dim"])]
        mark = ("!", 2, FLAG_COLOR[r.flag]) if r.flag else ("", 2, None)
        out.append(line(mark, *zip(cells, widths, styles)))
    return Text("\n").join(out)


SOURCES = {
    "processes": Source(
        name="processes",
        what="each cron's state, last run, result and next run, by project",
        commands=[
            crons_argv("<project>", "{scope}"),
            calls_argv(["<project>"], "{scope}", *NEAR),
            calls_argv(["<project>"], "{scope}", *FAR),
            monitors_argv("<org>"),
        ],
        every=EVERY,
        parse=lambda outputs, ctx, opts, config: [],
        render=render_processes,
        gate=processes_gate,
    ),
}
