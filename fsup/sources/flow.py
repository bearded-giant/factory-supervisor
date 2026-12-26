import shlex

from rich.style import Style
from rich.text import Text

from fsup.config import OTHER_STEP
from fsup.flows import EVERY, by_step, flow_age, flow_argv, flow_data, text
from fsup.model import Row
from fsup.sources.base import Source
from fsup.sources.github import cut
from fsup.sources.ops import flat
from fsup.sources.process import note
from fsup.sources.processes import attempt, read
from fsup.theme import FLAG_COLOR, P, head, line

NOTE_WIDTH, SHOW_WIDTH = 18, 40
ORDER = ("needs", "step", "other", "done")
STEP_COLOR = {"needs": P["red"], "step": P["blue"], "other": P["peach"], "done": P["dim"]}


def step_kind(flow: dict, step: str) -> str:
    if step == OTHER_STEP:
        return "other"
    return next((kind for kind in ("needs", "done") if step in flow.get(kind, [])), "step")


def unit_key(name: str, flow: dict, unit: dict) -> tuple:
    return "unit", f"{name}:{text(unit[flow['id']])}"


def unit_links(flow: dict, unit: dict) -> dict:
    links = {name: str(unit.get(flow.get(name)) or "") for name in ("task", "pr")}
    # a pull ends as a word of a gh command, so nothing but a number may
    links["pr"] = links["pr"] if links["pr"].isdigit() else ""
    return {"process": flow["process"], **{name: value for name, value in links.items() if value}}


async def units_of(runner, config, name: str) -> tuple:
    flow = config.flows[name]
    moving, error = attempt(await read(runner, flow_argv(flow), flow_age(flow)), flow_data, flow)
    return moving.units if moving else [], error


async def followed(runner, ctx, config) -> tuple:
    name = next((name for name, flow in config.flows.items() if flow["process"] == ctx.process), None)
    if name is None:
        return None, note(f"no flow for {ctx.process}")
    units, error = await units_of(runner, config, name)
    if error or not units:
        flow = config.flows[name]
        return None, error or note(f"no {flow['unit']} in flow {name}", shlex.join(flow_argv(flow)))
    return name, units


async def flow_gate(runner, ctx, config):
    name, units = await followed(runner, ctx, config)
    if name is None:
        return units
    flow, rows = config.flows[name], []
    columns, lead = by_step(flow, units), next(iter(flow.get("show", [])), None)
    heads = [{"step": step, "kind": step_kind(flow, step), "count": len(held)} for step, held in columns.items()]
    for i in range(max(map(len, columns.values()))):
        here = {step: held[i] for step, held in columns.items() if i < len(held)}
        needy = next((step for step in here if step_kind(flow, step) == "needs"), None)
        cells = {
            step: {
                "unit": text(unit[flow["id"]]),
                "note": cut(text(unit[lead]), NOTE_WIDTH) if unit.get(lead) is not None else "",
                "flag": "bad" if step_kind(flow, step) == "needs" else None,
            }
            for step, unit in here.items()
        }
        rows.append(
            Row(
                cells=cells,
                key=unit_key(name, flow, here[needy or next(iter(here))]),
                flag="bad" if needy else None,
                flag_key=f"process:{flow['process']}",
                raw={"flow": name, "columns": heads, "units": here},
                command=shlex.join(flow_argv(flow)),
                picks=[(step, cells[step]["unit"], unit_key(name, flow, unit)) for step, unit in here.items()],
                links={step: unit_links(flow, unit) for step, unit in here.items()},
            )
        )
    return rows


async def units_gate(runner, ctx, config):
    name, units = await followed(runner, ctx, config)
    if name is None:
        return units
    flow = config.flows[name]
    columns = sorted(by_step(flow, units).items(), key=lambda column: ORDER.index(step_kind(flow, column[0])))
    return [
        Row(
            cells={
                "id": text(unit[flow["id"]]),
                "step": text(unit[flow["step"]]),
                "kind": step_kind(flow, step),
                "show": {field: unit.get(field) for field in flow.get("show", [])},
                "task": unit.get(flow.get("task")),
                "pr": unit.get(flow.get("pr")),
            },
            key=unit_key(name, flow, unit),
            flag="bad" if step_kind(flow, step) == "needs" else None,
            flag_key=f"process:{flow['process']}",
            raw=unit,
            command=shlex.join(flow_argv(flow)),
            links=unit_links(flow, unit),
        )
        for step, held in columns
        for unit in held
    ]


async def unit_gate(runner, ctx, config):
    name = next((name for name in config.flows if ctx.unit.startswith(f"{name}:")), None)
    if name is None:
        return note(f"no unit {ctx.unit}")
    flow, (units, error) = config.flows[name], await units_of(runner, config, name)
    if error:
        return error
    unit, command = next((u for u in units if unit_key(name, flow, u) == ("unit", ctx.unit)), None), shlex.join(flow_argv(flow))
    if not unit:
        return note(f"no unit {ctx.unit}", command)
    needy = str(unit[flow["step"]]) in flow.get("needs", [])
    return [
        Row(
            cells={"field": flat(field), "value": text(value)},
            key=("unit", ctx.unit),
            flag="bad" if needy and field == flow["step"] else None,
            flag_key=f"process:{flow['process']}",
            raw=unit,
            command=command,
            links=unit_links(flow, unit),
        )
        for field, value in unit.items()
    ]


def noted(rows: list) -> Text | None:
    # a step can have any name, "line" too: what tells a note from a row is that it holds no data
    return line((rows[0].cells["line"], 0, P["dim"])) if rows and rows[0].raw is None else None


def render_flow(rows: list, opts: dict, ctx, width: int) -> Text:
    if not rows or rows[0].raw is None:
        return noted(rows) or Text("")
    heads = rows[0].raw["columns"]
    cols = {h["step"]: [r.cells[h["step"]] for r in rows if h["step"] in r.cells] for h in heads}
    titles = {h["step"]: f"  {h['step'].upper()} {h['count']}" for h in heads}
    uw = {step: max([0] + [len(c["unit"]) for c in held]) + 1 for step, held in cols.items()}
    w = {step: max(len(titles[step]) + 2, 2 + uw[step] + max([0] + [len(c["note"]) for c in held]) + 2) for step, held in cols.items()}
    out = [line(*[(titles[h["step"]], w[h["step"]], f"bold {STEP_COLOR[h['kind']]}") for h in heads])]
    for r in rows:
        cells, marks, x = [], [], 0
        chosen = next((step for step, _, key in r.picks if key == ("unit", ctx.unit)), None)
        for h in heads:
            step, c = h["step"], r.cells.get(h["step"]) or {"unit": "", "note": "", "flag": None}
            color = P["dim"] if h["kind"] == "done" else f"bold {FLAG_COLOR.get(c['flag'], P['text'])}"
            cells += [
                ("▸ " if step == chosen else "  ", 0, P["mauve"]),
                (c["unit"], uw[step], color),
                (c["note"], w[step] - 2 - uw[step], P["dim"]),
            ]
            if c["unit"]:
                marks.append((step, x + 2, x + 2 + len(c["unit"])))
            x += w[step]
        row = line(*cells)
        for step, start, end in marks:
            row.stylize(Style.from_meta({"pick": step}), start, end)
        out.append(row)
    return Text("\n").join(out)


def render_units(rows: list, opts: dict, ctx, width: int) -> Text:
    if rows and rows[0].raw is None:
        return noted(rows)
    links = [name for name in ("task", "pr") if any(r.cells[name] is not None for r in rows)]
    titles = ["ID", "STEP"] + [field.upper() for field in (rows[0].cells["show"] if rows else [])] + [name.upper() for name in links]
    body = []
    for r in rows:
        c = r.cells
        pr = f"#{c['pr']}" if str(c["pr"]).isdigit() else text(c["pr"])
        body.append(
            [c["id"], c["step"], *(cut(text(v), SHOW_WIDTH) for v in c["show"].values()), *({"task": text(c["task"]), "pr": pr}[name] for name in links)]
        )
    widths = [max([len(title)] + [len(cells[i]) for cells in body]) + 2 for i, title in enumerate(titles)]
    out = [head(("", 2), *zip(titles, widths))]
    for r, cells in zip(rows, body):
        kind = r.cells["kind"]
        styles = [P["dim"]] * len(cells) if kind == "done" else [f"bold {P['text']}", STEP_COLOR[kind]] + [P["sub"]] * (len(cells) - 2)
        mark = ("▸", 2, P["mauve"]) if r.key == ("unit", ctx.unit) else ("!", 2, FLAG_COLOR[r.flag]) if r.flag else ("", 2, None)
        out.append(line(mark, *zip(cells, widths, styles)))
    return Text("\n").join(out)


def render_unit(rows: list, opts: dict, ctx, width: int) -> Text:
    if rows and rows[0].raw is None:
        return noted(rows)
    w = max([5] + [len(r.cells["field"]) for r in rows]) + 2
    out = [head(("FIELD", w), ("VALUE", 0))]
    for r in rows:
        value = r.cells["value"]
        out.append(line((r.cells["field"], w, P["dim"]), (value, 0, FLAG_COLOR[r.flag] if r.flag else P["dim"] if value == "-" else P["text"])))
    return Text("\n").join(out)


def source(name: str, what: str, follows: str, render, gate) -> Source:
    # naming the followed value in the command is what makes a pane with none selected ask for one
    commands = [[f"<read of the flow on {{{follows}}}>"]]
    return Source(name, what, commands, EVERY, lambda outputs, ctx, opts, config: [], render, follows=(follows,), gate=gate)


SOURCES = {
    "flow": source("flow", "what moves through the selected process, by step", "process", render_flow, flow_gate),
    "units": source("units", "each unit of the selected process's flow, one a row", "process", render_units, units_gate),
    "unit": source("unit", "the selected unit, field by field", "unit", render_unit, unit_gate),
}
