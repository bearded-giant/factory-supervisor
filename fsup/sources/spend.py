import json
from datetime import datetime

from rich.text import Text

from fsup.model import Row
from fsup.sources.base import PROJECT, Source
from fsup.theme import FLAG_COLOR, P, head, line, meter

BAD_PCT = 80
WARN_PCT = 60
KIND = {"project": "project", "api-key": "key", "team": "team"}
REQUESTS_ARGV = ["vercel", "ai-gateway", "requests", "list", "--since", "1h", "-n", "1000", "--json", *PROJECT]
IN_FIELDS = ("inputTokens", "cachedInputTokens", "cacheCreationInputTokens")
GROUPS = ("key", "hour", "session")


def flat(value) -> str:
    return " ".join(str(value).split())


def money(value, places: int = 2) -> str:
    return "-" if value is None else f"${value:,.{places}f}"


def count(value) -> str:
    return "-" if value is None else f"{value:,}"


def load(text: str, what: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ValueError(f"{what}: not JSON: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{what}: expected a JSON object")
    return data


def fit(width: int, used: int, low: int, high: int) -> int:
    return max(low, min(high, width - used))


def key_names(opts: dict) -> list:
    keys = opts.get("keys") or []
    return [keys] if isinstance(keys, str) else list(keys)


def budget_commands(opts: dict) -> list:
    tail = ["--json", "--scope", "{scope}"]
    inspect = ["vercel", "ai-gateway", "budgets", "inspect"]
    return [[*inspect, "project", "{project}", *tail], *[[*inspect, "api-key", key, *tail] for key in key_names(opts)], [*inspect, "team", *tail]]


def scope_name(data: dict, config, keys) -> str:
    kind = data.get("scopeType") or "budget"
    if kind == "team":
        return "team"
    name = None
    if kind == "api-key":
        name = next(keys, None)
    elif kind == "project":
        name = config.factory.get("project")
    return f"{KIND.get(kind, kind)} {flat(name or data.get('scopeId') or '-')}"


def budget_flag(pct: float | None) -> str | None:
    if pct is None:
        return None
    return "bad" if pct >= BAD_PCT else "warn" if pct >= WARN_PCT else None


def parse_budgets(outputs: list, ctx, opts: dict, config) -> list:
    keys = iter(key_names(opts))
    rows = []
    for text in outputs:
        data = load(text, "budget")
        scope = scope_name(data, config, keys)
        spent, limit = data.get("currentSpend") or 0, data.get("limitAmount")
        pct = round(spent / limit * 100, 1) if limit else None
        flag = budget_flag(pct)
        cells = {"scope": scope, "period": flat(data.get("refreshPeriod") or "-"), "spent": spent, "limit": limit, "pct": pct}
        rows.append(Row(cells=cells, flag=flag, flag_key=f"budget:{scope}" if flag else None, raw=data))
    return rows


def render_budgets(rows: list, opts: dict, ctx, width: int) -> Text:
    name_w = max([len(r.cells["scope"]) for r in rows] + [6]) + 4
    bar_w = fit(width, name_w + 9 + 12 + 12 + 8, 10, 40)
    lines = [head(("BUDGET", name_w), ("PERIOD", 9), ("SPENT", 12), ("LIMIT", 12), ("", bar_w + 2), ("USED", 0))]
    for row in rows:
        c = row.cells
        mark = "! " if row.flag == "bad" else "  "
        color = FLAG_COLOR.get(row.flag)
        left = line(
            (mark + c["scope"], name_w, f"bold {color or P['text']}"),
            (c["period"], 9, P["sub"]),
            (money(c["spent"]), 12, P["text"]),
            (money(c["limit"]), 12, P["sub"]),
        )
        gauge = meter(c["pct"], bar_w) if c["pct"] is not None else Text(" " * bar_w)
        used = f"{c['pct']:.0f}%" if c["pct"] is not None else "n/a"
        lines.append(left + gauge + line(("  ", 0, None), (used, 0, color or P["text"])))
    return Text("\n").join(lines)


def load_requests(outputs: list) -> tuple:
    data = load(outputs[0], "requests")
    if not isinstance(data.get("requests"), list):
        raise ValueError("requests: no requests list in the output")
    return data["requests"], bool((data.get("pagination") or {}).get("next"))


def stamped(requests: list) -> list:
    pairs = [(datetime.fromisoformat(r["timestamp"]).astimezone(), r) for r in requests]
    return sorted(pairs, key=lambda p: p[0], reverse=True)


def request_row(when: datetime, r: dict, more: bool) -> Row:
    http = r.get("httpStatus")
    cells = {
        "time": when.strftime("%H:%M:%S"),
        "model": flat(r.get("aiModel") or "-"),
        "in": sum(r.get(k) or 0 for k in IN_FIELDS),
        "out": r.get("outputTokens") or 0,
        "billed": r.get("billedCost") or 0.0,
        "http": http,
        "key": flat(r.get("keyId") or "-"),
        "session": flat(r.get("clientSessionId") or "-"),
        "more": more,
    }
    bad = http == 402
    return Row(cells=cells, flag="bad" if bad else None, flag_key="402" if bad else None, raw=r)


def parse_requests(outputs: list, ctx, opts: dict, config) -> list:
    requests, more = load_requests(outputs)
    return [request_row(when, r, more) for when, r in stamped(requests)]


def more_note(rows: list) -> Text:
    return Text("  more on the next page", style=P["yellow"]) if rows and rows[0].cells.get("more") else Text("")


def http_color(http) -> str:
    if not isinstance(http, int):
        return P["dim"]
    return P["green"] if http < 300 else P["yellow"] if http < 400 else P["red"]


def render_requests(rows: list, opts: dict, ctx, width: int) -> Text:
    model_w = max([len(r.cells["model"]) for r in rows] + [5]) + 2
    key_w = max([len(r.cells["key"]) for r in rows] + [3]) + 2
    lines = [head(("TIME", 10), ("MODEL", model_w), ("IN", 10), ("OUT", 8), ("BILLED", 9), ("HTTP", 6), ("KEY", key_w), ("SESSION", 0)) + more_note(rows)]
    for row in rows:
        c = row.cells
        lines.append(
            line(
                (c["time"], 10, P["dim"]),
                (c["model"], model_w, P["text"]),
                (count(c["in"]), 10, P["sub"]),
                (count(c["out"]), 8, P["sub"]),
                (money(c["billed"], 4), 9, P["teal"]),
                ("-" if c["http"] is None else c["http"], 6, http_color(c["http"])),
                (c["key"], key_w, P["dim"]),
                (c["session"][:8], 0, P["dim"]),
            )
        )
    return Text("\n").join(lines)


def tally(table: dict, name, when: datetime, r: dict) -> None:
    tab = table.setdefault(name, {"calls": 0, "billed": 0.0, "n402": 0, "last": when})
    tab["calls"] += 1
    tab["billed"] += r.get("billedCost") or 0.0
    tab["n402"] += r.get("httpStatus") == 402
    tab["first"] = when


def rollup_row(group: str, name, tab: dict, more: bool) -> Row:
    cells = {
        "group": group,
        "name": name.strftime("%H:00") if group == "hour" else name,
        "calls": tab["calls"],
        "billed": tab["billed"],
        "n402": tab["n402"],
        "more": more,
    }
    if group == "session":
        cells["span"] = f"{tab['first']:%H:%M}-{tab['last']:%H:%M}"
    return Row(cells=cells, raw=dict(cells))


def parse_rollup(outputs: list, ctx, opts: dict, config) -> list:
    requests, more = load_requests(outputs)
    tables = {g: {} for g in GROUPS}
    for when, r in stamped(requests):
        tally(tables["key"], flat(r.get("keyId") or "-"), when, r)
        tally(tables["hour"], when.replace(minute=0, second=0, microsecond=0), when, r)
        tally(tables["session"], flat(r.get("clientSessionId") or "-"), when, r)
    tables["key"] = dict(sorted(tables["key"].items(), key=lambda kv: -kv[1]["billed"]))
    rows = [rollup_row(g, name, tab, more) for g in GROUPS for name, tab in tables[g].items()]
    if rows and any(r.cells["n402"] for r in rows if r.cells["group"] == "key"):
        rows[0].flag, rows[0].flag_key = "bad", "402"
    return rows


def share_bar(billed: float, top: float, width: int) -> Text:
    fill = round(width * billed / top) if top else 0
    fill = max(1, fill) if billed > 0 else fill
    return Text.assemble(("█" * fill, P["teal"]), (" " * (width - fill), None))


def render_rollup(rows: list, opts: dict, ctx, width: int) -> Text:
    name_w = max([len(shown(r)) for r in rows] + [4]) + 2
    bar_w = fit(width, 9 + name_w + 7 + 10 + 16, 8, 30)
    keys = [r.cells for r in rows if r.cells["group"] == "key"]
    n402 = sum(c["n402"] for c in keys)
    summary = Text.assemble(
        (f"  {sum(c['calls'] for c in keys)} calls  {money(sum(c['billed'] for c in keys))}", P["sub"]),
        (f"  402 x{n402}", P["red"]) if n402 else ("  no 402", P["green"]),
    )
    lines = [head(("GROUP", 9), ("NAME", name_w), ("CALLS", 7), ("BILLED", 10), ("", bar_w + 2)) + summary + more_note(rows)]
    peak = {g: max([r.cells["billed"] for r in rows if r.cells["group"] == g] + [0.0]) for g in GROUPS}
    seen = set()
    for row in rows:
        c = row.cells
        label = "" if c["group"] in seen else c["group"]
        seen.add(c["group"])
        tail = Text.assemble(("  ", None), (c["span"], P["dim"])) if c.get("span") else Text("")
        if c["n402"]:
            tail += Text(f"  402 x{c['n402']}", style=P["red"])
        left = line((label, 9, P["dim"]), (shown(row), name_w, P["text"]), (count(c["calls"]), 7, P["sub"]), (money(c["billed"]), 10, P["teal"]))
        lines.append(left + share_bar(c["billed"], peak[c["group"]], bar_w) + tail)
    return Text("\n").join(lines)


def shown(row: Row) -> str:
    return row.cells["name"][:8] if row.cells["group"] == "session" else row.cells["name"]


SOURCES = {
    "budgets": Source(
        name="budgets", what="gateway budgets: project, keys, team", commands=budget_commands, every=300, parse=parse_budgets, render=render_budgets
    ),
    "requests": Source(name="requests", what="each model call and its cost", commands=[REQUESTS_ARGV], every=60, parse=parse_requests, render=render_requests),
    "rollup": Source(
        name="rollup", what="model spend summed by key, hour and session", commands=[REQUESTS_ARGV], every=60, parse=parse_rollup, render=render_rollup
    ),
}
