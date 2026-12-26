import json
import os
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta

from fsup.config import FACTORY
from fsup.model import Row
from fsup.runner import age
from fsup.sources.board import documents, held
from fsup.sources.ops import SILENT_AFTER, dig, epoch, is_closing, message, tick_lines
from fsup.sources.sandboxes import relative
from fsup.status import counts

GRACE = 120
COUNT = "vercel_function_invocation_count_count"
STEP = re.compile(r"\*/([1-9]\d*)$")
AGENT_CRON = re.compile(r"/eve/([^/]+)/v1/cron/[^/]+$")
MISSED = "missed"
CHECK_INS = {"ok": (True, "ok"), "error": (False, "error"), "timeout": (False, "timeout"), "missed_checkin": (None, MISSED)}
STATE_FLAG = {"failed": "bad", "late": "warn"}
# the config field that gives a process each signal
NEEDS = {"calls": "path", "monitor": "monitor", "health": "health", "runs": "runs", "ticks": "file", "switch": "switch", "flow": "flow"}
# a scheduled agent makes a run only when it has work, and health is no run: neither can say a schedule was missed
UNTIMED = ("health", "runs")
# the result of these is a count or free text, not how the newest run ended
UNSAID = ("runs", "ticks")
# a bad answer from these holds now, whatever ran before it; a flow's mark is the time of a run, never how it ended
STANDING = ("health", "flow")
READY = (None, "ready")
BAD_RUNS = ("failed", "error")
NOUN = {"calls": "call", "monitor": "check-in", "flow": "mark"}
DAY = 86400
RESULT_WIDTH = 24
FACTORY_LIVE = "factory.live"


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
    health: str | None = None
    runs: str | None = None
    file: str | None = None
    store: str | None = None
    flow: str | None = None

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
    cost: float | None = None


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


def next_fire(schedule: str, now: float) -> float | None:
    if not interval(schedule):
        return None
    minute, hour = schedule.split()[:2]
    step = STEP.match(minute)
    minutes = [int(minute)] if minute.isdigit() else range(0, 60, int(step[1]) if step else 1)
    hours = [int(hour)] if hour.isdigit() else range(24)
    midnight = now - now % DAY
    fires = (midnight + day * DAY + h * 3600 + m * 60 for day in (0, 1) for h in hours for m in minutes)
    return next((at for at in fires if at > now), None)


def due_text(due: float, now: float) -> str:
    at = datetime.fromtimestamp(due)
    return at.strftime("%H:%M" if at.date() == datetime.fromtimestamp(now).date() else "%b %d %H:%M")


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
                    store=project.get("edge_config"),
                )
            )
    return out


def with_agents(project: dict, found: list) -> list:
    out = list(found)
    for agent in project.get("agent", []):
        at = next((i for i, p in enumerate(out) if p.name == agent["name"]), len(out))
        cron = out[at] if at < len(out) else Process(project["name"], agent["name"], "agent", vercel=project["vercel"], store=project.get("edge_config"))
        out[at : at + 1] = [
            replace(
                cron,
                kind=agent.get("kind") or "agent",
                every=agent.get("every") or cron.every,
                monitor=agent.get("monitor") or cron.monitor,
                switch=agent.get("switch") or cron.switch,
                health=project["host"].rstrip("/") + agent["health"] if agent.get("health") else None,
                runs=agent.get("runs"),
            )
        ]
    return out


def tick_processes(specs: list) -> list:
    return [Process(t["group"], t["name"], "tick", t.get("every"), file=os.path.expanduser(t["file"])) for t in specs]


def window(text: str) -> Window:
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("query"), dict) or not isinstance(data.get("data"), list):
        raise ValueError("vercel metrics: no query and data")
    query = data["query"]
    span = epoch(query["endTime"]) - epoch(query["startTime"])
    return Window(span, timedelta(**query["granularity"]).total_seconds(), [c for c in data["data"] if c[COUNT]])


def own_calls(vercel: str, path: str, seen: Window, listed: set) -> list:
    own, tail = (vercel, bare(path)), (vercel, last_part(path))
    mine = []
    for c in seen.calls:
        at = (c["projectName"], c["requestPath"])
        if at == own or (at not in listed and (at[0], last_part(at[1])) == tail):
            mine.append(c)
    return mine


def call_signal(p: Process, seen: Window, listed: set) -> Signal:
    mine = own_calls(p.vercel, p.path, seen, listed)
    if not mine:
        return Signal(silent=seen.span)
    last = max(c["timestamp"] for c in mine)
    codes = sorted({int(c["httpStatus"]) for c in mine if c["timestamp"] == last and str(c["httpStatus"]).isdigit()})
    good, bad = any(200 <= code < 400 for code in codes), any(code >= 400 for code in codes)
    return Signal(last=epoch(last), ok=True if good else False if bad else None, result=" ".join(map(str, codes)))


def newest(signals: dict) -> str | None:
    def rank(name: str) -> tuple:
        s = signals[name]
        return name in STANDING and s.ok is False, 0 if name in STANDING else s.last or 0, s.ok is False

    return max((name for name, s in signals.items() if s), key=rank, default=None)


def last_run(signals: list) -> float | None:
    return max((s.last for s in signals if s.last), default=None)


def calls(processes: list, near: str | None, far: str | None, grace: float = GRACE) -> dict:
    short, long = (window(text) if text is not None else None for text in (near, far))
    processes = [p for p in processes if p.path]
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


def no_check_in(slug: str, text: str) -> str:
    found = {str(m.get("status")) for m in json.loads(text) if m["slug"] == slug}
    if not found:
        return "no monitor with this slug"
    return "no check-in from production" if "active" in found else f"{min(found)} in sentry"


def health(text: str) -> Signal:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("health: no object")
    status = data.get("status")
    if data.get("ok") is True and status in READY:
        return Signal(ok=True, result=status or "ok")
    return Signal(ok=False, result="not ok" if status in READY else str(status))


def run_list(text: str) -> list:
    pages = documents(text)
    if not pages or not all(isinstance(page, dict) and isinstance(page.get("runs"), list) for page in pages):
        raise ValueError("vercel agent-runs: no runs list")
    # a run that moves while the pages are read can be on two of them
    return list({r["id"]: r for page in reversed(pages) for r in page["runs"]}.values())


def own_runs(label: str | None, listed: list) -> list:
    return [r for r in listed if label and (r.get("trigger") or {}).get("label") == label]


def runs(processes: list, text: str) -> dict:
    listed, out = run_list(text), {}
    for p in processes:
        mine = own_runs(p.runs, listed)
        last = max(mine, key=lambda r: epoch(r["updatedAt"]) or 0, default=None)
        out[p.id] = Signal(
            last=epoch(last["updatedAt"]) if last else None,
            ok=last["status"] not in BAD_RUNS if last else None,
            result=f"{len(mine)} run{'' if len(mine) == 1 else 's'}",
            cost=sum((r.get("usage") or {}).get("costUsd") or 0 for r in mine),
        )
    return out


def tick_rows(text: str) -> list:
    rows = []
    # splitlines would also cut a row at a line separator inside its text
    for row in text.split("\n"):
        try:
            row = json.loads(row)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("start"), (int, float)):
            rows.append(row)
    if not rows:
        raise ValueError("ticks: no row")
    return rows


def ticks(now: float, text: str) -> Signal:
    rows = tick_rows(text)
    last = max(rows, key=lambda r: r["start"])
    said = str(last.get("result") or "").strip().splitlines()
    spent = sum(r.get("cost") or 0 for r in rows if now - r["start"] <= DAY) if any("cost" in r for r in rows) else None
    ok = last.get("ok") if isinstance(last.get("ok"), bool) else None
    return Signal(last=last["start"], ok=ok, result=said[0][:RESULT_WIDTH] if said else "", cost=spent)


def switch_items(projects: list) -> list:
    tables = [(project, table) for project in projects for table in [*project.get("cron", {}).values(), *project.get("agent", [])]]
    return list(dict.fromkeys((project["edge_config"], entry.partition(":")[0]) for project, table in tables for entry in table.get("switch", [])))


def item_value(text: str):
    item = json.loads(text)
    if not isinstance(item, dict) or "value" not in item:
        raise ValueError("edge config item has no value")
    return item["value"]


def switch_values(store: str, entries: list, items: dict) -> dict:
    out = {}
    for entry in entries:
        item, _, path = entry.partition(":")
        if (store, item) in items:
            try:
                on = dig(items[store, item], path.split("."))
            except (KeyError, TypeError):
                on = None
            out[entry] = on if isinstance(on, bool) else None
    return out


def switches(processes: list, items: dict) -> dict:
    out = {}
    for p in processes:
        said = switch_values(p.store, p.switch, items)
        off = next((entry for entry, on in said.items() if on is False), None)
        lost = next((entry for entry, on in said.items() if on is None), None)
        if off:
            out[p.id] = Signal(off=True, note=f"switch {off} off")
        elif all(entry in said for entry in p.switch):
            out[p.id] = Signal(note=f"switch {lost} not found" if lost else "")
    return out


def silence(timed: list, now: float) -> float:
    last = last_run(timed)
    return now - last if last else max((s.silent or 0 for s in timed), default=0)


def missed(signals: dict) -> bool:
    # only a monitor says so: a tick's result is free text
    return bool(signals.get("monitor")) and signals["monitor"].result == MISSED


def answers(signals: dict) -> dict:
    # a switch that is on says nothing about a run
    return {name: s for name, s in signals.items() if s and name != "switch"}


def timed(signals: dict) -> dict:
    # a flow without a mark has no time to hold a schedule to
    return {name: s for name, s in signals.items() if name not in UNTIMED and (name != "flow" or s.last)}


def state(signals: dict, every: float | None, now: float, grace: float = GRACE) -> tuple:
    switch = signals.get("switch")
    if switch and switch.off:
        return "off", switch.note
    seen = answers(signals)
    if not seen:
        gone = [name for name, s in signals.items() if not s]
        return "unknown", f"no signal: {', '.join(gone)}" if gone else "no signal"
    name = newest(seen)
    run = seen[name]
    if run.ok is False:
        return "failed", run.result if name == "flow" else f"{name} {run.result}".rstrip()
    if missed(seen):
        return "late", "monitor missed a check-in"
    clocks = list(timed(seen).values())
    if every and not clocks:
        return "idle", ""
    quiet = silence(clocks, now)
    if every and quiet > 2 * every + grace:
        return "late", f"no run for {age(quiet)}, every {age(every)}"
    return ("idle" if not every and not last_run(seen.values()) else "ok"), ""


def why(signals: dict, every: float | None, now: float, grace: float = GRACE) -> str:
    what, waits = state(signals, every, now, grace)
    if what == "off":
        return waits.removesuffix("off") + "is off"
    if what == "unknown":
        return waits
    seen = answers(signals)
    clocks, mark = timed(seen), seen.get("flow")
    name, quiet = newest(seen), silence(list(clocks.values()), now)
    latest = max(clocks, key=lambda name: clocks[name].last or 0, default=None)
    run, gap = seen[name], f"no {NOUN.get(latest, 'run')} for {age(quiet)}"
    if what == "late":
        return (waits if missed(seen) else gap) + (f", expected every {age(every)}" if every else "")
    if what == "idle" and every:
        return f"no call or check-in to time it by, expected every {age(every)}"
    if what == "idle":
        return f"{gap if quiet else 'no run seen'}, no interval set"
    if what == "failed" and name == "flow":
        return f"{run.result} in its flow"
    if what == "ok" and mark and mark.last and (name == "flow" or mark.last > (run.last or 0)):
        return f"last mark {age(now - mark.last)} ago"
    if what == "ok" and run.silent:
        return f"{gap}, in time for every {age(every)}"
    result = run.result or "with no status"
    if name in UNSAID:
        result = {True: "ok", False: "failed"}.get(run.ok, "with no status")
    lead = "answered" if name == "calls" and what == "ok" else name if name == "health" else f"last {NOUN.get(name, 'run')}"
    return f"{lead} {result}" + (f", {age(now - run.last)} ago" if run.last else "")


def process_rows(processes: list, signals: dict, now: float, grace: float = GRACE) -> list:
    rows = []
    for p in processes:
        own = {name: got.get(p.id) for name, got in signals.items() if getattr(p, NEEDS[name])}
        what, waits = state(own, p.every, now, grace)
        run = own.get(newest(own)) or Signal()
        last, beat = last_run(filter(None, own.values())), last_run([s for name, s in own.items() if s and name not in UNTIMED])
        due = next((s.next for s in own.values() if s and s.next), None) or ((next_fire(p.schedule or "", now) or beat + p.every) if beat and p.every else None)
        cells = {
            "group": p.group,
            "name": p.name,
            "kind": p.kind,
            "state": what,
            "last": age(now - last) if last else "",
            "result": run.result,
            "every": age(p.every) if p.every else p.schedule or "on request",
            "next": due_text(due, now) if due else "",
            "cost": next((s.cost for s in own.values() if s and s.cost is not None), None),
            "waits": waits or (own.get("switch") or Signal()).note,
        }
        raw = {"id": p.id, **asdict(p), "signals": {name: asdict(s) if s else None for name, s in own.items()}}
        raw |= {"why": why(own, p.every, now, grace), "at": now}
        rows.append(Row(cells=cells, key=("process", p.id), flag=STATE_FLAG.get(what), flag_key=f"process:{p.id}", raw=raw))
    return rows


def lane_processes(limits: dict) -> list:
    return [Process(FACTORY, name, "lane") for name in limits.get("lane") or {}]


def last_close(text: str) -> float:
    return max((epoch(data.get("timestamp")) or 0 for data in tick_lines(text) if is_closing(message(data))), default=0)


def tick_silence(closed: float | None, now: float) -> float | None:
    if closed is None or now - closed <= SILENT_AFTER:
        return None
    return now - closed if closed else SILENT_AFTER


def lane_switches(rows: list, lane: str) -> dict:
    return {r.cells["path"]: r.cells["on"] for r in rows if r.cells["path"] == FACTORY_LIVE or r.raw["path"][1:2] == [lane]}


def lane_off(paths: dict) -> str | None:
    if paths.get(FACTORY_LIVE) is False:
        return FACTORY_LIVE
    # a lane has a switch in each repo, and one that is on keeps it working
    own = [path for path in paths if path != FACTORY_LIVE]
    return own[0] if own and not any(paths[path] for path in own) else None


def lane_state(off: str | None, stuck: str, quiet: float | None, work: str, lost: list) -> tuple:
    gone = f"no signal: {', '.join(lost)}" if lost else ""
    if off:
        return "off", f"switch {off} off", f"switch {off} is off"
    if "board" in lost:
        return "unknown", gone, gone
    if stuck:
        return "failed", stuck, f"tasks still stand: {stuck}"
    if quiet:
        return "late", f"tick silent {age(quiet)}", f"no tick has closed for {age(quiet)}"
    if work:
        return "ok", gone, work
    if "runs" in lost or "pulls" in lost:
        return "unknown", gone, gone
    return "idle", gone, "no live run, no open pull"


def lane_rows(limits: dict, got: dict, reads: dict, now: float) -> list:
    boxes, prs, tasks = (got[name] or [] for name in ("runs", "pulls", "board"))
    lost, stands, quiet = [name for name, said in got.items() if said is None], held(tasks), tick_silence(got["tick"], now)

    def share(name: str, mine: list, cap) -> str:
        return f"{'-' if name in lost else len(mine)}/{'-' if cap is None else cap}"

    rows = []
    for p in lane_processes(limits):
        caps = limits["lane"][p.name] or {}
        # one at a time through the rule the limits pane counts by, so its numbers are these lists' lengths
        live = [b["name"] for b in boxes if counts([b], [], limits)["live"].get(p.name)]
        pulls = [f"#{pr['number']}" for pr in prs if counts([], [pr], limits)["open"].get(p.name)]
        starts = [relative(b.get("created") or "") for b in boxes if b["tags"].get("lane") == p.name]
        started = min((minutes for minutes, _ in filter(None, starts)), default=None)
        mine = [t for t in tasks if t["id"] in stands and (t["raw"].get("labels") or {}).get("lane") == p.name]
        states = [(sum(t["state"] == what for t in mine), what) for what in ("blocked", "failed")]
        work = [(len(live), "live run"), (len(pulls), "open pull")]
        paths = lane_switches(got["switch"] or [], p.name)
        what, waits, reason = lane_state(
            lane_off(paths),
            ", ".join(f"{n} {name}" for n, name in states if n),
            quiet,
            ", ".join(f"{n} {name}{'' if n == 1 else 's'}" for n, name in work if n),
            lost,
        )
        runs, opened = share("runs", live, caps.get("live_runs")), share("pulls", pulls, caps.get("open_pulls"))
        cells = {
            "group": p.group,
            "name": p.name,
            "kind": p.kind,
            "state": what,
            "last": "" if started is None else age(started * 60),
            "result": f"{runs} runs {opened} pulls",
            "every": "",
            "next": "",
            "cost": None,
            "waits": waits,
        }
        notes = {
            "runs": " ".join([runs, *live]),
            "pulls": " ".join([opened, *pulls]),
            "board": ", ".join(f"{t['name']} {t['state']}" for t in mine) or "no task stands blocked or failed",
            "switch": "" if paths else "none for this lane",
            "tick": f"silent {age(quiet)}" if quiet else f"closed {age(now - (got['tick'] or 0))} ago",
        }
        raw = {"id": p.id, **asdict(p), "signals": {name: None if name in lost else asdict(Signal(note=note)) for name, note in notes.items()}}
        raw |= {"reads": {**reads, "switch": {**reads["switch"], "paths": paths}}, "why": reason, "at": now}
        rows.append(Row(cells=cells, key=("process", p.id), flag=STATE_FLAG.get(what), flag_key=f"process:{p.id}", raw=raw))
    return rows
