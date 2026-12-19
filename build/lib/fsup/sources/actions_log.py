import json
from datetime import datetime

from rich.text import Text

from fsup.config import state_dir
from fsup.model import Row
from fsup.sources.base import Source
from fsup.theme import P, head, line


def log_path(config=None):
    return getattr(config, "actions_log", None) or state_dir() / "actions.log"


def when(stamp: str) -> str:
    try:
        return datetime.fromisoformat(stamp).astimezone().strftime("%H:%M:%S")
    except (TypeError, ValueError):
        return str(stamp or "")[:8]


def change(entry: dict) -> str:
    before, after = entry.get("before"), entry.get("after")
    if before is None and after is None:
        return ""
    return f"{before} → {after}"


def parse(outputs, ctx, opts, config):
    path = log_path(config)
    if not path.exists():
        return []
    rows = []
    for text in path.read_text(encoding="utf-8").splitlines():
        try:
            e = json.loads(text)
        except ValueError:
            continue
        ok = e.get("exit") == 0
        result = "ok" if ok else e.get("error") or f"exit {e.get('exit')}"
        cells = {"time": when(e.get("time")), "action": e.get("action", ""), "target": e.get("target", ""), "change": change(e), "result": result}
        rows.append(Row(cells=cells, flag=None if ok else "bad", flag_key=f"action:{e.get('time')}", raw=e))
    return rows[::-1]


def render(rows, opts, ctx, width):
    lines = [head(("TIME", 10), ("ACTION", 10), ("TARGET", 28), ("CHANGE", 16), ("RESULT", 0))]
    for r in rows:
        c = r.cells
        lines.append(
            line(
                (c["time"], 10, P["dim"]),
                (c["action"], 10, P["peach"]),
                (c["target"], 28, P["text"]),
                (c["change"], 16, P["sub"]),
                (c["result"], 0, P["red"] if r.flag else P["green"]),
            )
        )
    return Text("\n").join(lines)


SOURCES = {
    "actions": Source(name="actions", what="what this app changed, and when", commands=[], every=5, parse=parse, render=render),
}
