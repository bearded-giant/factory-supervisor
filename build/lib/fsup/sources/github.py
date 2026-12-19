import json
import re
import time
from datetime import datetime

from rich.text import Text

from fsup.model import Context, Row
from fsup.runner import age
from fsup.sources.base import PR_LISTS, Source, checks_summary, greptile, merge_prs, old_head
from fsup.theme import FLAG_COLOR, P, glyph, head, line

PR_VIEW = [
    "gh",
    "pr",
    "view",
    "{pr}",
    "-R",
    "{repo}",
    "--json",
    "number,title,state,isDraft,mergeStateStatus,statusCheckRollup,comments,reviews,headRefOid,headRefName,url,createdAt",
]
PR_CHECKS = ["gh", "pr", "checks", "{pr}", "-R", "{repo}", "--json", "name,state,bucket,description,link,workflow"]
QUERY = (
    "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){number headRefOid "
    "reviewThreads(first:100){nodes{isResolved isOutdated comments(first:1){nodes{path line body author{login} url}}}} "
    "comments(last:50){nodes{author{login} body}}}}}"
)
PR_THREADS = [
    "gh",
    "api",
    "graphql",
    "-F",
    "owner={repo_owner}",
    "-F",
    "name={repo_name}",
    "-F",
    "number={pr}",
    "-f",
    "query=" + QUERY.replace("{", "{{").replace("}", "}}"),
]
BAD_AUTOMERGE = {"FAILURE", "ERROR"}
BUCKETS = {
    "fail": ("failed", "failed"),
    "cancel": ("canceled", "canceled"),
    "pending": ("claimed", "pending"),
    "pass": ("completed", "passed"),
    "skipping": ("none", "skipped"),
}
MERGE_COLOR = {"CLEAN": "green", "HAS_HOOKS": "green", "BLOCKED": "red", "DIRTY": "red", "BEHIND": "yellow", "UNSTABLE": "yellow"}
THREAD_GLYPH = {"open": "claimed", "outdated": "waiting", "resolved": "completed"}
SEV = re.compile(r'alt="(P\d)"')
TAG = re.compile(r"<[^>]+>")


def load(text: str):
    return json.loads(text) if text.strip() else []


def one(text: str | None) -> str:
    return next(iter((text or "").splitlines()), "")


def cut(text: str, w: int) -> str:
    return text if len(text) < w else text[: w - 2] + "…"


def ago(iso: str | None) -> str:
    try:
        return age(time.time() - datetime.fromisoformat(iso).timestamp())
    except (TypeError, ValueError):
        return ""


def note(body: str | None) -> str:
    return next((s.strip() for s in TAG.sub("", body or "").replace("**", "").splitlines() if s.strip()), "")


def is_open(pr: dict) -> bool:
    return pr.get("state", "OPEN") == "OPEN"


def facts(pr: dict) -> dict:
    rollup = pr.get("statusCheckRollup") or []
    auto = next((c for c in rollup if c.get("__typename") == "StatusContext" and c.get("context") == "automerge"), None)
    score, sha = greptile(pr.get("comments"))
    return {
        "checks": checks_summary([c for c in rollup if c is not auto]),
        "score": score,
        "sha": sha,
        "old": old_head(pr, score, sha),
        "automerge": auto or {},
    }


def flags(pr: dict, f: dict) -> dict:
    if not is_open(pr):
        return {}
    return {
        "checks": "bad" if f["checks"]["fail"] else None,
        "automerge": "bad" if f["automerge"].get("state") in BAD_AUTOMERGE else None,
        "score": "warn" if f["score"] is not None and f["score"] < 5 and not f["old"] else None,
    }


def worst(values) -> str | None:
    values = set(values)
    return "bad" if "bad" in values else "warn" if "warn" in values else None


def automerge_text(state: str | None, says: str | None) -> str:
    if not state:
        return ""
    return f"{state.lower()}: {one(says)}" if says else state.lower()


def checks_text(c: dict) -> str:
    text = f"{c['pass']} of {c['total']} passed"
    return text + (f", {c['fail']} failed" if c["fail"] else "") + (f", {c['pending']} pending" if c["pending"] else "")


def score_color(score: int | None, old: bool = False) -> str:
    return P["dim"] if score is None or old else P["green"] if score >= 5 else P["yellow"] if score == 4 else P["red"]


def score_text(score: int | None, old: bool) -> str:
    return "-" if score is None else f"{score}/5 old head" if old else f"{score}/5"


def parse_prs(outputs: list, ctx: Context, opts: dict, config) -> list:
    prefix = config.factory.get("branch_prefix", "")
    prs = sorted(merge_prs(outputs), key=lambda p: p.get("createdAt") or "", reverse=True)
    prs.sort(key=lambda p: not is_open(p))
    rows = []
    for pr in prs:
        f = facts(pr)
        c, auto, n = f["checks"], f["automerge"], str(pr["number"])
        cells = {
            "pr": pr["number"],
            "title": one(pr.get("title")),
            "branch": (pr.get("headRefName") or "").removeprefix(prefix),
            "state": pr.get("state"),
            "merge": pr.get("mergeStateStatus") if is_open(pr) else pr.get("state"),
            "checks": f"{c['pass']}/{c['total']}",
            "failed": c["fail"],
            "pending": c["pending"],
            "score": f["score"],
            "score_old": f["old"],
            "automerge": auto.get("state"),
            "automerge_says": auto.get("description"),
            "opened": pr.get("createdAt"),
            "head": (pr.get("headRefOid") or "")[:7],
        }
        rows.append(Row(cells=cells, key=("pr", n), flag=worst(flags(pr, f).values()), flag_key=f"#{n}", raw=pr, url=pr.get("url")))
    return rows


def render_prs(rows: list, opts: dict, ctx: Context, width: int) -> Text:
    states = [r.cells["state"] for r in rows]
    sw = 14 if any(r.cells["score_old"] for r in rows) else 7
    summary = "  ".join(f"{s.lower()} {states.count(s)}" for s in ("OPEN", "MERGED", "CLOSED") if s in states) or "no pull requests"
    lines = [
        line((summary, 0, P["dim"])),
        head(("", 2), ("PR", 6), ("TITLE", 34), ("BRANCH", 42), ("MERGE", 10), ("CHECKS", 10), ("SCORE", sw), ("AGE", 8), ("AUTOMERGE", 0)),
    ]
    for r in rows:
        c = r.cells
        live = c["state"] == "OPEN"
        chk = glyph("failed" if c["failed"] else "claimed" if c["pending"] else "completed", " " + c["checks"], 10)
        lines.append(
            line(
                ("!" if r.flag else "", 2, FLAG_COLOR.get(r.flag, P["dim"])),
                (f"#{c['pr']}", 6, P["blue"]),
                (cut(c["title"], 34), 34, f"bold {P['text']}" if live else P["dim"]),
                (cut(c["branch"], 42), 42, P["sub"] if live else P["dim"]),
                (c["merge"] or "-", 10, P[MERGE_COLOR.get(c["merge"], "sub")] if live else P["dim"]),
                chk if live else (chk[0], 10, P["dim"]),
                (score_text(c["score"], c["score_old"]), sw, score_color(c["score"], c["score_old"]) if live else P["dim"]),
                (ago(c["opened"]), 8, P["sub"]),
                (automerge_text(c["automerge"], c["automerge_says"]), 0, P["red"] if live and c["automerge"] in BAD_AUTOMERGE else P["dim"]),
            )
        )
    return Text("\n").join(lines)


def parse_pr(outputs: list, ctx: Context, opts: dict, config) -> list:
    pr = json.loads(outputs[0])
    f = facts(pr)
    fl = flags(pr, f)
    n = str(pr.get("number", ctx.pr))
    state = pr.get("state", "OPEN").lower()
    if state == "open":
        state += ", draft" if pr.get("isDraft") else ", not a draft"
    branch = (pr.get("headRefName") or "").removeprefix(config.factory.get("branch_prefix", ""))
    pairs = [
        ("pull", f"#{n}  {one(pr.get('title'))}".rstrip(), None),
        ("state", state, None),
        ("head", f"{(pr.get('headRefOid') or '')[:7]}  {branch}".strip(), None),
        ("merge", pr.get("mergeStateStatus") or "-", None),
        ("automerge", automerge_text(f["automerge"].get("state"), f["automerge"].get("description")) or "no status on head", fl.get("automerge")),
        (
            "score",
            "not reviewed" if f["score"] is None else score_text(f["score"], f["old"]) + (f" ({(f['sha'] or 'no commit')[:7]})" if f["old"] else ""),
            fl.get("score"),
        ),
        ("checks", checks_text(f["checks"]), fl.get("checks")),
        ("opened", pr.get("createdAt") or "", None),
    ]
    return [Row(cells={"field": k, "value": v}, key=("pr", n), flag=flag, flag_key=f"#{n}", raw=pr, url=pr.get("url")) for k, v, flag in pairs]


def render_pr(rows: list, opts: dict, ctx: Context, width: int) -> Text:
    lines = [head(("FIELD", 11), ("VALUE", 0))]
    for r in rows:
        k, v = r.cells["field"], r.cells["value"]
        style = FLAG_COLOR[r.flag] if r.flag else f"bold {P['text']}" if k == "pull" else P[MERGE_COLOR.get(v, "sub")] if k == "merge" else P["sub"]
        lines.append(line((k, 11, P["dim"]), (f"{ago(v)} ago" if k == "opened" and ago(v) else v, 0, style)))
    return Text("\n").join(lines)


def parse_checks(outputs: list, ctx: Context, opts: dict, config) -> list:
    order = list(BUCKETS)
    checks = sorted(load(outputs[0]), key=lambda c: order.index(c.get("bucket")) if c.get("bucket") in order else 2)
    return [
        Row(
            cells={k: one(c.get(k)) for k in ("name", "bucket", "state", "workflow", "description")},
            flag="bad" if c.get("bucket") == "fail" else None,
            flag_key=f"#{ctx.pr}",
            raw=c,
            url=c.get("link") or None,
        )
        for c in checks
    ]


def render_checks(rows: list, opts: dict, ctx: Context, width: int) -> Text:
    buckets = [r.cells["bucket"] for r in rows]
    summary = "  ".join(f"{buckets.count(b)} {word}" for b, (_, word) in BUCKETS.items() if b in buckets) or "no checks"
    lines = [line((f"#{ctx.pr}  " if ctx.pr else "", 0, P["blue"]), (summary, 0, P["dim"]))]
    for r in rows:
        c = r.cells
        lines.append(
            line(
                glyph(BUCKETS.get(c["bucket"], ("none",))[0], " ", 2),
                (cut(c["name"], 34), 34, P["dim"] if c["bucket"] == "skipping" else f"bold {P['text']}"),
                (c["workflow"], 12, P["sub"]),
                (c["description"], 0, P["red"] if r.flag else P["dim"]),
            )
        )
    return Text("\n").join(lines)


def parse_threads(outputs: list, ctx: Context, opts: dict, config) -> list:
    pr = ((json.loads(outputs[0]).get("data") or {}).get("repository") or {}).get("pullRequest")
    if not pr:
        return []
    n = str(pr.get("number", ctx.pr))
    score, sha = greptile((pr.get("comments") or {}).get("nodes"))
    old = old_head(pr, score, sha)
    nodes = sorted((pr.get("reviewThreads") or {}).get("nodes") or [], key=lambda t: (bool(t.get("isResolved")), bool(t.get("isOutdated"))))
    threads = []
    for t in nodes:
        first = next(iter((t.get("comments") or {}).get("nodes") or []), {})
        state = "resolved" if t.get("isResolved") else "outdated" if t.get("isOutdated") else "open"
        sev = SEV.search(first.get("body") or "")
        cells = {
            "state": state,
            "sev": sev.group(1) if sev else "",
            "path": first.get("path") or "",
            "line": first.get("line"),
            "note": note(first.get("body")),
            "by": (first.get("author") or {}).get("login"),
        }
        threads.append(Row(cells=cells, flag="warn" if state == "open" else None, flag_key=f"#{n}", raw=t, url=first.get("url")))
    summary = Row(
        cells={
            "greptile": score,
            "old": old,
            "head": (pr.get("headRefOid") or "")[:7],
            "open": sum(r.flag == "warn" for r in threads),
            "threads": len(threads),
        },
        key=("pr", n),
        flag="warn" if score is not None and score < 5 and not old else None,
        flag_key=f"#{n}",
        raw={k: v for k, v in pr.items() if k != "reviewThreads"},
        url=f"https://github.com/{config.factory.get('repo')}/pull/{n}",
    )
    return [summary] + threads


def render_threads(rows: list, opts: dict, ctx: Context, width: int) -> Text:
    lines = [head(("", 2), ("SEV", 4), ("WHERE", 46), ("NOTE", 0))]
    for r in rows:
        c = r.cells
        if "greptile" in c:
            s = c["greptile"]
            score = ("not reviewed" if s is None else score_text(s, c["old"]), 0, f"bold {score_color(s, c['old'])}")
            lines.append(line(("greptile ", 0, P["dim"]), score, (f"  on head {c['head']}  {c['open']} open of {c['threads']}", 0, P["sub"])))
            continue
        live = c["state"] == "open"
        where = f"{c['path']}:{c['line']}" if c["line"] else c["path"]
        lines.append(
            line(
                glyph(THREAD_GLYPH[c["state"]], " ", 2),
                (c["sev"], 4, P["peach"] if live else P["dim"]),
                (cut(where, 46), 46, f"bold {P['text']}" if live else P["dim"]),
                (c["note"], 0, P["sub"] if live else P["dim"]),
            )
        )
    return Text("\n").join(lines)


SOURCES = {
    "prs": Source(
        name="prs",
        what="factory pull requests: merge state, checks, Greptile score, automerge",
        commands=PR_LISTS,
        every=60,
        parse=parse_prs,
        render=render_prs,
    ),
    "pr": Source(name="pr", what="the selected pull request, field by field", commands=[PR_VIEW], every=60, parse=parse_pr, render=render_pr, follows=("pr",)),
    "checks": Source(
        name="checks",
        what="checks on the selected pull request, failed first",
        commands=[PR_CHECKS],
        every=60,
        parse=parse_checks,
        render=render_checks,
        follows=("pr",),
        ok_codes=(0, 1, 8),
    ),
    "threads": Source(
        name="threads",
        what="Greptile score and review threads on the selected pull request, open first",
        commands=[PR_THREADS],
        every=60,
        parse=parse_threads,
        render=render_threads,
        follows=("pr",),
    ),
}
