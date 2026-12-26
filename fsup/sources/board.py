import json
import re
import time
from datetime import datetime, timedelta, timezone

from rich.style import Style
from rich.text import Text

from fsup.model import Row
from fsup.runner import age
from fsup.sources.base import BOARD, PR_LISTS, Source, checks_summary, greptile, merge_prs, old_head
from fsup.theme import FLAG_COLOR, GLYPH, P, glyph, head, line

DONE = {"completed", "canceled", "failed"}
COLUMN = {
    "adapter-plan": "plan",
    "plan": "plan",
    "adapter-build": "build",
    "build": "build",
    "fix": "fix",
    "land": "land",
    "adapter-proof": "proof",
    "proof": "proof",
}
STAGES = ("queued", "running", "review", "fix", "merge", "landed", "blocked")
COLUMN_OF = {"failed": "blocked"}
PIECE_ORDER = ("fix", "running", "review", "merge", "blocked", "failed", "landed", "queued", "parked", "canceled")
STAGE_COLOR = {
    "queued": "sub",
    "running": "yellow",
    "review": "blue",
    "fix": "peach",
    "merge": "teal",
    "landed": "green",
    "blocked": "red",
    "failed": "red",
    "parked": "dim",
    "canceled": "dim",
}
HELD_VIEW = {"blocked", "failed"}
EVENT_COLOR = {
    "created": "sub",
    "ready": "blue",
    "claimed": "yellow",
    "completed": "green",
    "blocked": "red",
    "failed": "red",
    "canceled": "dim",
    "released": "peach",
    "unblocked": "blue",
    "message": "text",
    "labels": "teal",
}
FEED_KEEP = 500
NAME_MAX = 40
ASIDE = re.compile(r"\s*\(https?://[^)]*\)")
TICK_NOTE = re.compile(r"^(?:(\S+) is parked \(|plan (\S+) is done:)")
MENTION = re.compile(r"@\[vercel:(\w+):[^\]]*\]")
INLINE = re.compile(r"\*\*(.+?)\*\*|`([^`]+)`")


def wanted(opts: dict) -> list:
    return [s.strip() for s in str(opts.get("state") or "").split(",") if s.strip()]


def held_view(opts: dict) -> bool:
    return bool(wanted(opts)) and set(wanted(opts)) <= HELD_VIEW


PAGE = 200


def next_page(argv: list, stdout: str) -> list | None:
    try:
        return next_after(argv, json.loads(stdout))
    except ValueError:
        return None


def next_after(argv: list, data) -> list | None:
    if list(argv[:3]) != ["vercel", "board", "tasks"]:
        return None
    cursor = data.get("cursor") if isinstance(data, dict) else None
    size = int(argv[argv.index("-n") + 1]) if "-n" in argv else 50
    if not cursor or len(data.get("tasks") or []) < size:
        return None
    argv = list(argv)
    if "--after" in argv:
        argv[argv.index("--after") + 1] = cursor
    else:
        argv += ["--after", cursor]
    return argv


def documents(text: str) -> list:
    dec, i, out = json.JSONDecoder(), 0, []
    text = text.strip()
    while i < len(text):
        obj, i = dec.raw_decode(text, i)
        out.append(obj)
        while i < len(text) and text[i].isspace():
            i += 1
    return out


def task_list(state: str = "all", label: bool = False) -> list:
    return ["vercel", "board", "tasks", "{channel}", "--state", state, *(["--label", "{label}"] if label else []), "--json", "-n", str(PAGE), *BOARD]


def tail(opts: dict) -> list:
    return [["vercel", "board", "tail", "{channel}", "--last", "50", "--json", *(["--label", "{label}"] if opts.get("label") else []), *BOARD]]


def one_line(text) -> str:
    return " ".join(str(text or "").split())


def short_name(text) -> str:
    lines = [s.strip() for s in str(text or "").splitlines()]
    key = next((s[4:].strip() for s in lines if s.startswith("key:")), "")
    if key:
        return key.rsplit("/", 1)[-1]
    first = " ".join(ASIDE.sub("", next((s for s in lines if s), "")).split())
    note = TICK_NOTE.match(first)
    if note:
        return f"{note[1]} parked" if note[1] else f"plan {note[2]} done"
    return first if len(first) <= NAME_MAX else first[: NAME_MAX - 1].rstrip() + "…"


def pr_url(result) -> str | None:
    first = str(result or "").split(" ", 1)[0]
    return first if first.startswith("http") else None


def short_result(result) -> str:
    parts = str(result or "").split()
    if parts and parts[0].startswith("http"):
        return " ".join([f"PR #{parts[0].rstrip('/').rsplit('/', 1)[-1]}", *(p[:7] for p in parts[1:2])])
    return " ".join(p[:7] if len(p) == 40 else p for p in parts)


def stamp(text) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def count(value) -> int:
    return int(value) if str(value).isdigit() else 0


def job_of(lane, step: str) -> str:
    if step == "fix":
        return {"proof": "proof", "feedback": "feedback-fix"}.get(lane, "pr-fix")
    return {"finding": "feedback", "data-warden-fix": "data-warden"}.get(step, step)


def task(m: dict, config, item: dict | None = None) -> dict:
    labels = m.get("labels") or {}
    t = m.get("task") or {}
    step = labels.get("step") or ""
    tries = ((config.limits.get("job") or {}).get(job_of(labels.get("lane"), step)) or {}).get("tries", 2)
    state = t.get("state") or labels.get("board.task") or ""
    blocked = t.get("blocked") or {}
    held = state == "blocked" and blocked
    return {
        "id": m.get("id"),
        "name": short_name(m.get("text")),
        "piece": labels.get("piece"),
        "branch": labels.get("branch"),
        "step": step,
        "state": state,
        "result": t.get("result"),
        "reason": one_line(blocked.get("reason") if held else t.get("reason")),
        "kind": str(blocked.get("kind") or "") if held else "",
        "runs": count(labels.get("runs")),
        "tries": count(tries),
        "budget": labels.get("budget"),
        "claim": t.get("claim") or {},
        "blocked": blocked,
        "needs": t.get("needs") or [],
        "replies": count((item or {}).get("replies")),
        "last": (item or {}).get("last") or {},
        "raw": m,
    }


def load_tasks(outputs: list, config) -> list:
    return [task(item.get("message") or {}, config, item) for text in outputs for doc in documents(text) for item in doc.get("tasks") or []]


def created(t: dict) -> str:
    return str((t.get("raw") or {}).get("createdAt") or "")


def parking(t: dict) -> bool:
    return t["state"] == "blocked" and str((t.get("blocked") or {}).get("reason") or "").startswith("park:")


PARKS = "the tick settles a park"


# every blocked or failed task: "" while it still holds something up, else why it is past
def standing(tasks: list) -> dict:
    branch_piece = {t["branch"]: t["piece"] for t in tasks if t["piece"] and t["branch"]}

    def group(t: dict) -> str:
        return t["piece"] or branch_piece.get(t["branch"]) or t["branch"] or t["id"]

    landed = {group(t) for t in tasks if t["step"] == "land" and t["state"] == "completed"}
    waited = {n for t in tasks if t["state"] not in DONE for n in t["needs"]}
    newest: dict = {}
    for t in tasks:
        key = (group(t), t["step"])
        if key not in newest or created(t) >= created(newest[key]):
            newest[key] = t
    out = {}
    for t in tasks:
        g, why = group(t), ""
        if t["state"] == "blocked":
            if parking(t):
                why = PARKS
            elif COLUMN.get(t["step"]) in ("plan", "build", "fix") and g in landed:
                why = "its piece landed"
        elif t["state"] == "failed":
            if newest[(g, t["step"])] is not t:
                why = "a newer try replaced it"
            elif g in landed:
                why = "its piece landed"
            elif g == t["id"] and t["id"] not in waited:
                why = "nothing waits on it"
        else:
            continue
        out[t["id"]] = why
    return out


def held(tasks: list) -> set:
    return {tid for tid, why in standing(tasks).items() if not why}


def truthy(value) -> bool:
    return value is True or str(value).lower() in ("1", "true", "yes", "on")


def budget_rest(label, now: float) -> str | None:
    day = datetime.fromtimestamp(now, timezone.utc).date()
    if label == f"d-{day.isoformat()}":
        return "budget rest until 00:00 UTC"
    if label == f"w-{(day - timedelta(days=day.weekday())).isoformat()}":
        return "budget rest until Mon 00:00 UTC"
    return None


def task_flag(t: dict, held_ids: set) -> str | None:
    if t["id"] in held_ids:
        return "bad"
    if t["state"] == "blocked":
        return None
    if t["state"] not in DONE and t["runs"] >= t["tries"]:
        return "warn"
    return None


def worst(flags) -> str | None:
    flags = set(flags)
    return "bad" if "bad" in flags else "warn" if "warn" in flags else None


def piece_row(name: str, ts: list, by_number: dict, by_branch: dict, held_ids: set, now: float) -> Row:
    branch = next((t["branch"] for t in ts if t["piece"] and t["branch"]), None)
    url = next((pr_url(t["result"]) for t in reversed(ts) if COLUMN.get(t["step"]) == "build" and pr_url(t["result"])), None)
    tail_number = url.rstrip("/").rsplit("/", 1)[-1] if url else None
    pr = by_number.get(tail_number) or by_branch.get(branch) or {}
    url = url or pr.get("url")
    number = pr.get("number", count(tail_number) if tail_number else None)
    checks = checks_summary(pr.get("statusCheckRollup")) if pr else None
    score, sha = greptile(pr.get("comments"))
    old = old_head(pr, score, sha)
    # a block that holds nothing up any more is past, and reads dim
    steps = {
        COLUMN[t["step"]]: "past" if t["state"] == "blocked" and t["id"] not in held_ids and not parking(t) else t["state"] for t in ts if t["step"] in COLUMN
    }
    blocked = next((t for t in ts if t["state"] == "blocked" and t["id"] in held_ids), None)
    failed = next((t for t in sorted(ts, key=created, reverse=True) if t["state"] == "failed" and t["id"] in held_ids), None)
    rest = budget_rest(failed["budget"], now) if failed else None
    active = next((t for t in ts if t["state"] == "claimed"), None)
    built = any(COLUMN.get(t["step"]) == "build" and t["state"] == "completed" for t in ts)
    if all(t["state"] == "canceled" for t in ts):
        stage = "parked" if any(re.match(r"parked\b", t["reason"]) for t in ts) else "canceled"
    elif blocked:
        stage = "blocked"
    elif failed:
        stage = "failed"
    elif any(t["step"] == "fix" and t["state"] not in DONE and (t["state"] != "blocked" or t["id"] in held_ids) for t in ts):
        stage = "fix"
    elif any(t["step"] == "land" and t["state"] == "completed" for t in ts):
        stage = "landed"
    elif built and pr.get("state", "OPEN") == "OPEN":
        clean = pr.get("mergeStateStatus") == "CLEAN" and checks and checks["pass"] == checks["total"]
        stage = "merge" if clean and score == 5 and not old else "review"
    elif active:
        stage = "running"
    else:
        stage = "queued"
    if blocked:
        note = f"{blocked['kind'] or 'blocked'}, try {blocked['runs']} of {blocked['tries']}"
        note += ", pull merged" if blocked["step"] == "fix" and pr.get("state") == "MERGED" else ""
    elif failed:
        note = rest or failed["reason"] or "failed"
    elif active:
        note = f"try {active['runs']} of {active['tries']}"
    else:
        note = ""
    if stage == "blocked":
        brief = f"{COLUMN.get(blocked['step'], blocked['step'] or 'task')} blocked"
    elif stage == "failed":
        brief = "budget rest" if rest else f"{COLUMN.get(failed['step'], failed['step'] or 'task')} failed"
    elif stage == "running":
        brief = COLUMN.get(active["step"], active["step"])
    elif stage in ("review", "fix", "merge") and number is not None:
        brief = f"#{number}" + (f" {score}/5" if score is not None else "") + (" old" if old else "")
    else:
        brief = ""
    cells = {
        "piece": name,
        "stage": stage,
        **{c: steps.get(c) for c in ("plan", "build", "fix", "land", "proof")},
        "fixes": sum(t["step"] == "fix" for t in ts),
        "branch": branch,
        "pr": number,
        "pr_state": pr.get("state"),
        "checks": checks,
        "score": score,
        "score_old": old,
        "note": note,
        "brief": brief,
    }
    return Row(cells=cells, key=("piece", name), flag=worst(task_flag(t, held_ids) for t in ts), flag_key=name, raw=[t["raw"] for t in ts], url=url)


def piece_rows(outputs: list, config, now: float) -> list:
    tasks = load_tasks([o for o in outputs if not o.lstrip().startswith("[")], config)
    held_ids = held(tasks)
    prs = merge_prs([o for o in outputs if o.lstrip().startswith("[")])
    by_number = {str(p.get("number")): p for p in prs}
    by_branch: dict = {}
    for p in prs:
        by_branch.setdefault(p.get("headRefName"), p)
    groups: dict = {}
    branch_piece: dict = {}
    for t in tasks:
        if t["piece"]:
            groups.setdefault(t["piece"], []).append(t)
            if t["branch"]:
                branch_piece.setdefault(t["branch"], t["piece"])
    for t in tasks:
        if not t["piece"] and t["branch"] in branch_piece:
            groups[branch_piece[t["branch"]]].append(t)
    rows = [piece_row(name, ts, by_number, by_branch, held_ids, now) for name, ts in groups.items()]
    return sorted(rows, key=lambda r: PIECE_ORDER.index(r.cells["stage"]))


def parse_pieces(outputs: list, ctx, opts: dict, config) -> list:
    return piece_rows(outputs, config, opts.get("_now") or time.time())


def column_of(stage: str) -> str:
    return COLUMN_OF.get(stage, stage)


def parse_stages(outputs: list, ctx, opts: dict, config) -> list:
    pieces = piece_rows(outputs, config, opts.get("_now") or time.time())
    cols = {s: [r for r in pieces if column_of(r.cells["stage"]) == s] for s in STAGES}
    rows = []
    for i in range(max(map(len, cols.values()))):
        here = [cols[s][i] for s in STAGES if i < len(cols[s])]
        flagged = sorted((r for r in here if r.flag), key=lambda r: r.flag != "bad")
        cells = {column_of(r.cells["stage"]): {"piece": r.cells["piece"], "note": r.cells["brief"], "flag": r.flag} for r in here}
        mark = flagged[0] if flagged else here[0]
        # a row holds one piece a column: Enter takes the flagged one unless the cell cursor moved
        picks = [(column_of(r.cells["stage"]), r.cells["piece"], r.key) for r in here]
        rows.append(Row(cells=cells, key=mark.key, flag=mark.flag, flag_key=mark.flag_key, picks=picks))
    return rows


def render_stages(rows: list, opts: dict, ctx, width: int) -> Text:
    cols = {s: [r.cells[s] for r in rows if s in r.cells] for s in STAGES}
    titles = {s: f"  {'NEEDS YOU' if s == 'blocked' else s.upper()} {len(cols[s])}" for s in STAGES}
    pw = {s: max([0] + [len(c["piece"]) for c in cols[s]]) + 1 for s in STAGES}
    w = {s: max(len(titles[s]) + 2, 2 + pw[s] + max([0] + [len(c["note"]) for c in cols[s]]) + 2) for s in STAGES}
    lines = [line(*[(titles[s], w[s], f"bold {P[STAGE_COLOR[s]]}") for s in STAGES])]
    for r in rows:
        cells, marks, x = [], [], 0
        for s in STAGES:
            c = r.cells.get(s) or {"piece": "", "note": "", "flag": None}
            cells += [
                ("▸ " if c["piece"] and c["piece"] == ctx.piece else "  ", 0, P["mauve"]),
                (c["piece"], pw[s], f"bold {FLAG_COLOR.get(c['flag'], P['text'])}"),
                (c["note"], w[s] - 2 - pw[s], P["dim"]),
            ]
            if c["piece"]:
                marks.append((s, x + 2, x + 2 + len(c["piece"])))
            x += w[s]
        row = line(*cells)
        for s, start, end in marks:
            row.stylize(Style.from_meta({"pick": s}), start, end)
        lines.append(row)
    return Text("\n").join(lines)


def checks_cell(c: dict) -> tuple:
    k = c["checks"]
    if not k:
        return ("-", 9, P["s2"])
    if c["pr_state"] == "MERGED":
        return ("merged", 9, P["dim"])
    ch, color = ("✗", "red") if k["fail"] else ("●", "yellow") if k["pending"] else ("✓", "green")
    return (f"{ch} {k['pass']}/{k['total']}", 9, P[color])


def score_cell(score, old: bool, w: int) -> tuple:
    if score is None:
        return ("-", w, P["s2"])
    if old:
        return (f"{score}/5 old head", w, P["dim"])
    return (f"{score}/5", w, P["green"] if score == 5 else P["yellow"] if score == 4 else P["red"])


def render_pieces(rows: list, opts: dict, ctx, width: int) -> Text:
    pw = max([5] + [len(r.cells["piece"]) for r in rows]) + 2
    sw = 14 if any(r.cells["score_old"] for r in rows) else 6
    lines = [
        head(
            ("", 3),
            ("PIECE", pw),
            ("STAGE", 9),
            ("PLAN", 5),
            ("BUILD", 6),
            ("FIX", 6),
            ("LAND", 5),
            ("PROOF", 6),
            ("PR", 6),
            ("CHECKS", 9),
            ("SCORE", sw),
            ("NOTE", 0),
        )
    ]
    for r in rows:
        c = r.cells
        mark = ("▸ ", 3, P["mauve"]) if c["piece"] == ctx.piece else ("! ", 3, FLAG_COLOR[r.flag]) if r.flag else ("", 3, None)
        lines.append(
            line(
                mark,
                (c["piece"], pw, P["dim"] if c["stage"] == "canceled" else f"bold {P['text']}"),
                (c["stage"], 9, P[STAGE_COLOR[c["stage"]]]),
                glyph(c["plan"], w=5),
                glyph(c["build"], w=6),
                glyph(c["fix"], str(c["fixes"]) if c["fixes"] else "", 6),
                glyph(c["land"], w=5),
                glyph(c["proof"], w=6),
                (f"#{c['pr']}" if c["pr"] is not None else "-", 6, P["blue"]),
                checks_cell(c),
                score_cell(c["score"], c["score_old"], sw),
                (c["note"], 0, FLAG_COLOR.get(r.flag, P["dim"])),
            )
        )
    return Text("\n").join(lines)


def holder(actor) -> str:
    actor = str(actor or "")
    return actor.rpartition("+")[2] if "+" in actor else "factory" if actor else ""


def detail(t: dict, names: dict) -> str:
    if t["state"] == "claimed":
        who, until = holder(t["claim"].get("actor")), stamp(t["claim"].get("until") or "")
        return " ".join(p for p in (f"by {who}" if who else "", f"until {until.astimezone().strftime('%H:%M')}" if until else "") if p)
    if t["state"] == "waiting" and t["needs"]:
        return "needs " + ", ".join(names.get(n) or str(n) for n in t["needs"])
    return short_result(t["result"]) or t["reason"]


def event_since(streams) -> dict:
    since: dict = {}
    for stream in streams or []:
        if list(stream.argv[:3]) != ["vercel", "board", "tail"]:
            continue
        for raw in stream.lines:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            kind = e.get("type") if isinstance(e, dict) else None
            tid = (e.get("payload") or {}).get("id") if kind in ("task.blocked", "task.failed") else None
            at = str(e.get("createdAt") or "") if tid else ""
            if at > since.get((kind, tid), ""):
                since[(kind, tid)] = at
    return since


def parse_tasks(outputs: list, ctx, opts: dict, config) -> list:
    tasks = load_tasks(outputs, config)
    held_ids = held(tasks)
    since = event_since(opts.get("_streams"))
    now = opts.get("_now") or time.time()
    names = {t["id"]: t["name"] for t in tasks}
    branch_piece = {t["branch"]: t["piece"] for t in tasks if t["piece"] and t["branch"]}
    states, view = wanted(opts), held_view(opts)
    why = {tid: text for tid, text in standing(tasks).items() if text and text != PARKS}
    past = view and truthy(opts.get("past"))
    shown = tasks
    if len(states) > 1:
        shown = [t for t in tasks if t["state"] in states and (not view or (t["id"] in why if past else t["id"] in held_ids))]
    if past:
        shown = sorted(shown, key=created, reverse=True)
    elif view:
        shown = sorted(shown, key=lambda t: t["state"] != "blocked")
    if view and not shown:
        more = f"; {len(why)} past issue{'s are' if len(why) != 1 else ' is'} in the history window" if why else ""
        return [Row(cells={"reason": "no past issues" if past else f"nothing waits on you{more}"})]
    rows = []
    for t in shown:
        piece = t["piece"] or branch_piece.get(t["branch"])
        cells = {k: t[k] for k in ("id", "name", "step", "state", "runs", "tries", "reason", "kind", "replies")}
        if t["state"] == "failed":
            cells["kind"] = "budget rest" if budget_rest(t["budget"], now) else "failed"
        cells.update(piece=piece, detail=detail(t, names), since=since.get((f"task.{t['state']}", t["id"])), why=why.get(t["id"], ""))
        row = Row(
            cells=cells,
            key=("task", t["id"]),
            flag="bad" if t["id"] in held_ids else None,
            flag_key=piece or t["name"],
            raw=t["raw"],
            url=pr_url(t["result"]),
        )
        rows.append(row)
        if view and t["reason"]:
            rows.append(Row(cells={"reason": t["reason"]}, key=row.key, flag_key=row.flag_key, raw=t["raw"], url=row.url))
        if view and last_said(t):
            rows.append(Row(cells={"reply": last_said(t)}, key=row.key, flag_key=row.flag_key, raw=t["last"], url=row.url))
    return rows


def name_cells(c: dict, tw: int) -> list:
    return [(c["name"], 0, f"bold {P['text']}"), (f" ↳{c['replies']}" if c["replies"] else "", tw - len(c["name"]), P["sub"])]


def render_tasks(rows: list, opts: dict, ctx, width: int) -> Text:
    tw = max([4] + [len(r.cells["name"]) + (len(str(r.cells["replies"])) + 2 if r.cells["replies"] else 0) for r in rows if "name" in r.cells]) + 2
    if not held_view(opts):
        lines = [head(("", 2), ("TASK", tw), ("STEP", 14), ("STATE", 11), ("RESULT", 0))]
        for r in rows:
            c = r.cells
            lines.append(
                line(
                    glyph(c["state"], " "),
                    *name_cells(c, tw),
                    (c["step"] or "-", 14, P["sub"]),
                    (c["state"], 11, GLYPH.get(c["state"], GLYPH["none"])[1]),
                    (c["detail"], 0, P["dim"]),
                )
            )
        return Text("\n").join(lines)
    past = truthy(opts.get("past"))
    lines = [head(("", 2), ("TASK", tw), ("WAS", 13), ("PAST BECAUSE", 0))] if past else [head(("", 2), ("TASK", tw), ("REASON", 13), ("TRY", 8), ("SINCE", 0))]
    for r in rows:
        c = r.cells
        if "name" not in c:
            lines.append(line(("  " + (c.get("reason") or c.get("reply") or ""), 0, P["dim" if "reason" in c else "sub"])))
            continue
        if past:
            lines.append(line((GLYPH[c["state"]][0] + " ", 2, P["dim"]), *name_cells(c, tw), (c["kind"] or c["state"], 13, P["sub"]), (c["why"], 0, P["sub"])))
            continue
        since = stamp(c["since"]) if c["since"] else None
        lines.append(
            line(
                glyph(c["state"], " "),
                *name_cells(c, tw),
                (c["kind"] or "-", 13, P["red"]),
                (f"{c['runs']} of {c['tries']}", 8, P["red"] if c["runs"] >= c["tries"] else P["sub"]),
                (age(time.time() - since.timestamp()) if since else "-", 0, P["sub"]),
            )
        )
    return Text("\n").join(lines)


def event_message(e: dict) -> dict:
    m = e.get("message")
    if isinstance(m, str):
        try:
            m = json.loads(m)
        except ValueError:
            m = None
    return m if isinstance(m, dict) else e.get("payload") or {}


def actor_name(by: dict, actor: dict) -> str:
    raw = str(by.get("actor") or "")
    if by.get("profile") or "+" in raw:
        return str(by.get("profile") or raw.rpartition("+")[2])
    if raw.startswith("vercel:project:"):
        return "factory"
    return str((actor or {}).get("handle") or raw)


def who(m: dict) -> str:
    return actor_name(m.get("by") or {}, m.get("author") or {})


def plain(text) -> str:
    return MENTION.sub(r"@\1", str(text or ""))


def last_said(t: dict) -> str:
    last = t.get("last") or {}
    text = plain(last.get("text"))
    first = next((s.strip() for s in text.splitlines() if s.strip()), "")
    # the factory's own ping repeats the block reason word for word
    if not first or (t.get("reason") and t["reason"] in one_line(text)):
        return ""
    at = stamp(last.get("createdAt") or "")
    return f"↳ {who(last)}{at.astimezone().strftime(' %H:%M') if at else ''}: {first}"


def event_note(kind: str, p: dict, m: dict, actor: dict | None = None) -> str:
    who = actor_name(p.get("by") or {}, actor or {})
    if kind in ("task.claimed", "task.unblocked"):
        return f"by {who}" if who else ""
    if kind == "task.released":
        return f"try spent by {who}" if who else "try spent"
    if kind == "task.completed":
        return short_result(p.get("result"))
    if kind in ("task.blocked", "task.failed", "task.canceled"):
        return one_line(p.get("reason") or (m.get("task") or {}).get("reason"))
    if kind in ("task.created", "message.posted"):
        return next((s.strip() for s in plain(p.get("text") or m.get("text")).splitlines() if s.strip()), "")
    if kind == "labels.changed":
        return " ".join([*(f"{k}={v}" for k, v in (p.get("set") or {}).items()), *(f"-{k}" for k in p.get("unset") or [])])
    return ""


# the factory closes every notice as it posts it, so what a notice is about decides whether it is still open:
# one about a pull request while that pull request is open, and a plan-is-done notice never
def stuck(labels: dict, open_prs) -> bool:
    return labels.get("notice") == "owner" and bool(labels.get("pr")) and (open_prs is None or str(labels["pr"]) in open_prs)


def parse_feed(outputs: list, ctx, opts: dict, config) -> list:
    events = []
    for text in outputs:
        for raw in text.splitlines():
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if isinstance(e, dict):
                events.append(e)
    if not events and any(text.strip() for text in outputs):
        raise ValueError("no JSON events in the stream")
    paired = {((e.get("payload") or {}).get("thread"), e.get("createdAt")) for e in events if e.get("type") == "task.created"}
    events = [e for e in events if e.get("type") != "message.posted" or ((e.get("payload") or {}).get("thread"), e.get("createdAt")) not in paired]
    events = sorted(events[::-1], key=lambda e: str(e.get("createdAt") or ""), reverse=True)[:FEED_KEEP]
    newest: dict = {}
    for e in events:
        if str(e.get("type") or "").startswith("task.") and (e.get("payload") or {}).get("id"):
            newest.setdefault(e["payload"]["id"], e)
    msgs = [event_message(e) for e in events]
    info = {m.get("id"): m for m in msgs if m.get("id")}
    branch_piece = {
        m["labels"]["branch"]: m["labels"]["piece"]
        for m in msgs
        if isinstance(m.get("labels"), dict) and m["labels"].get("piece") and m["labels"].get("branch")
    }
    rows = []
    for e, m in zip(events, msgs):
        p = e.get("payload") or {}
        kind = str(e.get("type") or "")
        re_id = m.get("re") or p.get("re")
        tid = re_id or p.get("id") or m.get("id") or ""
        root = info.get(tid) or ({} if re_id else m)
        labels = root.get("labels") or {}
        name = short_name(root.get("text")) or tid
        piece = labels.get("piece") or branch_piece.get(labels.get("branch") or "")
        current = newest.get(p.get("id")) is e
        waits = opts.get("_held") is None or p.get("id") in opts["_held"]
        if kind in ("task.blocked", "task.failed") and current and waits and not str(p.get("reason") or "").startswith("park:"):
            flag = "bad"
        elif (kind == "task.released" and current) or (kind == "task.created" and stuck(labels, opts.get("_open"))):
            flag = "warn"
        else:
            flag = None
        note = one_line(event_note(kind, p, m, e.get("actor") if isinstance(e.get("actor"), dict) else None))
        cells = {"time": e.get("createdAt"), "event": kind, "task": name, "note": note, "piece": piece, "id": tid}
        rows.append(
            Row(cells=cells, key=("task", tid) if tid else None, flag=flag, flag_key=piece or name, raw={**e, "message": m}, url=pr_url(p.get("result")))
        )
    return rows


def render_feed(rows: list, opts: dict, ctx, width: int) -> Text:
    tw = max([4] + [len(r.cells["task"]) for r in rows]) + 2
    lines = [head(("TIME", 10), ("EVENT", 11), ("TASK", tw), ("NOTE", 0))]
    for r in rows:
        c = r.cells
        at = stamp(c["time"])
        kind = c["event"].removeprefix("task.").split(".")[0]
        lines.append(
            line(
                (at.astimezone().strftime("%H:%M:%S") if at else "-", 10, P["dim"]),
                (kind, 11, FLAG_COLOR.get(r.flag) or P[EVENT_COLOR.get(kind, "sub")]),
                (c["task"], tw, f"bold {P['text']}"),
                (c["note"], 0, P["sub"]),
            )
        )
    return Text("\n").join(lines)


def said(m: dict, key: tuple, known: str = "") -> list:
    text = plain(m.get("text"))
    rows = [Row(cells={"kind": "by", "line": who(m), "time": m.get("createdAt")}, key=key, raw=m)]
    if known and known in one_line(text):
        return rows + [Row(cells={"kind": "same", "line": "repeats the block reason above"}, key=key, raw=m)]
    return rows + [Row(cells={"kind": "text", "line": part.expandtabs(2)}, key=key, raw=m) for part in text.splitlines()]


def parse_replies(outputs: list, ctx, opts: dict, config) -> list:
    data = json.loads(outputs[0]) if outputs and outputs[0].strip() else {}
    m = data.get("message") or {}
    if not m:
        return []
    t, key = m.get("task") or {}, ("task", m.get("id"))
    replies = data.get("replies") or []
    held = t.get("blocked") or {}
    notes = [
        ("blocked", f"blocked ({held.get('kind') or 'held'}): {one_line(held.get('reason'))}" if held.get("reason") else ""),
        ("result", f"result: {one_line(t.get('result'))}" if t.get("result") else ""),
        ("reason", f"reason: {one_line(t.get('reason'))}" if t.get("reason") else ""),
    ]
    # newest first, as feed reads: what holds the task, the latest reply, and the brief last
    blocks = [[Row(cells={"kind": kind, "line": text}, key=key, raw=m) for kind, text in notes if text]]
    blocks += [said(x, key, one_line(held.get("reason"))) for x in [*reversed(replies), m]]
    rows: list = []
    for block in filter(None, blocks):
        rows += ([Row(cells={"kind": "gap", "line": ""}, key=key, raw=block[0].raw)] if rows else []) + block
    state = t.get("state") or (m.get("labels") or {}).get("board.task") or "thread"
    rows[0].cells.update(name=short_name(m.get("text")), state=state, replies=len(replies))
    return rows


def marked(text: str) -> Text:
    if text.startswith(("- ", "* ")):
        text = "• " + text[2:]
    out, at = Text(style=P["text"]), 0
    for m in INLINE.finditer(text):
        out.append(text[at : m.start()])
        out.append((m[1] or m[2]).replace("`", ""), style=f"bold {P['text']}" if m[1] else P["peach"])
        at = m.end()
    out.append(text[at:])
    return out


NOTE_COLOR = {"blocked": "red", "result": "green", "reason": "red"}


def render_replies(rows: list, opts: dict, ctx, width: int) -> Text:
    if not rows:
        return line(("no thread read for this task", 0, P["dim"]))
    c = rows[0].cells
    n = c["replies"]
    lines = [
        line(
            (c["name"], len(c["name"]) + 3, f"bold {P['sub']}"),
            (c["state"], len(c["state"]) + 3, GLYPH.get(c["state"], GLYPH["none"])[1]),
            (f"{n} {'reply' if n == 1 else 'replies'}", 0, P["dim"]),
        )
    ]
    for r in rows:
        c = r.cells
        if c["kind"] == "by":
            at = stamp(c["time"] or "")
            lines.append(line((c["line"], len(c["line"]) + 2, f"bold {P['blue']}"), (at.astimezone().strftime("%b %d %H:%M") if at else "", 0, P["dim"])))
        elif c["kind"] == "text":
            lines.append(marked(c["line"]))
        else:
            lines.append(line((c["line"], 0, P[NOTE_COLOR.get(c["kind"], "dim")])))
    return Text("\n").join(lines)


TASKS_ALL = task_list()
CAP_NOTE = f"first {PAGE * 10} tasks"

SOURCES = {
    "stages": Source("stages", "pieces in columns by stage", [TASKS_ALL, *PR_LISTS], 15.0, parse_stages, render_stages, pages=next_page, cap_note=CAP_NOTE),
    "pieces": Source(
        "pieces",
        "one row a piece: its tasks and pull request",
        [TASKS_ALL, *PR_LISTS],
        15.0,
        parse_pieces,
        render_pieces,
        pages=next_page,
        cap_note=CAP_NOTE,
    ),
    "tasks": Source(
        "tasks",
        "tasks, narrowed by state and label",
        lambda opts: [task_list("{state}" if len(wanted(opts)) == 1 else "all", bool(opts.get("label")))],
        15.0,
        parse_tasks,
        render_tasks,
        pages=next_page,
        cap_note=CAP_NOTE,
    ),
    "feed": Source("feed", "every board event as it happens", tail, None, parse_feed, render_feed, stream=True),
    "replies": Source(
        "replies",
        "the selected task's thread, newest first: what holds it, every reply, its brief",
        [["vercel", "board", "read", "{task}", "--json", *BOARD]],
        30.0,
        parse_replies,
        render_replies,
        follows=("task",),
    ),
}
