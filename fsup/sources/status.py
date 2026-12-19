import json
import os

from rich.text import Text

from fsup.model import Row
from fsup.sources.base import Source
from fsup.theme import FLAG_COLOR, P, head, line

RUN = ["factory:status", "--json", "--no-fetch", "--board", "{board}", "--scope", "{scope}", "--repo", "{repo}"]
BAD = {"held", "stuck", "blocked", "failed"}
STATE_COLOR = {
    "held": "red",
    "stuck": "red",
    "blocked": "red",
    "failed": "red",
    "running": "yellow",
    "building": "yellow",
    "planning": "yellow",
    "in review": "blue",
    "landing": "teal",
    "built": "green",
    "published": "green",
    "parked": "dim",
    "idle": "sub",
}


def commands(opts: dict) -> list:
    checkout = os.path.expanduser(opts["checkout"]) if opts.get("checkout") else "{checkout}"
    return [["pnpm", "--silent", "--dir", checkout, *RUN, *(["--channel", opts["channel"]] if opts.get("channel") else [])]]


def parse_status(outputs: list, ctx, opts: dict, config) -> list:
    data = json.loads(outputs[0])
    verdict = data.get("verdict") or {}
    state = str(verdict.get("state") or "?")
    rows = [
        Row(
            cells={"state": state, "detail": str(verdict.get("reason") or ""), "switches": data.get("switches")},
            flag="bad" if state in BAD else None,
            flag_key="status:verdict",
            raw=verdict,
        )
    ]
    for r in data.get("rows") or []:
        cells = {"key": r["key"], "state": r["state"], "plan": r.get("plan") or "", "pr": r.get("pr"), "detail": r.get("detail") or ""}
        rows.append(
            Row(cells=cells, key=("piece", r["key"]), flag="bad" if r["state"] in BAD else None, flag_key=f"status:{r['key']}", raw=r, command=r.get("next"))
        )
    rows.append(Row(cells={"state": "next", "detail": str(data.get("next") or "")}, raw={"next": data.get("next")}))
    return rows


def switches_text(sw) -> str:
    if not isinstance(sw, dict):
        return "switches unread"
    return f"factory.live {'on' if sw.get('live') else 'off'}, adapter {'on' if sw.get('adapter') else 'off'}"


def render_status(rows: list, opts: dict, ctx, width: int) -> Text:
    if not rows:
        return Text("no status", style=P["dim"])
    v, pieces, nxt = rows[0], rows[1:-1], rows[-1]
    kw = max([len(r.cells["key"]) for r in pieces] + [len("factory")]) + 2
    lines = [head(("PIECE", kw), ("STATE", 18), ("PLAN", 16), ("PR", 7), ("DETAIL", 0))]
    state = v.cells["state"]
    lines.append(
        line(
            ("factory", kw, f"bold {P['text']}"),
            (state, 18, f"bold {FLAG_COLOR.get(v.flag) or P[STATE_COLOR.get(state, 'text')]}"),
            (v.cells["detail"], 0, P["text"]),
            (f"   {switches_text(v.cells['switches'])}", 0, P["sub"]),
        )
    )
    for r in pieces:
        c = r.cells
        lines.append(
            line(
                (c["key"], kw, P["text"]),
                (c["state"], 18, FLAG_COLOR.get(r.flag) or P[STATE_COLOR.get(c["state"], "sub")]),
                (c["plan"], 16, P["sub"]),
                (f"#{c['pr']}" if c["pr"] else "-", 7, P["blue"] if c["pr"] else P["dim"]),
                (c["detail"], 0, P["dim"]),
            )
        )
    lines.append(line(("next", kw, f"bold {P['yellow']}"), (nxt.cells["detail"], 0, P["text"])))
    return Text("\n").join(lines)


SOURCES = {
    "status": Source(
        name="status",
        what="pnpm factory:status from a checkout: the factory's verdict, one row a piece with its state and next command, the next step",
        commands=commands,
        every=300,
        parse=parse_status,
        render=render_status,
    ),
}
