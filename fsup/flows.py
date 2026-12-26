import json
import shlex
from dataclasses import dataclass

from fsup.config import OTHER_STEP, field_rule
from fsup.processes import Signal
from fsup.sources.ops import epoch, flat

EVERY = 30
KINDS = ((dict, "an object"), (list, "a list"), (str, "a string"), (bool, "a boolean"), ((int, float), "a number"))
# above this a number is milliseconds; as seconds it is the year 5138
MILLISECONDS = 1e11


@dataclass
class Moving:
    units: list
    marks: dict
    last: float | None


def flow_argv(flow: dict) -> list:
    return shlex.split(flow["read"])


def flow_age(flow: dict) -> float:
    # the share of the interval a Feed allows its own reads
    return flow.get("every", EVERY) * 0.9


def kind(value) -> str:
    return next((name for types, name in KINDS if isinstance(value, types)), "null")


def text(value) -> str:
    if value is None:
        return "-"
    return flat(value) if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def at(data: dict, key: str, path: str):
    for part in path.split("."):
        if not isinstance(data, dict) or part not in data:
            raise ValueError(f"{key} {path!r} is not in the answer")
        data = data[part]
    return data


def marked(flow: dict, data: dict) -> dict:
    path = flow["marks"]
    said = at(data, "marks", path)
    if isinstance(said, list):
        found = next((m for m in said if isinstance(m, dict)), None)
        if said and found is None:
            raise ValueError(f"marks {path!r} is a list without an object")
        return found or {}
    if not isinstance(said, dict):
        raise ValueError(f"marks {path!r} is {kind(said)}, not an object")
    return said


def moment(name: str, marks: dict) -> float | None:
    if not marks:
        return None
    if name not in marks:
        raise ValueError(f"last {name!r} is not one of the marks")
    value = marks[name]
    if value is None:
        return None
    when = value if kind(value) == "a number" else epoch(value) or 0
    when = when / 1000 if when > MILLISECONDS else when
    if not 0 < when < MILLISECONDS:
        raise ValueError(f"last {name!r} is {text(value)}, not a time")
    return when


def flow_data(flow: dict, answer: str) -> Moving:
    try:
        data = json.loads(answer)
    except ValueError as e:
        raise ValueError(f"not JSON: {e}") from e
    if not isinstance(data, dict):
        raise ValueError(f"the answer is {kind(data)}, not an object")
    path, units = flow["rows"], at(data, "rows", flow["rows"])
    if not isinstance(units, list):
        raise ValueError(f"rows {path!r} is {kind(units)}, not a list")
    for n, unit in enumerate(units, 1):
        if not isinstance(unit, dict):
            raise ValueError(f"rows {path!r}: row {n} is {kind(unit)}, not an object")
        if unit.get(flow["id"]) in (None, ""):
            raise ValueError(f"rows {path!r}: row {n} has no id {flow['id']!r}")
        if flow["step"] not in unit:
            raise ValueError(f"rows {path!r}: row {n} has no step {flow['step']!r}")
    marks = marked(flow, data) if flow.get("marks") else {}
    return Moving(units, marks, moment(flow["last"], marks) if flow.get("last") else None)


def by_step(flow: dict, units: list) -> dict:
    out = {step: [] for step in sorted(flow["steps"], key=lambda step: step in flow.get("done", []))}
    for unit in units:
        step = str(unit[flow["step"]])
        out.setdefault(step if step in out else OTHER_STEP, []).append(unit)
    return out


def holds(unit: dict, rule: str) -> bool:
    return all(text(unit.get(field)) == value or (not value and unit.get(field) is None) for field, value in field_rule(rule))


def needs_you(flow: dict, unit: dict) -> bool:
    return any(str(unit[flow["step"]]) == entry if entry in flow["steps"] else holds(unit, entry) for entry in flow.get("needs", []))


def flow_signal(flow: dict, moving: Moving) -> Signal:
    waiting, n = [unit for unit in moving.units if needs_you(flow, unit)], len(moving.units)
    columns = by_step(flow, waiting)
    held = {step: len(columns[step]) for step in flow.get("needs", []) if columns.get(step)}
    said, more = [f"{count} {step}" for step, count in held.items()], len(waiting) - sum(held.values())
    if more:
        said.append(f"{more}{' more' if said else ''} {'needs' if more == 1 else 'need'} you")
    return Signal(last=moving.last, ok=not waiting, result=", ".join(said) or f"{n} {flow['unit']}{'' if n == 1 else 's'}")
