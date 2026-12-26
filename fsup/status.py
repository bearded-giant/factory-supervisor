from rich.text import Text

from fsup.sources.board import held
from fsup.sources.sandboxes import untended
from fsup.theme import P

LIVE = ("running", "pending")
SEP = (" │ ", P["s1"])
PERIOD = {"daily": "today", "monthly": "this month", "weekly": "this week"}
TICK_COLOR = {"done": "green", "off": "sub", "busy": "yellow"}


def lane_of(branch: str, lanes: dict) -> str | None:
    best, longest = None, 0
    for lane, spec in lanes.items():
        branches = (spec or {}).get("branches") or []
        for prefix in [branches] if isinstance(branches, str) else branches:
            if branch.startswith(prefix) and len(prefix) > longest:
                best, longest = lane, len(prefix)
    return best


def counts(boxes: list, prs: list, limits: dict) -> dict:
    lanes = limits.get("lane") or {}
    live: dict = {}
    for b in boxes:
        tags = b.get("tags") or {}
        lane = tags.get("lane")
        if lane and b.get("status") in LIVE and not untended(b.get("status"), b.get("created") or "", tags.get("job"), limits):
            live[lane] = live.get(lane, 0) + 1
    opened: dict = {}
    for p in prs:
        lane = lane_of(p.get("headRefName") or "", lanes)
        # the tick's open cap counts bot-opened pull requests only
        if lane and p.get("state") == "OPEN" and (p.get("author") or {}).get("is_bot", True):
            opened[lane] = opened.get(lane, 0) + 1
    return {"live": {lane: live.get(lane, 0) for lane in lanes} | live, "open": {lane: opened.get(lane, 0) for lane in lanes} | opened}


def money(value) -> str:
    return f"${value:,.2f}" if isinstance(value, (int, float)) else "-"


def strip(rows: dict, tasks: list, lane_counts: dict, limits: dict) -> Text:
    t = Text(" ")
    switches = {r.cells.get("path"): r.cells.get("on") for r in rows.get("switches", [])}
    live = switches.get("factory.live")
    t.append("● " if live else "○ " if live is False else "? ", style=P["green"] if live else P["red"] if live is False else P["dim"])
    t.append("factory live" if live else "factory off" if live is False else "factory ?", style=f"bold {P['text'] if live else P['red']}")
    lanes = limits.get("lane") or {}
    for path, on in switches.items():
        parts = path.split(".") if isinstance(path, str) else []
        if len(parts) != 3:
            continue
        lane = parts[1]
        t.append(f"  {lane} ", style=P["sub"])
        t.append("●" if on else "○ off", style=P["green"] if on else P["dim"])
        if on and lane in lanes:
            runs, pulls = lane_counts["live"].get(lane, 0), lane_counts["open"].get(lane, 0)
            cap_r, cap_p = lanes[lane].get("live_runs"), lanes[lane].get("open_pulls")
            full = (cap_r is not None and runs >= cap_r) or (cap_p is not None and pulls >= cap_p)
            t.append(f" runs {runs}/{cap_r} pulls {pulls}/{cap_p}", style=P["red"] if full else P["text"])
    tick = next((r for r in rows.get("ticks", []) if r.cells.get("kind") == "tick"), None)
    t.append(*SEP)
    t.append("tick ", style=P["sub"])
    if tick:
        status = tick.cells.get("status") or "?"
        t.append(f"{tick.cells.get('time', '')} {status}", style=P[TICK_COLOR.get(status, "red")])
    else:
        t.append("-", style=P["dim"])
    app = (rows.get("app") or [None])[0]
    t.append(*SEP)
    t.append("app ", style=P["sub"])
    if app:
        ok = app.cells.get("ok")
        t.append(f"{'ok' if ok else 'down'} {app.cells.get('version') or ''}".strip(), style=P["green"] if ok else P["red"])
    else:
        t.append("-", style=P["dim"])
    project = next((r for r in rows.get("budgets", []) if (r.raw or {}).get("scopeType") == "project"), None)
    t.append(*SEP)
    t.append("spend ", style=P["sub"])
    if project:
        c = project.cells
        t.append(
            f"{money(c.get('spent'))} of {money(c.get('limit'))} {PERIOD.get(c.get('period'), c.get('period') or '')}".strip(),
            style=P["red"] if project.flag == "bad" else P["text"],
        )
    else:
        t.append("-", style=P["dim"])
    blocked = len(held(tasks))
    t.append(*SEP)
    t.append("needs you ", style=P["sub"])
    t.append(str(blocked), style=f"bold {P['red']}" if blocked else P["dim"])
    return t
