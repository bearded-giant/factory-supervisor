import json
import re
import time
from datetime import datetime

from rich.text import Text

from fsup.model import Row
from fsup.runner import age
from fsup.sources.base import PROJECT, Source
from fsup.theme import FLAG_COLOR, P, head, line

TICK_PATH = "/api/cron/tick"
SILENT_AFTER = 600.0
CLOSING_STATUSES = ("done", "off", "busy")
OUTCOME_FLAG = {
    "budget": "bad",
    "failed": "bad",
    "stuck": "bad",
    "blocked": "bad",
    "tend-failed": "bad",
    "lock-release-failed": "bad",
    "busy": "warn",
    "invalid": "warn",
    "not-allowed": "warn",
    "closed": "warn",
    "deadline": "warn",
}
CLOSING_NOTE = {"off": "factory.live off", "busy": "another tick holds the lock"}
SKIP_KEYS = ("turn", "repo", "lane", "task", "outcome", "producer", "status")
BARE_KEYS = ("reason", "error", "cap", "which")
OVERTIME = re.compile("overtime", re.IGNORECASE)
LONG_TASK = re.compile(r"^msg_([0-9a-f]{8})-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(_\d+)?$")
OUTCOME_COLOR = {
    "started": P["yellow"],
    "open": P["blue"],
    "fix": P["mauve"],
    "blocked": P["red"],
    "failed": P["red"],
    "budget": P["red"],
    "stuck": P["red"],
    "cap": P["peach"],
    "invalid": P["peach"],
    "not-allowed": P["peach"],
    "in-progress": P["dim"],
    "landed": P["green"],
    "plan-done": P["green"],
    "parked": P["dim"],
    "closed": P["peach"],
    "deadline": P["peach"],
    "overtime": P["red"],
    "tend-failed": P["red"],
    "lock-release-failed": P["red"],
}
JOB_KEYS = ("dollars", "turns", "minutes", "runs_a_day", "tries")
LANE_KEYS = ("live_runs", "open_pulls", "branches")


def flat(value) -> str:
    return " ".join(str(value).split())


def clock(opts: dict) -> float:
    now = opts.get("_now")
    return time.time() if now is None else float(now)


def epoch(text) -> float | None:
    try:
        return datetime.fromisoformat(text).timestamp()
    except (TypeError, ValueError):
        return None


def stamp(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else "-"


def short_task(task) -> str:
    if not task:
        return "-"
    m = LONG_TASK.match(task)
    return m.group(1) + (m.group(2) or "") if m else re.sub(r"^msg_", "", task)


def tick_lines(text: str) -> list:
    out, parsed = [], 0
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        parsed += 1
        data = item.get("data") if isinstance(item, dict) else None
        if isinstance(data, dict) and data.get("requestPath") == TICK_PATH and data.get("message"):
            out.append(data)
    if not parsed and text.strip():
        raise ValueError("vercel logs: no JSON lines")
    return out


def message(data: dict) -> dict:
    text = data["message"]
    try:
        got = json.loads(text) if isinstance(text, str) else text
    except ValueError:
        got = None
    return got if isinstance(got, dict) else {"text": flat(text)}


def is_closing(msg: dict) -> bool:
    return msg.get("status") in CLOSING_STATUSES


def task_note(msg: dict) -> str:
    if "text" in msg:
        return msg["text"]
    parts = []
    for key, value in msg.items():
        if key in SKIP_KEYS:
            continue
        if key == "pr":
            parts.append("pr #" + str(value).rstrip("/").rsplit("/", 1)[-1])
        else:
            parts.append(flat(value) if key in BARE_KEYS else f"{key} {flat(value)}")
    return " ".join(parts)


def worst(flags) -> str | None:
    return "bad" if "bad" in flags else "warn" if "warn" in flags else None


def line_flag(outcome: str, msg: dict) -> str | None:
    if OVERTIME.search(json.dumps(msg)):
        return "bad"
    if outcome == "cap":
        return "bad" if str(msg.get("reason", "")).endswith("-unread") else None
    return OUTCOME_FLAG.get(outcome)


def task_row(request: str, ts: float, msg: dict) -> Row:
    outcome = msg.get("outcome") or msg.get("status") or ("log" if "text" in msg else "-")
    cells = {
        "kind": "task",
        "time": stamp(ts),
        "repo": msg.get("repo"),
        "lane": msg.get("lane") or msg.get("producer"),
        "task": msg.get("task"),
        "outcome": outcome,
        "note": task_note(msg),
    }
    key = ("task", msg["task"]) if msg.get("task") else None
    return Row(cells=cells, key=key, flag=line_flag(outcome, msg), flag_key=f"tick:{request}", raw=msg)


def outcomes_text(shut: dict | None, subs: list, status: str) -> str:
    counts = shut.get("outcomes") if shut else None
    if not isinstance(counts, dict):
        counts = {}
        for r in subs:
            if r.cells["outcome"] not in ("-", "log"):
                counts[r.cells["outcome"]] = counts.get(r.cells["outcome"], 0) + 1
    parts = [f"{k} {v}" for k, v in counts.items()]
    parts += [f"{k} {shut[k]}" for k in ("refreshed", "stopped") if shut and shut.get(k)]
    return ", ".join(parts) or CLOSING_NOTE.get(status, "nothing to do")


def build_tick(request: str, entries: list) -> tuple:
    entries = sorted(entries, key=lambda e: (e[0], e[1]))
    close_ts, shut = next(((ts, m) for ts, _, m in reversed(entries) if is_closing(m)), (None, None))
    subs = [task_row(request, ts, m) for ts, _, m in entries if m is not shut]
    status = str(shut["status"]) if shut else "no close"
    took = shut.get("total_ms") if shut else None
    outcomes = outcomes_text(shut, subs, status)
    counts = shut.get("outcomes") if shut and isinstance(shut.get("outcomes"), dict) else {}
    flags = [OUTCOME_FLAG.get(status), "bad" if shut and OVERTIME.search(json.dumps(shut)) else None]
    flag = worst(flags + [r.flag for r in subs] + [OUTCOME_FLAG.get(k) for k in counts])
    cells = {
        "kind": "tick",
        "time": stamp(entries[0][0]),
        "status": status,
        "took": f"{took / 1000:.1f}s" if isinstance(took, (int, float)) else "",
        "outcomes": outcomes,
        "request": request,
    }
    raw = {"requestId": request, "closing": shut, "lines": [m for _, _, m in entries]}
    tick = Row(cells=cells, flag=flag, flag_key=f"tick:{request}", raw=raw)
    return entries[0][0], close_ts, [tick, *subs]


def parse_ticks(outputs: list, ctx, opts: dict, config) -> list:
    groups: dict = {}
    for i, data in enumerate(tick_lines("\n".join(outputs))):
        groups.setdefault(str(data.get("requestId") or "unknown"), []).append((epoch(data.get("timestamp")) or 0.0, -i, message(data)))
    built = sorted((build_tick(request, entries) for request, entries in groups.items()), key=lambda t: t[0], reverse=True)
    rows = [row for _, _, block in built for row in block]
    closes = [close for _, close, _ in built if close]
    if closes and clock(opts) - max(closes) <= SILENT_AFTER:
        return rows
    if not rows:
        cells = {"kind": "gap", "time": "-", "status": "silent", "took": "", "outcomes": "no tick lines in the window", "request": None}
        return [Row(cells=cells, flag="warn", flag_key="tick:silent")]
    if rows[0].flag is None:
        rows[0].flag, rows[0].flag_key = "warn", "tick:silent"
    return rows


def render_ticks(rows: list, opts: dict, ctx, width: int) -> Text:
    lines = [head(("TIME", 10), ("STATUS", 9), ("TOOK", 7), ("OUTCOMES", 0))]
    subs = [r.cells for r in rows if r.cells["kind"] == "task"]
    lane_w = max([10] + [len(c["lane"] or "-") + 2 for c in subs])
    task_w = max([14] + [len(short_task(c["task"])) + 2 for c in subs])
    outcome_w = max([12] + [len(c["outcome"]) + 2 for c in subs])
    for r in rows:
        c = r.cells
        flag_color = FLAG_COLOR.get(r.flag)
        if c["kind"] == "task":
            color = OUTCOME_COLOR.get(c["outcome"], P["sub"])
            lines.append(
                line(
                    ("          └ ", 0, P["s2"]),
                    (c["lane"] or "-", lane_w, P["sub"]),
                    (short_task(c["task"]), task_w, P["text"]),
                    (c["outcome"], outcome_w, color),
                    (c["note"], 0, P["dim"]),
                )
            )
        elif c["kind"] == "gap":
            lines.append(line((c["time"], 10, P["dim"]), (c["status"], 9, flag_color), ("", 7, None), (c["outcomes"], 0, flag_color)))
        else:
            status_color = P["green"] if c["status"] == "done" else flag_color or P["sub"]
            quiet = c["outcomes"] == "nothing to do"
            lines.append(
                line(
                    (c["time"], 10, flag_color or P["text"]),
                    (c["status"], 9, status_color),
                    (c["took"], 7, P["sub"]),
                    (c["outcomes"], 0, P["dim"] if quiet else f"bold {P['text']}"),
                )
            )
    return Text("\n").join(lines)


def dig(value: dict, path: list):
    for key in path:
        value = value[key]
    return value


def switch_paths(value: dict) -> list:
    paths = [["live"]] if isinstance(value.get("live"), bool) else []
    for repo in sorted(k for k, v in value.items() if isinstance(v, dict)):
        for lane in sorted(k for k, v in value[repo].items() if isinstance(v, dict) and isinstance(v.get("live"), bool)):
            paths.append([repo, lane, "live"])
    return paths


def parse_switches(outputs: list, ctx, opts: dict, config) -> list:
    item = json.loads(outputs[0])
    value = item.get("value") if isinstance(item, dict) else None
    if not isinstance(value, dict):
        raise ValueError("edge config item has no value object")
    prev = {r.cells.get("path"): r.cells.get("on") for r in opts.get("_prev") or []}
    rows = []
    for path in switch_paths(value):
        name = "factory.live" if path == ["live"] else ".".join(path)
        on = dig(value, path)
        changed = bool(prev) and (name not in prev or prev[name] != on)
        rows.append(
            Row(cells={"path": name, "on": on}, flag="warn" if changed else None, flag_key=f"switch:{name}", raw={"path": path, "value": on, "item": item})
        )
    return rows


def render_switches(rows: list, opts: dict, ctx, width: int) -> Text:
    title = "Edge Config item factory"
    updated = rows[0].raw["item"].get("updatedAt") if rows else None
    if isinstance(updated, (int, float)):
        title += f", updated {age(clock(opts) - updated / 1000)} ago"
    lines = [head((title, 0))]
    wide = max((len(r.cells["path"]) for r in rows), default=0) + 2
    for r in rows:
        on = r.cells["on"]
        path_color = FLAG_COLOR.get(r.flag) or P["text"]
        lines.append(
            line(
                (r.cells["path"], wide, path_color),
                ("● on" if on else "○ off", 0, P["green"] if on else P["dim"]),
                ("  changed" if r.flag else "", 0, P["yellow"]),
            )
        )
    return Text("\n").join(lines)


def parse_app(outputs: list, ctx, opts: dict, config) -> list:
    text = outputs[0].strip() if outputs else ""
    try:
        got = json.loads(text)
    except ValueError:
        got = None
    if not isinstance(got, dict):
        cells = {"ok": False, "service": "", "version": "", "env": "", "changed_from": None, "text": flat(text)[:120] or "empty response"}
        return [Row(cells=cells, flag="bad", flag_key="app", raw={"text": text})]
    version = str(got.get("version") or "")
    last = next((r.cells.get("version") for r in opts.get("_prev") or []), "")
    changed = bool(last and version and last != version)
    ok = got.get("ok") is True
    cells = {
        "ok": ok,
        "service": str(got.get("service") or ""),
        "version": version,
        "env": str(got.get("env") or ""),
        "changed_from": last if changed else None,
    }
    return [Row(cells=cells, flag="bad" if not ok else "warn" if changed else None, flag_key="app", raw=got)]


def render_app(rows: list, opts: dict, ctx, width: int) -> Text:
    lines = [head(("HEALTHZ", 9), ("SERVICE", 10), ("VERSION", 15), ("ENV", 0))]
    for r in rows:
        c = r.cells
        version = f"{c['changed_from']} → {c['version']}" if c["changed_from"] else c["version"]
        lines.append(
            line(
                ("● ok" if c["ok"] else "✗ not ok", 9, P["green"] if c["ok"] else P["red"]),
                (c["service"], 10, P["text"]),
                (version, 15, P["yellow"] if c["changed_from"] else P["sub"]),
                (c["env"] or c.get("text", ""), 0, P["dim"]),
            )
        )
    return Text("\n").join(lines)


def count_of(counts: dict, kind: str, lane: str):
    got = counts.get(kind)
    return got.get(lane) if isinstance(got, dict) else None


def at_cap(count, cap) -> bool:
    return isinstance(count, (int, float)) and isinstance(cap, (int, float)) and count >= cap


def parse_limits(outputs: list, ctx, opts: dict, config) -> list:
    jobs = (config.limits or {}).get("job") or {}
    lanes = (config.limits or {}).get("lane") or {}
    counts = opts.get("_counts") or {}
    rows = []
    for name, spec in jobs.items():
        spec = spec if isinstance(spec, dict) else {}
        rows.append(Row(cells={"kind": "job", "name": name, **{k: spec.get(k) for k in JOB_KEYS}}, raw={"kind": "job", "name": name, "limits": spec}))
    if jobs and lanes:
        rows.append(Row(cells={"kind": "head", "name": "LANE"}))
    for name, spec in lanes.items():
        spec = spec if isinstance(spec, dict) else {}
        live, open_ = count_of(counts, "live", name), count_of(counts, "open", name)
        flagged = at_cap(live, spec.get("live_runs")) or at_cap(open_, spec.get("open_pulls"))
        cells = {"kind": "lane", "name": name, "live": live, "open": open_, **{k: spec.get(k) for k in LANE_KEYS}}
        rows.append(
            Row(
                cells=cells,
                flag="bad" if flagged else None,
                flag_key=f"limit:{name}",
                raw={"kind": "lane", "name": name, "limits": spec, "counts": {"live": live, "open": open_}},
            )
        )
    return rows


def money(value) -> str:
    return f"${value:g}" if isinstance(value, (int, float)) else "-"


def of_cap(count, cap) -> str:
    return f"{'-' if count is None else count} of {'-' if cap is None else cap}"


def count_color(count, cap) -> str:
    if count is None:
        return P["dim"]
    if at_cap(count, cap):
        return P["red"]
    return P["yellow"] if count else P["sub"]


def render_limits(rows: list, opts: dict, ctx, width: int) -> Text:
    if not rows:
        return head(("no [limits] in config.toml; fsup init writes a starter", 0))
    lane_head = head(("LANE", 16), ("LIVE RUNS", 12), ("OPEN PRS", 10), ("BRANCHES", 0))
    lines = [lane_head if rows[0].cells["kind"] == "lane" else head(("JOB", 16), ("A RUN", 8), ("TURNS", 8), ("MINUTES", 9), ("RUNS/DAY", 10), ("TRIES", 0))]
    for r in rows:
        c = r.cells
        if c["kind"] == "head":
            lines.append(lane_head)
        elif c["kind"] == "job":
            texts = [("-" if c[k] is None else str(c[k])) for k in ("turns", "minutes", "runs_a_day", "tries")]
            lines.append(
                line(
                    (c["name"], 16, f"bold {P['text']}"),
                    (money(c["dollars"]), 8, P["teal"]),
                    (texts[0], 8, P["sub"]),
                    (texts[1], 9, P["sub"]),
                    (texts[2], 10, P["sub"]),
                    (texts[3], 0, P["sub"]),
                )
            )
        else:
            branches = c["branches"] or "-"
            lines.append(
                line(
                    (c["name"], 16, f"bold {P['text']}"),
                    (of_cap(c["live"], c["live_runs"]), 12, count_color(c["live"], c["live_runs"])),
                    (of_cap(c["open"], c["open_pulls"]), 10, count_color(c["open"], c["open_pulls"])),
                    (branches if isinstance(branches, str) else ", ".join(branches), 0, P["dim"]),
                )
            )
    return Text("\n").join(lines)


SOURCES = {
    "ticks": Source(
        name="ticks",
        what="cron tick log: one row a tick, one line under it a task it touched",
        commands=[["vercel", "logs", "--since", "10m", "--json", *PROJECT]],
        every=60,
        parse=parse_ticks,
        render=render_ticks,
    ),
    "switches": Source(
        name="switches",
        what="Edge Config item factory: the live switch of the factory and of each lane",
        commands=[["vercel", "api", "/v1/edge-config/{edge_config}/item/factory", "--raw", "--scope", "{scope}"]],
        every=60,
        parse=parse_switches,
        render=render_switches,
    ),
    "app": Source(
        name="app",
        what="the control app's healthz: ok, service, version, env",
        commands=[["curl", "-s", "{healthz}"]],
        every=60,
        parse=parse_app,
        render=render_app,
    ),
    "limits": Source(
        name="limits",
        what="job and lane limits from [limits] in config.toml, with live counts when the app supplies them",
        commands=[],
        every=None,
        parse=parse_limits,
        render=render_limits,
    ),
}
