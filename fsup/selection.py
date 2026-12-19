import json

from fsup.model import Context
from fsup.sources.board import held, load_tasks
from fsup.sources.sandboxes import parse_tags, table

LIVE = ("running", "pending")


def gather(cache: dict, config) -> tuple:
    tasks, boxes, prs = {}, {}, {}
    for argv, result in cache.items():
        if result.code:
            continue
        try:
            if argv[:3] == ("vercel", "board", "tasks"):
                tasks.update({t["id"]: t for t in load_tasks([result.stdout], config) if t["id"]})
            elif argv[:3] == ("vercel", "sandbox", "list"):
                boxes.update({r["name"]: {**r, "tags": parse_tags(r.get("tags", ""))} for r in table(result.stdout)[0]})
            elif argv[:3] == ("gh", "pr", "list"):
                prs.update({str(p["number"]): p for p in json.loads(result.stdout)})
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return list(tasks.values()), list(boxes.values()), list(prs.values())


def created(t: dict) -> str:
    return str((t.get("raw") or {}).get("createdAt") or "")


def piece_of(t: dict | None, tasks: list) -> str | None:
    if not t:
        return None
    if t.get("piece"):
        return t["piece"]
    return next((o["piece"] for o in tasks if o.get("piece") and o.get("branch") and o["branch"] == t.get("branch")), None)


def waiting(piece: str, tasks: list) -> dict | None:
    ids = held(tasks)
    mine = sorted((t for t in tasks if t["id"] in ids and piece_of(t, tasks) == piece), key=created, reverse=True)
    return next((t for t in mine if t["state"] == "blocked"), mine[0] if mine else None)


def resolve(kind: str, value: str, tasks: list, boxes: list, prs: list) -> Context:
    by_id = {t["id"]: t for t in tasks}
    ctx = Context()
    setattr(ctx, kind, value)
    if kind == "sandbox":
        box = next((b for b in boxes if b["name"] == value), None)
        ctx.task = (box or {}).get("tags", {}).get("task")
    if kind == "pr":
        pr = next((p for p in prs if str(p.get("number")) == str(value)), None)
        ctx.branch = (pr or {}).get("headRefName")
        ctx.piece = piece_of({"branch": ctx.branch}, tasks) if ctx.branch else None
    if ctx.task and not ctx.piece:
        ctx.piece = piece_of(by_id.get(ctx.task), tasks)
    if ctx.piece and not ctx.task and kind == "piece":
        mine = sorted((t for t in tasks if piece_of(t, tasks) == ctx.piece), key=created)
        pick = waiting(ctx.piece, tasks) or next((t for t in mine if t.get("state") == "claimed"), mine[-1] if mine else None)
        ctx.task = pick["id"] if pick else None
    if not ctx.branch:
        mine = by_id.get(ctx.task) or {}
        ctx.branch = mine.get("branch") or next((t["branch"] for t in tasks if ctx.piece and t.get("branch") and piece_of(t, tasks) == ctx.piece), None)
    if ctx.task and not ctx.sandbox:
        tagged = [b for b in boxes if b.get("tags", {}).get("task") == ctx.task]
        live = [b for b in tagged if b.get("status") in LIVE]
        ctx.sandbox = (live or tagged or [{}])[0].get("name")
    if ctx.branch and not ctx.pr:
        heads = [p for p in prs if p.get("headRefName") == ctx.branch]
        open_ = [p for p in heads if p.get("state") == "OPEN"]
        ctx.pr = str((open_ or heads)[0]["number"]) if heads else None
    return ctx
