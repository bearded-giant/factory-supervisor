import json
import re
from collections import Counter

from rich.text import Text

from fsup.model import Context, Row
from fsup.runner import first_line
from fsup.sources.base import PROJECT, Source, argvs
from fsup.theme import FLAG_COLOR, P, head, line

LIVE = ("running", "pending")
ORDER = {"running": 0, "pending": 1}
STATUS_COLOR = {"running": P["yellow"], "pending": P["blue"]}
NEAR_MINUTES = 10
UNTENDED = "past its job's time: nobody tends it"
COARSE_MINUTES = 120
LOG_PATH = "/vercel/sandbox/start.log"
ENDED = "run ended: log gone with the sandbox"
STARTING = "starting: no log yet"
GATE_AGE = 5.0
NO_LOG = "no start.log in this sandbox: it was resumed from a snapshot or never ran the runner"
EMPTY_RAW = "move the cursor in another pane to see its fields"
COLUMNS = ("NAME", "STATUS", "JOB", "LANE", "REPO", "AGE", "LEFT", "CPU", "NETWORK", "TASK")
UNITS = {"second": 0, "minute": 1, "hour": 60, "day": 1440, "week": 10080, "month": 43200, "year": 525600}
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
REL = re.compile(r"(?:(\d+)|\ban?\b)?\s*\b(second|minute|hour|day|week|month|year)s?\b")
MORE = re.compile(r"more results|--cursor", re.I)
SETTLE = re.compile(r"^task #\S+: (complete|block|fail): ")
SETTLE_COLOR = {"complete": P["green"], "block": P["peach"], "fail": P["red"]}


def relative(text: str) -> tuple | None:
    t = text.strip().lower()
    if t in ("now", "just now"):
        return 0, False
    m = REL.search(t)
    if not m:
        return None
    return int(m.group(1) or 1) * UNITS[m.group(2)], t.startswith("in ")


def span(minutes: int | None) -> str:
    if minutes is None:
        return "-"
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 1440:
        return f"{minutes // 60}h"
    return f"{minutes // 1440}d"


def untended(status: str, created: str, job: str | None, limits: dict) -> bool:
    # the tick lists nothing older than 105 minutes, so a run past its job's time keeps going to its timeout
    if status != "running":
        return False
    got = relative(created or "")
    if not got:
        return False
    if re.search(r"\b(second|minute)s?\b", created):
        minutes = ((limits.get("job") or {}).get(job or "") or {}).get("minutes")
        return isinstance(minutes, int) and got[0] > minutes + 15
    return got[0] >= COARSE_MINUTES


def parse_tags(text: str) -> dict:
    tags = {}
    for part in text.split(","):
        key, sep, value = part.strip().partition(":")
        if sep:
            tags[key.strip()] = value.strip()
    return tags


def table(text: str) -> tuple:
    lines = ANSI.sub("", text).splitlines()
    start = next((i for i, row in enumerate(lines) if row.startswith("NAME")), None)
    if start is None:
        if not text.strip() or re.search(r"no sandboxes", text, re.I):
            return [], False
        raise ValueError("no NAME header in the sandbox list")
    cols = [(m.start(), re.sub(r"\s*\(.*\)", "", m.group(0)).strip().lower()) for m in re.finditer(r"\S+(?: \S+)*", lines[start])]
    ends = [a for a, _ in cols[1:]] + [None]
    found, more = [], False
    for row in lines[start + 1 :]:
        cells = {key: row[a:b].strip() for (a, key), b in zip(cols, ends)}
        if cells["name"] and " " not in cells["name"] and cells.get("status"):
            found.append(cells)
        elif MORE.search(row):
            more = True
    return found, more


def parse_sandboxes(outputs, ctx, opts, config):
    found, more = table(outputs[0])
    caps = config.limits.get("lane", {})
    rows = []
    for cells in found:
        tags = parse_tags(cells.get("tags", ""))
        live = cells["status"] in LIVE
        old, left = relative(cells.get("created", "")), relative(cells.get("timeout", ""))
        gone = untended(cells["status"], cells.get("created", ""), tags.get("job"), config.limits)
        left_min = left[0] if live and left and left[1] else None
        rows.append(
            Row(
                cells={
                    "name": cells["name"],
                    "status": cells["status"],
                    "job": tags.get("job"),
                    "lane": tags.get("lane"),
                    "repo": tags.get("repo"),
                    "task": tags.get("task"),
                    "age_min": old[0] if old else None,
                    "left_min": left_min,
                    "cpu": cells.get("cpu") or None,
                    "net": cells.get("network") or None,
                },
                key=("sandbox", cells["name"]),
                raw={
                    **cells,
                    "tags": tags,
                    "minutes_old": old[0] if old else None,
                    "minutes_left": left_min,
                    "lane_live": None,
                    "lane_cap": None,
                    "more_pages": more,
                    "untended": gone,
                },
            )
        )
    live_by_lane = Counter(r.cells["lane"] for r in rows if r.cells["lane"] and r.cells["status"] in LIVE and not r.raw["untended"])
    for r in rows:
        lane = r.cells["lane"]
        cap = (caps.get(lane) or {}).get("live_runs") if lane else None
        cap = cap if isinstance(cap, int) and not isinstance(cap, bool) else None
        r.raw["lane_live"], r.raw["lane_cap"] = (live_by_lane[lane], cap) if lane else (None, None)
        left_min = r.cells["left_min"]
        if r.raw["untended"]:
            r.flag, r.flag_key = "bad", r.cells["name"]
        elif cap is not None and r.cells["status"] in LIVE and live_by_lane[lane] > cap:
            r.flag, r.flag_key = "bad", f"lane:{lane}"
        elif left_min is not None and left_min < NEAR_MINUTES:
            r.flag, r.flag_key = "warn", r.cells["name"]
    rows.sort(key=lambda r: ORDER.get(r.cells["status"], 2))
    return rows


def summary(rows: list) -> Text:
    live = sum(1 for r in rows if r.cells["status"] in LIVE and not r.raw["untended"])
    parts = [(f"{live} live of {len(rows)}", P["sub"])]
    gone = sum(1 for r in rows if r.raw["untended"])
    if gone:
        parts.append((f"{gone} untended", P["red"]))
    lanes = {r.cells["lane"]: (r.raw["lane_live"], r.raw["lane_cap"]) for r in rows if r.cells["lane"]}
    for lane, (n, cap) in sorted(lanes.items()):
        if n:
            of = f"live {n} on lane {lane}" if cap is None else f"live {n} of {cap} on lane {lane}"
            parts.append((of, P["red"] if cap is not None and n > cap else P["sub"]))
    if any(r.raw["more_pages"] for r in rows):
        parts.append(("more on the next page", P["yellow"]))
    return Text(" · ", style=P["s2"]).join([Text(s, style=style) for s, style in parts])


def render_sandboxes(rows, opts, ctx, width):
    body = [
        [
            r.cells["name"],
            r.cells["status"],
            r.cells["job"] or "-",
            r.cells["lane"] or "-",
            r.cells["repo"] or "-",
            span(r.cells["age_min"]),
            span(r.cells["left_min"]),
            r.cells["cpu"] or "-",
            r.cells["net"] or "-",
            r.cells["task"] or "-",
        ]
        for r in rows
    ]
    widths = [max([len(title)] + [len(cells[i]) for cells in body]) + 2 for i, title in enumerate(COLUMNS)]
    widths[-1] = 0
    out = [summary(rows), head(("", 2), *zip(COLUMNS, widths))]
    for r, cells in zip(rows, body):
        left = r.cells["left_min"]
        styles = [
            f"bold {P['text']}",
            STATUS_COLOR.get(r.cells["status"], P["dim"]),
            P["sub"],
            P["text"],
            P["sub"],
            P["sub"],
            P["yellow"] if left is not None and left < NEAR_MINUTES else P["sub"],
            P["sub"],
            P["sub"],
            P["dim"],
        ]
        mark = ("!", 2, FLAG_COLOR[r.flag]) if r.flag else ("", 2, "")
        tail = [(f"  {UNTENDED}", 0, P["red"])] if r.raw["untended"] else []
        out.append(line(mark, *zip(cells, widths, styles), *tail))
    return Text("\n").join(out)


def parse_runlog(outputs, ctx, opts, config):
    lines = [row.expandtabs(4) for row in ANSI.sub("", outputs[0]).splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    rows = [Row(cells={"n": i, "line": text}, raw={"sandbox": ctx.sandbox, "n": i, "line": text}) for i, text in enumerate(lines, 1)]
    if rows:
        rows[-1].raw["left_min"] = opts.get("_left")
    return rows


def note(ctx, text: str, ended: bool = False) -> list:
    return [Row(cells={"n": 1, "line": text}, raw={"sandbox": ctx.sandbox, "ended": ended})]


async def runlog_gate(runner, ctx, config):
    # a read of a sandbox that is not running starts a new billed session on it, so read only what the list shows running
    got = argvs(SOURCES["sandboxes"], {}, Context(), config.factory)
    if isinstance(got, str):
        return f"sandbox list: {got}, log not read"
    result = await runner.run(got[0], max_age=GATE_AGE)
    if result.code:
        return f"sandbox list failed, log not read: {first_line(result.stderr) or f'exit {result.code}'}"
    try:
        found, _ = table(result.stdout)
    except ValueError as e:
        return f"sandbox list unreadable, log not read: {e}"
    status = next((cells["status"] for cells in found if cells["name"] == ctx.sandbox), None)
    if status == "running":
        left = relative(next(c for c in found if c["name"] == ctx.sandbox).get("timeout", ""))
        return {"_left": left[0] if left and left[1] else None}
    if status == "pending":
        return note(ctx, STARTING)
    return note(ctx, ENDED, ended=True)


def runlog_gone(stderr, code, ctx, opts):
    if code == 1 and "File not found" in stderr:
        return note(ctx, NO_LOG)
    return None


def log_style(text: str) -> str:
    if text in (ENDED, NO_LOG, STARTING):
        return P["dim"]
    if text.startswith("run.sh: could not"):
        return P["red"]
    m = SETTLE.match(text)
    if m:
        return f"bold {SETTLE_COLOR[m.group(1)]}"
    if text.startswith("task #"):
        return f"bold {P['blue']}"
    if text.startswith("npm "):
        return P["dim"]
    return P["text"]


def render_runlog(rows, opts, ctx, width):
    last = rows[-1] if rows else None
    left = last.raw.get("left_min") if last and isinstance(last.raw, dict) else None
    out = [
        line(
            (LOG_PATH, len(LOG_PATH) + 2, f"bold {P['sub']}"),
            (f"sandbox {ctx.sandbox or '-'}", 0, P["dim"]),
            (f"   {span(left)} left" if left is not None else "", 0, P["yellow"] if left is not None and left < NEAR_MINUTES else P["dim"]),
        )
    ]
    out += [line((r.cells["line"], 0, log_style(r.cells["line"]))) for r in rows]
    return Text("\n").join(out)


def leaves(value, path: str = ""):
    if isinstance(value, dict) and value:
        for key, item in value.items():
            yield from leaves(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list) and value:
        for i, item in enumerate(value):
            yield from leaves(item, f"{path}[{i}]")
    else:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        yield path or "value", " ".join(text.expandtabs(2).splitlines())


def parse_raw(outputs, ctx, opts, config):
    value = opts.get("_raw")
    if value in (None, "", [], {}):
        return []
    return [Row(cells={"field": field, "value": text}, raw={"field": field, "value": text}) for field, text in leaves(value)]


def render_raw(rows, opts, ctx, width):
    if not rows:
        return line((EMPTY_RAW, 0, P["dim"]))
    w = max(len(r.cells["field"]) for r in rows) + 2
    out = [head(("FIELD", w), ("VALUE", 0))]
    out += [line((r.cells["field"], w, P["dim"]), (r.cells["value"], 0, P["text"])) for r in rows]
    return Text("\n").join(out)


SOURCES = {
    "sandboxes": Source(
        name="sandboxes",
        what="the factory's sandboxes: job, lane, age, time left, and live runs against each lane's cap",
        commands=[["vercel", "sandbox", "list", "--all", "--tag", "{tag}", *PROJECT]],
        every=15,
        parse=parse_sandboxes,
        render=render_sandboxes,
    ),
    "runlog": Source(
        name="runlog",
        what="start.log of the selected sandbox",
        commands=[["vercel", "sandbox", "read", "{sandbox}", LOG_PATH, *PROJECT]],
        every=10,
        parse=parse_runlog,
        render=render_runlog,
        follows=("sandbox",),
        on_fail=runlog_gone,
        gate=runlog_gate,
    ),
    "raw": Source(
        name="raw",
        what="every field of the row under the cursor in the pane beside it",
        commands=[],
        every=None,
        parse=parse_raw,
        render=render_raw,
    ),
}
