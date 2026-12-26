import asyncio
import json
import re
import shlex
import time
from dataclasses import replace

from rich.text import Text

from fsup.config import FACTORY
from fsup.flows import flow_age, flow_argv, flow_data, flow_signal
from fsup.model import Context, Row
from fsup.processes import (
    GRACE,
    Signal,
    calls,
    cron_processes,
    crons,
    health,
    item_value,
    lane_processes,
    lane_rows,
    last_close,
    monitor,
    no_check_in,
    process_rows,
    runs,
    switch_items,
    switch_values,
    switches,
    tick_processes,
    ticks,
    with_agents,
)
from fsup.runner import PAGES, first_line
from fsup.selection import gather
from fsup.sources import board, github, ops, sandboxes
from fsup.sources.base import Source, argvs
from fsup.sources.spend import money
from fsup.theme import FLAG_COLOR, P, head, line

EVERY = 60
# the same share of the interval a Feed allows: a read kept for all of it would serve two polls
FRESH = EVERY * 0.9
SLOW = 600.0
RUNS_AGE = 120.0
RUN_PAGES = 5
NEAR = ("30m", "1m")
FAR = ("3d", "1h")
NO_ROWS = "no [[project]], [[tick]] or [limits.lane.*] in config.toml, or no project has a cron or an agent"
NO_ORG = "no sentry in [processes]"
HTTP_ERROR = re.compile(r"returned error: (\d+)")
COLUMNS = ("group", "name", "kind", "state", "last", "result", "waits", "every", "next", "cost")
# a longer text, an error or a switch path, moves the rest of its own row and no other
WAITS_WIDTH = 25
ORDER = {"failed": 0, "late": 1, "off": 3}
STATE_COLOR = {"failed": P["red"], "late": P["yellow"], "ok": P["green"], "idle": P["sub"], "off": P["dim"], "unknown": P["peach"]}
# what the factory's own panes read: the same commands, so the runner answers a lane and a pane with one call
LANE_READS = {
    "runs": sandboxes.SOURCES["sandboxes"],
    "pulls": github.SOURCES["prs"],
    "board": board.SOURCES["tasks"],
    "switch": ops.SOURCES["switches"],
    "tick": ops.SOURCES["ticks"],
}


def crons_argv(vercel: str, scope: str) -> list:
    return ["vercel", "crons", "list", "-p", vercel, "--scope", scope, "--json"]


def calls_argv(vercels: list, scope: str, since: str, granularity: str) -> list:
    groups = [tok for name in ("projectName", "requestPath", "httpStatus") for tok in ("--group-by", name)]
    named = " OR ".join(f'projectName:"{name}"' for name in vercels)
    window = ["--since", since, "--granularity", granularity, *groups, "-q", f'clientUserAgent:"vercel-cron/1.0" AND ({named})', "-n", "100", "--json"]
    return ["vercel", "metrics", "vercel.function_invocation.count", "--all", "--scope", scope, *window]


def monitors_argv(org: str) -> list:
    return ["sentry", "monitor", "list", f"{org}/*", "--json", "--fresh"]


def health_argv(url: str) -> list:
    return ["curl", "-fsS", "-m", "10", url]


def runs_argv(vercel: str, scope: str, cursor: str | None = None) -> list:
    # the CLI refuses --since beside --next: the cursor holds the window
    page = ["--next", cursor] if cursor else ["--since", "24h"]
    return ["vercel", "agent-runs", "list", "-p", vercel, "--scope", scope, *page, "-n", "100", "--json"]


def more_runs(argv: list, stdout: str) -> list | None:
    try:
        cursor = json.loads(stdout)["pagination"]["next"]
    except (ValueError, KeyError, TypeError):
        return None
    return runs_argv(argv[4], argv[6], cursor) if cursor else None


def tail_argv(file: str) -> list:
    return ["tail", "-n", "50", file]


def item_argv(store: str, item: str, scope: str) -> list:
    return ["vercel", "api", f"/v1/edge-config/{store}/item/{item}", "--raw", "--scope", scope]


def commands(project: str) -> list:
    return [
        crons_argv(project, "{scope}"),
        calls_argv([project], "{scope}", *NEAR),
        calls_argv([project], "{scope}", *FAR),
        monitors_argv("<org>"),
        health_argv("<host><path>"),
        runs_argv(project, "{scope}"),
        tail_argv("<file>"),
        item_argv("<edge_config>", "<item>", "{scope}"),
        ["<read of its flow>"],
        *(argv for source in LANE_READS.values() for argv in source.templates({})),
    ]


def scope_of(config) -> str:
    return config.processes.get("scope") or config.factory["scope"]


async def read(runner, argv: list, max_age: float, more=None, pages: int = RUN_PAGES):
    more = more or (lambda argv, stdout: None)
    result, _ = await runner.run_paged(argv, max_age, more, pages)
    # the runner keeps a failed read as long as a good one, and ten minutes is too long to show it
    return (await runner.run_paged(argv, FRESH, more, pages))[0] if result.code else result


def drop_old_pages(runner) -> None:
    # every read gets a new cursor and the runner never forgets a command: the pages would pile up
    for argv in [a for a, hit in runner.cache.items() if "--next" in a and time.time() - hit.at > RUNS_AGE]:
        del runner.cache[argv]


def attempt(result, reader, *args) -> tuple:
    if result.code:
        return None, first_line(result.stderr) or f"exit {result.code}"
    try:
        return reader(*args, result.stdout), None
    except Exception as e:  # pylint: disable=broad-exception-caught
        return None, f"parse: {e}"


def probe(result) -> tuple:
    said = HTTP_ERROR.search(result.stderr) if result.code else None
    if said or result.code == 22:
        return Signal(ok=False, result=said[1] if said else first_line(result.stderr)), None
    return attempt(result, health)


def listed(project: dict, text: str) -> list:
    return cron_processes([project], {project["vercel"]: crons(text)})


def unlisted(project: dict, error: str) -> Row:
    cells = {**dict.fromkeys(COLUMNS, ""), "group": project["name"], "kind": "cron", "state": "unknown", "cost": None, "waits": error}
    return Row(cells=cells, raw={"group": project["name"], "vercel": project["vercel"], "error": error})


def owned_by(config, lists: list) -> list:
    # a cron whose name a tick or a lane also has goes by its path
    taken = {p.id for p in [*tick_processes(config.ticks), *lane_processes(config.limits)]}
    return [with_agents(project, [replace(p, name=p.path) if p.id in taken else p for p in own or []]) for project, (own, _) in zip(config.projects, lists)]


def by_state(row: Row) -> int:
    return ORDER.get(row.cells["state"], 2)


def read_lanes(config, asked: dict, answers: dict, now: float) -> list:
    def parsed(name: str) -> tuple:
        texts = [r.stdout for r in answers[name]]
        first = next((r for r in answers[name] if r.code), answers[name][0])
        return attempt(first, lambda _: LANE_READS[name].parse(texts, Context(), {"_now": now}, config))

    seen = {name: parsed(name) for name in asked}
    good = [name for name, (_, error) in seen.items() if not error]
    tasks, boxes, prs = gather({tuple(argv): r for name in good for argv, r in zip(asked[name], answers[name])}, config)
    got = {"runs": boxes, "pulls": prs, "board": tasks, "switch": seen["switch"][0]}
    got["tick"] = last_close(answers["tick"][0].stdout) if "tick" in good else None
    reads = {
        name: {"command": "\n".join(map(shlex.join, asked[name])), "error": f"read failed: {error}" if error else None} for name, (_, error) in seen.items()
    }
    return sorted(lane_rows(config.limits, {name: got[name] if name in good else None for name in asked}, reads, now), key=by_state)


async def processes_gate(runner, ctx, config):
    projects, jobs, scope = config.projects, tick_processes(config.ticks), scope_of(config)
    owns = {p.id for p in lane_processes(config.limits)}
    if not projects and not jobs and not owns:
        return []
    org = config.processes.get("sentry") if projects else None
    grace = config.processes.get("grace", GRACE)
    vercels = [p["vercel"] for p in projects]
    agents = [p for project in projects for p in with_agents(project, [])]
    probed, traced = [p for p in agents if p.health], {p.vercel: [q for q in agents if q.vercel == p.vercel] for p in agents if p.runs}
    stored = switch_items(projects)
    asked = {name: argvs(source, {}, Context(), config.factory) for name, source in LANE_READS.items()} if owns else {}
    # each read has its own name, so what answers one can never be taken for another
    wanted = {("crons", project["name"]): (crons_argv(project["vercel"], scope), SLOW) for project in projects}
    wanted |= {("calls", "near"): (calls_argv(vercels, scope, *NEAR), FRESH), ("calls", "far"): (calls_argv(vercels, scope, *FAR), SLOW)} if projects else {}
    wanted |= {"monitors": (monitors_argv(org), FRESH)} if org else {}
    wanted |= {("health", p.id): (health_argv(p.health), FRESH) for p in probed}
    wanted |= {("runs", name): (runs_argv(name, scope), RUNS_AGE, more_runs) for name in traced}
    wanted |= {("ticks", job.id): (tail_argv(job.file), FRESH) for job in jobs}
    wanted |= {("item", at): (item_argv(*at, scope), FRESH) for at in stored}
    wanted |= {("lanes", name, n): (argv, FRESH, LANE_READS[name].pages, PAGES) for name in asked for n, argv in enumerate(asked[name])}
    wanted |= {("flow", name): (flow_argv(flow), flow_age(flow)) for name, flow in config.flows.items()}
    results = dict(zip(wanted, await asyncio.gather(*(read(runner, *want) for want in wanted.values()))))
    drop_old_pages(runner)
    lists = [attempt(results["crons", project["name"]], listed, project) for project in projects]
    owned = owned_by(config, lists)
    found = [p for own in owned for p in own]
    windows = [(None, None)] * 2
    if projects:
        windows = [(r.stdout, attempt(r, lambda text: calls(found, text, None, grace))[1]) for r in (results["calls", "near"], results["calls", "far"])]
    monitors = results.get("monitors")
    checked, sentry_error = attempt(monitors, monitor, found) if org else (None, None)
    probes = [probe(results["health", p.id]) for p in probed]
    traces = [attempt(results["runs", name], runs, own) for name, own in traced.items()]
    now = time.time()
    tails = {job.id: attempt(results["ticks", job.id], ticks, now) for job in jobs}
    ticked = {name: said for name, (said, _) in tails.items()}
    stores = {at: attempt(results["item", at], item_value) for at in stored}
    items = {at: value for at, (value, error) in stores.items() if not error}
    lanes = read_lanes(config, asked, {name: [results["lanes", name, n] for n in range(len(asked[name]))] for name in asked}, now) if owns else []
    moving = {name: attempt(results["flow", name], flow_data, flow) for name, flow in config.flows.items()}
    flowing = {config.flows[name]["process"]: flow_signal(config.flows[name], said) for name, (said, _) in moving.items() if said}
    flow_names = {flow["process"]: name for name, flow in config.flows.items()}
    for p in [*found, *jobs]:
        p.flow = flow_names.get(p.id)
    errors = [e for _, e in lists + windows + probes + traces] + ([sentry_error] if org else [])
    if all(errors) and not any(ticked.values()) and not flowing and all(r.cells["state"] == "unknown" for r in lanes):
        return errors[0]
    signals = {"calls": calls(found, *(None if e else text for text, e in windows), grace)}
    if org:
        signals["monitor"] = checked or {}
    signals["health"] = {p.id: said for p, (said, _) in zip(probed, probes)}
    signals["runs"] = {name: said for got, _ in traces for name, said in (got or {}).items()}
    (near, near_error), (_, far_error) = windows
    by_near = calls(found, None if near_error else near, None, grace)
    health_errors, runs_errors = {p.id: e for p, (_, e) in zip(probed, probes)}, {name: e for name, (_, e) in zip(traced, traces)}

    def reads(raw: dict) -> dict:
        got, out = raw["signals"], {}
        if raw["path"]:
            short = raw["id"] in by_near or (near_error and not got["calls"])
            out["calls"] = calls_argv(vercels, scope, *(NEAR if short else FAR)), near_error if short else far_error
        if raw["monitor"]:
            out["monitor"] = (monitors_argv(org), sentry_error) if org else (None, None)
        if raw["health"]:
            out["health"] = health_argv(raw["health"]), health_errors[raw["id"]]
        if raw["runs"]:
            out["runs"] = runs_argv(raw["vercel"], scope), runs_errors[raw["vercel"]]
        if raw["file"]:
            out["ticks"] = tail_argv(raw["file"]), tails[raw["id"]][1]
        if raw["flow"]:
            out["flow"] = flow_argv(config.flows[raw["flow"]]), moving[raw["flow"]][1]
        paths = {}
        for entry in raw["switch"]:
            item = entry.partition(":")[0]
            paths.setdefault(f"switch {item}", []).append(entry)
            out[f"switch {item}"] = item_argv(raw["store"], item, scope), stores[raw["store"], item][1]
        lacks = {name: f"read failed: {error}" if error else None for name, (_, error) in out.items()}
        if raw["monitor"] and not got.get("monitor") and not sentry_error:
            lacks["monitor"] = no_check_in(raw["monitor"], monitors.stdout) if org else NO_ORG
        done = {name: {"command": shlex.join(argv) if argv else None, "error": lacks[name]} for name, (argv, _) in out.items()}
        for name, entries in paths.items():
            done[name]["paths"] = switch_values(raw["store"], entries, items)
        if raw["flow"] and moving[raw["flow"]][0]:
            done["flow"]["marks"] = moving[raw["flow"]][0].marks
        return done

    signals["ticks"], signals["switch"], signals["flow"], rows = ticked, switches(found, items), flowing, []
    for project, own, (_, error) in zip(projects, owned, lists):
        rows += [unlisted(project, error)] if error else []
        own = own + [job for job in jobs if job.group == project["name"]]
        rows += sorted(process_rows(own, signals, now, grace), key=by_state) + (lanes if project["name"] == FACTORY else [])
    names = {project["name"] for project in projects}
    rows += process_rows([job for job in jobs if job.group not in names], signals, now, grace) + ([] if FACTORY in names else lanes)
    for row in rows:
        gone = [name for name, said in row.raw.get("signals", {}).items() if not said and name != "monitor"]
        gone += ["sentry"] if sentry_error and row.raw.get("monitor") else []
        if gone and not row.cells["waits"]:
            row.cells["waits"] = f"no signal: {', '.join(gone)}"
        row.command = "\n".join(shlex.join(argv) for argv, *_ in wanted.values())
        if row.key:
            row.raw.setdefault("reads", reads(row.raw))
    return rows


def render_processes(rows: list, opts: dict, ctx, width: int) -> Text:
    if not rows:
        return head((NO_ROWS, 0))
    body = [[money(r.cells[c]) if c == "cost" else r.cells[c] or ("" if c == "waits" else "-") for c in COLUMNS] for r in rows]
    widths = [max(len(title), *(len(cells[i]) for cells in body)) + 2 for i, title in enumerate(COLUMNS)]
    at = COLUMNS.index("waits")
    widths[at] = min(widths[at], WAITS_WIDTH + 2)
    out = [head(("", 2), *zip([title.upper() for title in COLUMNS], widths))]
    for r, cells in zip(rows, body):
        cells[at] += "  "
        color = STATE_COLOR[r.cells["state"]]
        styles = [P["sub"], f"bold {P['text']}", P["dim"], color, P["text"], P["sub"], FLAG_COLOR.get(r.flag, P["dim"]), P["sub"], P["sub"], P["teal"]]
        styles = [P["dim"]] * len(COLUMNS) if r.cells["state"] == "off" else styles
        mark = ("!", 2, FLAG_COLOR[r.flag]) if r.flag else ("", 2, None)
        mark = ("▸", 2, P["mauve"]) if ctx.process and r.key == ("process", ctx.process) else mark
        out.append(line(mark, *zip(cells, widths, styles)))
    return Text("\n").join(out)


SOURCES = {
    "processes": Source(
        name="processes",
        what="each cron's, agent's, tick's and factory lane's state, last run, result and next run, by project",
        commands=commands("<project>"),
        every=EVERY,
        parse=lambda outputs, ctx, opts, config: [],
        render=render_processes,
        gate=processes_gate,
    ),
}
