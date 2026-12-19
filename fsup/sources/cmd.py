import json
import shlex

from rich.text import Text

from fsup.model import Row
from fsup.sources.base import Source
from fsup.theme import P


def escape(token: str) -> str:
    return token.replace("{", "{{").replace("}", "}}")


def commands(opts: dict) -> list:
    run = opts.get("run") or ""
    return [[escape(t) for t in shlex.split(run)]] if run.strip() else []


def parse(outputs, ctx, opts, config):
    out = outputs[0] if outputs else ""
    try:
        data = json.loads(out)
    except ValueError:
        data = None
    text = json.dumps(data, indent=2, ensure_ascii=False) if data is not None else out
    return [Row(cells={"line": line}, raw=data if data is not None else line) for line in text.splitlines()]


def render(rows, opts, ctx, width):
    head = Text.assemble(("$ ", P["dim"]), (opts.get("run") or 'no run = "..." set for this pane', P["teal"]))
    return Text("\n").join([head] + [Text(r.cells["line"].expandtabs(), style=P["text"]) for r in rows])


SOURCES = {
    "cmd": Source(name="cmd", what="any command you name, on a timer", commands=commands, every=30, parse=parse, render=render),
}
