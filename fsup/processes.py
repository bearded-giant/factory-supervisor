import json
import re
from dataclasses import asdict, dataclass, field
from datetime import timedelta

from fsup.model import Row
from fsup.runner import age
from fsup.sources.ops import epoch, stamp

GRACE = 120
COUNT = "vercel_function_invocation_count_count"
STEP = re.compile(r"\*/([1-9]\d*)$")
AGENT_CRON = re.compile(r"/eve/([^/]+)/v1/cron/[^/]+$")
MISSED = "missed"
CHECK_INS = {"ok": (True, "ok"), "error": (False, "error"), "timeout": (False, "timeout"), "missed_checkin": (None, MISSED)}
STATE_FLAG = {"failed": "bad", "late": "warn"}


@dataclass
class Process:
    group: str
    name: str
    kind: str
    every: int | None = None
    vercel: str | None = None
    path: str | None = None
    monitor: str | None = None
    switch: list = field(default_factory=list)
    schedule: str | None = None

    @property
    def id(self) -> str:
        return f"{self.group}/{self.name}"


@dataclass
class Signal:
    last: float | None = None
    ok: bool | None = None
    result: str = ""
    silent: float | None = None
    next: float | None = None
    note: str = ""
    off: bool = False


@dataclass
class Window:
    span: float
    bucket: float
    calls: list


def interval(schedule: str) -> int | None:
    parts = schedule.split()
    if len(parts) != 5 or parts[2:] != ["*"] * 3:
        return None
    minute, hour = parts[:2]
    step = STEP.match(minute)
    if hour == "*" and minute == "*":
        return 60
    if hour == "*" and step:
        return int(step[1]) * 60
    if hour == "*" and minute.isdigit():
        return 3600
    return 86400 if hour.isdigit() and minute.isdigit() else None


def bare(path: str) -> str:
    # crons list keeps a cron's query string, metrics drops it from requestPath
    return path.partition("?")[0]


def last_part(path: str) -> str:
    return bare(path).rstrip("/").rsplit("/", 1)[-1]


def crons(text: str) -> list:
    data = json.loads(text)
    found = data.get("crons") if isinstance(data, dict) else None
    if not isinstance(found, list):
        raise ValueError("vercel crons: no crons list")
    return [(c["path"], c["schedule"]) for c in found]


def cron_processes(projects: list, found: dict) -> list:
    out = []
    for project in projects:
        specs, hide = project.get("cron", {}), project.get("hide", [])
        taken = {spec["name"] for spec in specs.values() if spec.get("name")}
        for path, schedule in found.get(project["vercel"], []):
            if path in hide:
                continue
            spec = specs.get(path, {})
            name = spec.get("name")
            if not name:
                agent = AGENT_CRON.match(bare(path))
                name = agent[1] if agent else last_part(path)
                name = path if name in taken else name
                taken.add(name)
            out.append(
                Process(
                    group=project["name"],
                    name=name,
                    kind="cron",
                    every=spec.get("every") or interval(schedule),
                    vercel=project["vercel"],
                    path=path,
                    monitor=spec.get("monitor") or (project["monitors"] + last_part(path) if project.get("monitors") else None),
                    switch=spec.get("switch", []),
                    schedule=schedule,
                )
            )
    return out


def window(text: str) -> Window:
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("query"), dict) or not isinstance(data.get("data"), list):
        raise ValueError("vercel metrics: no query and data")
    query = data["query"]
    span = epoch(query["endTime"]) - epoch(query["startTime"])
    return Window(span, timedelta(**query["granularity"]).total_seconds(), [c for c in data["data"] if c[COUNT]])


def call_signal(p: Process, seen: Window, listed: set) -> Signal:
    own, tail = (p.vercel, bare(p.path)), (p.vercel, last_part(p.path))
    mine = []
    for c in seen.calls:
        at = (c["projectName"], c["requestPath"])
        if at == own or (at not in listed and (at[0], last_part(at[1])) == tail):
            mine.append(c)
    if not mine:
        return Signal(silent=seen.span)
    last = max(c["timestamp"] for c in mine)
    codes = sorted({int(c["httpStatus"]) for c in mine if c["timestamp"] == last and str(c["httpStatus"]).isdigit()})
    good, bad = any(200 <= code < 400 for code in codes), any(code >= 400 for code in codes)
    return Signal(last=epoch(last), ok=True if good else False if bad else None, result=" ".join(map(str, codes)))


def newest(signals: dict) -> str | None:
    return max((name for name, s in signals.items() if s), key=lambda name: (signals[name].last or 0, signals[name].ok is False), default=None)


def calls(processes: list, near: str | None, far: str | None, grace: float = GRACE) -> dict:
    short, long = (window(text) if text is not None else None for text in (near, far))
    listed = {(p.vercel, bare(p.path)) for p in processes}
    out = {}
    for p in processes:
        recent, older = (call_signal(p, seen, listed) if seen else None for seen in (short, long))
        fits = short and p.every and 2 * p.every + grace <= short.span
        if fits or (recent and recent.last):
            got = recent
        elif not short and long and p.every and p.every < long.bucket:
            # a bucket's start can be a whole bucket older than its call: alone it would read a healthy cron late
            got = None
        else:
            got = older
        if got:
            out[p.id] = got
    return out


def monitor(processes: list, text: str) -> dict:
    found = json.loads(text)
    if not isinstance(found, list):
        raise ValueError("sentry monitor list: no list of monitors")
    active = {m["slug"]: m.get("environments") or [] for m in found if m.get("status") == "active"}
    out = {}
    for p in processes:
        envs = active.get(p.monitor, [])
        env = next((e for e in envs if e.get("name") == "production"), envs[0] if len(envs) == 1 else {})
        if env.get("status") in CHECK_INS:
            ok, result = CHECK_INS[env["status"]]
            out[p.id] = Signal(last=epoch(env.get("lastCheckIn")), ok=ok, result=result, next=epoch(env.get("nextCheckIn")))
    return out


def state(signals: dict, every: float | None, now: float, grace: float = GRACE) -> tuple:
    seen = {name: s for name, s in signals.items() if s}
    switched = next((s for s in seen.values() if s.off), None)
    if switched:
        return "off", switched.note
    if not seen:
        return "unknown", f"no signal: {', '.join(signals)}" if signals else "no signal"
    name = newest(seen)
    run = seen[name]
    if run.ok is False:
        return "failed", f"{name} {run.result}"
    missed = next((name for name, s in seen.items() if s.result == MISSED), None)
    if missed:
        return "late", f"{missed} missed a check-in"
    quiet = now - run.last if run.last else max((s.silent or 0 for s in seen.values()))
    if every and quiet > 2 * every + grace:
        return "late", f"no run for {age(quiet)}, every {age(every)}"
    return ("idle" if not every and not run.last else "ok"), ""


def process_rows(processes: list, signals: dict, now: float, grace: float = GRACE) -> list:
    rows = []
    for p in processes:
        own = {name: got.get(p.id) for name, got in signals.items() if name != "monitor" or p.monitor}
        what, waits = state(own, p.every, now, grace)
        run = own.get(newest(own)) or Signal()
        due = next((s.next for s in own.values() if s and s.next), None) or (run.last + p.every if run.last and p.every else None)
        cells = {
            "group": p.group,
            "name": p.name,
            "kind": p.kind,
            "state": what,
            "last": age(now - run.last) if run.last else "",
            "result": run.result,
            "every": age(p.every) if p.every else p.schedule or "on request",
            "next": stamp(due) if due else "",
            "cost": None,
            "waits": waits,
        }
        raw = {"id": p.id, **asdict(p), "signals": {name: asdict(s) if s else None for name, s in own.items()}}
        rows.append(Row(cells=cells, key=("process", p.id), flag=STATE_FLAG.get(what), flag_key=f"process:{p.id}", raw=raw))
    return rows
