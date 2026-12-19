#!/usr/bin/env python3
import argparse
import copy
import json
import re
import sys
from pathlib import Path

SKIP = re.compile(r"^(factory_.*\.(md|ts|sh)$|.*_help\.txt$)")
SUBS = [
    (re.compile(r"vercel:user:[A-Za-z0-9]+"), "vercel:user:USER"),
    (re.compile(r"vercel:project:prj_[A-Za-z0-9]+"), "vercel:project:prj_X"),
    (re.compile(r"\bprj_[A-Za-z0-9]+"), "prj_X"),
    (re.compile(r"\bteam_[A-Za-z0-9]+"), "team_X"),
    (re.compile(r"\bdpl_[A-Za-z0-9]+"), "dpl_X"),
    (re.compile(r"\bapi_key_id_[A-Za-z0-9]+"), "api_key_id_X"),
    (re.compile(r"\becfg_[a-z0-9]+"), "ecfg_X"),
    (re.compile(r'("avatar(?:_url)?"\s*:\s*)"[^"]*"'), r"\1null"),
    (re.compile(r'("credentialOwnerId"\s*:\s*)"[^"]*"'), r'\1"OWNER"'),
    (re.compile(r"\bBryan(?: Grimes)?\b"), "Owner"),
    (re.compile(r"\bbearded-giant\b"), "owner"),
    (re.compile(r"\bMDQ6VXNlcj[A-Za-z0-9=]+"), "USER_NODE"),
    (re.compile(r"\b[A-Z]{1,6}_k[wg]DO[A-Za-z0-9_-]+"), "NODE_X"),
    (re.compile(r"\bMDEy[A-Za-z0-9=]+"), "NODE_X"),
    (re.compile(r"\beyJ[A-Za-z0-9+/_=-]{20,}"), "CURSOR_X"),
]
KEY_FIELD = re.compile(r'"(?:keyId|scopeId)"\s*:\s*"([A-Za-z0-9]{24,})"')


def cut_brief(text: str) -> str:
    return re.match(r"\s*.*?(?=\n\n|\Z)", text, re.S).group(0) if isinstance(text, str) else text


def scrub_message(msg: dict) -> dict:
    if isinstance(msg, dict) and "text" in msg:
        msg["text"] = cut_brief(msg["text"])
    return msg


def padded_sub(pat: str, rep: str, line: str) -> str:
    for m in reversed(list(re.finditer(pat, line))):
        new = m.expand(rep)
        short = len(m.group(0)) - len(new)
        gap = line.find("  ", m.end())
        line = line[: m.start()] + new + line[m.end() :]
        if short > 0 and gap != -1:
            gap -= short
            line = line[:gap] + " " * short + line[gap:]
    return line


def scrub_text(text: str, keys: dict, renames: list, table: bool = False) -> str:
    for pat, rep in SUBS:
        text = pat.sub(rep, text)
    for real, fake in keys.items():
        text = text.replace(real, fake)
    for pat, rep in renames:
        text = "\n".join(padded_sub(pat, rep, line) for line in text.split("\n")) if table else re.sub(pat, rep, text)
    return text


GREPTILE_SCORE = re.compile(r"greptile_confidence_score:(\d)")
GREPTILE_HEAD = re.compile(r"/commit/([0-9a-f]{40})")
BADGE = re.compile(r'^<a href="[^"]*"><img alt="P\d"[^>]*></a>')
INLINE_TITLES = ["Empty page ends the sync early", "Rate limit reply is not retried", "Date filter drops the last day"]
HUNK = "@@ -0,0 +1,4 @@\n+export async function* pages(read) {\n+  let cursor = null;\n+  do {\n+    const page = await read(cursor);"


def summary_body(body: str) -> str:
    score, head = GREPTILE_SCORE.search(body), GREPTILE_HEAD.search(body)
    out = ["<!-- greptile_summary -->", ""]
    if score:
        out += [f"<h2>Confidence Score: {score.group(1)}/5</h2>", ""]
    out += ["Adds the source adapter, its pack and its tests. The sync pages through every list and keeps the cursor.", ""]
    if head:
        sha = head.group(1)
        out += [f"<sub>Last reviewed commit: [{sha[:7]}](https://github.com/acme/storefront/commit/{sha})</sub>", ""]
    if score:
        out.append(f"<!-- greptile_confidence_score:{score.group(1)} -->")
    return "\n".join(out)


def synthetic_review_text(obj, n: list | None = None):
    n = [0] if n is None else n
    if isinstance(obj, list):
        for v in obj:
            synthetic_review_text(v, n)
    elif isinstance(obj, dict):
        body = obj.get("body")
        if isinstance(body, str) and "<!-- greptile_summary -->" in body:
            obj["body"] = summary_body(body)
        elif isinstance(body, str) and BADGE.match(body):
            title = INLINE_TITLES[n[0] % len(INLINE_TITLES)]
            n[0] += 1
            obj["body"] = f"{BADGE.match(body).group(0)} **{title}**\n\n{title}, so the sync reads less than the source holds."
        if isinstance(obj.get("diff_hunk"), str):
            obj["diff_hunk"] = HUNK
        for v in obj.values():
            synthetic_review_text(v, n)
    return obj


def board_tasks(data: dict) -> dict:
    for t in data.get("tasks", []):
        scrub_message(t.get("message"))
        scrub_message(t.get("last"))
    return data


READ_REASON = (
    "PR #375: the red check is fixed (e5cb6a4); a new review thread is unanswered because the branch moved on GitHub "
    "and this sandbox could not catch up, so the next fix run should start from the new head - OK to queue it?"
)
READ_REPLIES = [
    """\
I fixed the red check from the task, but I had to settle this run as blocked: a second review thread opened that I couldn't push a fix for.

**Pushed in e5cb6a4 (quick and full checks passed in the sandbox first):**
- **factory-pr:** the pull request changed more lines than the lane allows. I rewrote the two recordings with one record per line, and the diff fits now.
- **Review thread on `page_size`:** both streams now read one day per slice. I replied to the thread and resolved it.

**Still open:**
- Someone else pushed to the branch, and the new head holds my fix.
- The review of that head opened a new thread: `next_page()` skips the shared wait between calls.
- The fix is one line. I couldn't push it: every way to catch up locally was refused here.

(success, 21 turns, cost $3.79)""",
    f"@[vercel:user:USER] this run is blocked and needs you: {READ_REASON}",
]


def board_read(data: dict) -> dict:
    msg = scrub_message(data.get("message") or {})
    if (msg.get("task") or {}).get("blocked"):
        msg["task"]["blocked"]["reason"] = READ_REASON
    for i, reply in enumerate(data.get("replies") or []):
        reply["text"] = READ_REPLIES[i] if i < len(READ_REPLIES) else cut_brief(reply.get("text"))
    return data


def tail_line(obj: dict) -> dict:
    if isinstance(obj.get("message"), str):
        try:
            obj["message"] = json.dumps(scrub_message(json.loads(obj["message"])), separators=(",", ":"))
        except ValueError:
            pass
    for part in ("message", "payload"):
        if isinstance(obj.get(part), dict):
            scrub_message(obj[part])
    return obj


def task(base: dict, msg_id: str, piece: str, step: str, state: str, title: str, key: str, labels: dict, **task_fields) -> dict:
    t = copy.deepcopy(base)
    m = t["message"]
    branch = labels.get("branch", f"factory/build/adapters-v1/{piece}-{piece}-source")
    m["id"] = msg_id
    m["thread"] = msg_id.replace("msg_", "thr_").rsplit("_", 1)[0]
    m["text"] = f"{title}\nrepo: acme/storefront\nlane: adapter\nkey: {key}\nbranch: {branch}\nmodel: fable"
    m["labels"] = {
        "branch": branch,
        "lane": "adapter",
        "model": "fable",
        "piece": piece,
        "plan": "adapters-v1",
        "repo": "storefront",
        "step": step,
        **labels,
        "board.task": state,
    }
    m["task"].update({"state": state, "needs": [], "claim": None, "blocked": None, "result": None, "reason": None, **task_fields})
    return t


def synthetic_tasks(base: dict) -> list:
    return [
        task(
            base,
            "msg_syn-gorgias-plan_1",
            "gorgias",
            "adapter-plan",
            "blocked",
            "Gorgias source: plan",
            "adapters-v1/gorgias-plan",
            {"runs": "2"},
            blocked={"kind": "needs_input", "reason": "the reference sits behind a partner login, so the plan found no API to read"},
        ),
        task(
            base,
            "msg_syn-klaviyo-plan_1",
            "klaviyo",
            "adapter-plan",
            "completed",
            "Klaviyo source: plan",
            "adapters-v1/klaviyo-plan",
            {"runs": "1"},
            result="7c1e0aa3f9d24c55e4b1e0f0a4c1d2e3f4a5b6c7",
        ),
        task(
            base,
            "msg_syn-klaviyo-build_1",
            "klaviyo",
            "adapter-build",
            "claimed",
            "Klaviyo source: build",
            "adapters-v1/klaviyo",
            {"runs": "1"},
            needs=["msg_syn-klaviyo-plan_1"],
            claim={"actor": "vercel:user:USER+adapter-1", "until": "2026-12-18T20:40:00.000Z"},
        ),
        task(
            base,
            "msg_syn-okendo-plan_1",
            "okendo",
            "adapter-plan",
            "failed",
            "Okendo source: plan",
            "adapters-v1/okendo-plan",
            {"runs": "1", "budget": "d-2026-12-17"},
            reason="budget: project factory is over its daily limit",
        ),
        task(
            base,
            "msg_syn-attentive-plan_1",
            "attentive",
            "adapter-plan",
            "completed",
            "Attentive source: plan",
            "adapters-v1/attentive-plan",
            {},
            result="b93d2f1aa1c4d5e6f708192a3b4c5d6e7f809a1b",
        ),
        task(
            base,
            "msg_syn-attentive-build_1",
            "attentive",
            "adapter-build",
            "completed",
            "Attentive source: build",
            "adapters-v1/attentive",
            {"runs": "1"},
            needs=["msg_syn-attentive-plan_1"],
            result="https://github.com/acme/storefront/pull/346 a41c9e7d3b2a19f8e7d6c5b4a3928170f6e5d4c3",
        ),
        task(
            base,
            "msg_syn-attentive-land_1",
            "attentive",
            "land",
            "waiting",
            "Attentive source: land",
            "adapters-v1/attentive-land",
            {},
            needs=["msg_syn-attentive-build_1"],
        ),
        task(
            base,
            "msg_syn-storefront-pr-346-fix-1_1",
            "attentive",
            "fix",
            "ready",
            "Fix pull request #346",
            "storefront-pr-346-fix-1",
            {"pr": "346", "model": "opus"},
        ),
        task(
            base,
            "msg_syn-storefront-pr-346-stuck_1",
            "attentive",
            "fix",
            "ready",
            "Pull request #346 is stuck",
            "storefront-pr-346-stuck",
            {"pr": "346", "notice": "owner"},
        ),
    ]


JOIN_BY_BRANCH = {"msg_syn-storefront-pr-346-fix-1_1": ("piece", "plan"), "msg_syn-storefront-pr-346-stuck_1": ("piece", "plan", "step")}


def add_synthetic_tasks(data: dict) -> dict:
    syn = synthetic_tasks(data["tasks"][0])
    for t in syn:
        for label in JOIN_BY_BRANCH.get(t["message"]["id"], ()):
            t["message"]["labels"].pop(label)
    data["tasks"].extend(syn)
    return data


def add_synthetic_tail(lines: list, tasks_data: dict) -> list:
    ready = next((o for o in lines if o.get("type") == "task.ready"), None)
    blocked = next(t for t in tasks_data["tasks"] if t["message"]["id"] == "msg_syn-gorgias-plan_1")
    if ready:
        ev = copy.deepcopy(ready)
        ev["cursor"] = "c1.syn-blocked"
        ev["type"] = "task.blocked"
        ev["createdAt"] = "2026-12-18T19:10:00.000Z"
        by = {"actor": "vercel:user:USER+adapter-2", "principal": "vercel:user:USER", "profile": "adapter-2"}
        ev["payload"] = {"id": blocked["message"]["id"], "thread": blocked["message"]["thread"], **blocked["message"]["task"]["blocked"], "by": by}
        ev["message"] = copy.deepcopy(blocked["message"])
        lines.append(ev)
    return lines


def add_synthetic_sandbox(text: str) -> str:
    rows = text.splitlines()
    i = next(n for n, line in enumerate(rows) if line.startswith("NAME"))
    header = rows[i]
    starts = [m.start() for m in re.finditer(r"(?<!\S)\S", header)]
    cols = [
        "syn-running-otter-AAAAAA",
        "running",
        "1 hour ago",
        "iad1",
        "16,384 MB",
        "8",
        "vercel/sandbox/node@sha256:09d0e5165f0b…",
        "in 8 minutes",
        "snap_e73c941462174624a601562b2475",
        "-",
        "app:factory, job:adapter-build, lane:adapter, repo:storefront, task:msg_syn-klaviyo-build_1",
        "212.4s",
        "3.1 MiB / 161 MiB",
    ]
    parts = header.split()
    widths = [b - a for a, b in zip(starts, starts[1:])]
    if len(parts) != 14 or len(starts) != 14:
        return text
    line = ""
    for n, col in enumerate(cols):
        w = widths[n] if n < len(widths) else len(col) + 1
        line += col.ljust(w) if n != 12 else col
    rows.insert(i + 1, line)
    return "\n".join(rows) + "\n"


START_LOG = """\
npm warn deprecated inflight@1.0.6: This module is not supported, and leaks memory.
added 1184 packages, and audited 1185 packages in 41s
found 0 vulnerabilities
task #msg_syn-klaviyo-build_1: anthropic/claude-opus-5.5 on factory/build/adapters-v1/klaviyo-klaviyo-source, at most 5400s, $30, 400 turns
"""


def add_synthetic_402(data: dict) -> dict:
    r = copy.deepcopy(data["requests"][0])
    r.update(generationId="gen_syn402", timestamp="2026-12-18T19:05:00.000Z", httpStatus=402, inputTokens=0, outputTokens=0, cost=0.0, billedCost=0.0)
    data["requests"].insert(0, r)
    return data


def add_synthetic_tick(lines: list) -> list:
    base = next((o for o in lines if o.get("data", {}).get("requestPath") == "/api/cron/tick"), None)
    if not base:
        return lines
    out = []
    for n, msg in enumerate(
        [
            {"turn": "tick", "repo": "storefront", "lane": "adapter", "task": "msg_syn-okendo-plan_1", "outcome": "budget"},
            {"turn": "tick", "status": "done", "total_ms": 2210, "refreshed": 0, "stopped": 0, "outcomes": {"budget": 1}},
        ]
    ):
        o = copy.deepcopy(base)
        o["data"].update(requestId="syn-budget-tick", timestamp=f"2026-12-18T19:0{5 + n}:00.000Z", message=json.dumps(msg, separators=(",", ":")))
        out.append(o)
    return out + lines


SYN_PR_URL = "https://github.com/acme/storefront/pull/346"
SYN_SHA = "a41c9e7d3b2a19f8e7d6c5b4a3928170f6e5d4c3"
AUTOMERGE_SAYS = "score 3/5 on head, needs 5/5"


def score_3(comments: list) -> list:
    for c in comments:
        if c["author"]["login"] == "greptile-apps":
            c["body"] = (
                c["body"].replace("greptile_confidence_score:5", "greptile_confidence_score:3").replace("Confidence Score: 5/5", "Confidence Score: 3/5")
            )
            c["body"] = re.sub(r"/commit/[0-9a-f]{40}", f"/commit/{SYN_SHA}", c["body"])
        if "url" in c:
            c["url"] = re.sub(r"/pull/\d+", "/pull/346", c["url"])
    return comments


def synthetic_pr(prs: list) -> list:
    pr = copy.deepcopy(next(p for p in prs if p["state"] == "OPEN"))
    pr.update(
        number=346,
        title="feat(sources): Attentive source",
        headRefName="factory/build/adapters-v1/attentive-attentive-source",
        headRefOid=SYN_SHA,
        mergeStateStatus="BLOCKED",
        url=SYN_PR_URL,
        createdAt="2026-12-18T15:20:00Z",
    )
    red = copy.deepcopy(pr["statusCheckRollup"][0])
    red.update(name="test-db", conclusion="FAILURE", workflowName="ci")
    automerge = {
        "__typename": "StatusContext",
        "context": "automerge",
        "state": "FAILURE",
        "description": AUTOMERGE_SAYS,
        "targetUrl": "",
        "startedAt": "2026-12-18T16:00:00Z",
    }
    pr["statusCheckRollup"] = [c for c in pr["statusCheckRollup"] if c.get("name") != "test-db"] + [red, automerge]
    score_3(pr.get("comments", []))
    return [pr] + prs


def synthetic_pr_detail(view: dict, checks: list, pr: dict) -> tuple:
    view = copy.deepcopy(view)
    view.update(
        {
            k: copy.deepcopy(pr[k])
            for k in ("number", "title", "state", "isDraft", "mergeStateStatus", "headRefName", "headRefOid", "url", "createdAt", "statusCheckRollup")
        }
    )
    score_3(view["comments"])
    checks = copy.deepcopy(checks)
    fail = copy.deepcopy(checks[0])
    fail.update(name="test-db", state="FAILURE", bucket="fail", description="attentive.test.ts: expected 3 rows, got 0", workflow="ci")
    automerge = copy.deepcopy(checks[0])
    automerge.update(name="automerge", state="FAILURE", bucket="fail", description=AUTOMERGE_SAYS, link="", workflow="")
    return view, [fail] + [c for c in checks if c["name"] != "test-db"] + [automerge]


def review_thread(resolved: bool, outdated: bool, path: str, line: int | None, sev: str, title: str, n: int) -> dict:
    badge = f'<a href=""><img alt="{sev}" src="https://greptile-static-assets.s3.amazonaws.com/badges/{sev.lower()}.svg?v=9" align="top"></a>'
    body = f"{badge} **{title}**\n\n{title}, so the sync reads less than the source holds."
    url = f"{SYN_PR_URL}#discussion_r{n}"
    return {
        "isResolved": resolved,
        "isOutdated": outdated,
        "comments": {"nodes": [{"path": path, "line": line, "body": body, "author": {"login": "greptile-apps"}, "url": url}]},
    }


def synthetic_threads(data: dict) -> dict:
    data = copy.deepcopy(data)
    pr = data["data"]["repository"]["pullRequest"]
    pr.update(number=346, headRefOid=SYN_SHA)
    pr["reviewThreads"]["nodes"] = [
        review_thread(True, False, "lib/sources/adapters/attentive.ts", 31, "P2", "Retry ignores Retry-After", 1),
        review_thread(False, False, "lib/sources/adapters/attentive.ts", 88, "P1", "Cursor dropped on an empty page", 2),
        review_thread(False, True, "packs/attentive/pack.json", None, "P3", "Metric label differs from the registry", 3),
        review_thread(False, False, "tests/sources/attentive.test.ts", 41, "P2", "Fixture holds no subscriber rows", 4),
    ]
    score_3(pr["comments"]["nodes"])
    return data


def key_names(src: Path) -> dict:
    keys = {}
    for p in sorted(src.iterdir()):
        if p.is_file() and not SKIP.match(p.name):
            for real in KEY_FIELD.findall(p.read_text(errors="replace")):
                keys.setdefault(real, f"key{len(keys) + 1}")
    return keys


def dump_json(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False) + "\n"


def main(argv: list | None = None) -> int:
    ap = argparse.ArgumentParser(description="Scrub raw factory recordings into test fixtures, and add the hand-made rows tests need.")
    ap.add_argument("src", type=Path)
    ap.add_argument("dst", type=Path)
    ap.add_argument("--renames", type=Path, required=True, help="JSON list of [pattern, replacement] for names that must not reach the repo")
    args = ap.parse_args(argv)
    renames = json.loads(args.renames.read_text())
    args.dst.mkdir(parents=True, exist_ok=True)
    keys = key_names(args.src)
    out: dict = {}
    for p in sorted(args.src.iterdir()):
        if not p.is_file() or SKIP.match(p.name):
            continue
        text = p.read_text(errors="replace")
        if p.name.startswith("board_tasks") and p.suffix == ".json":
            out[p.name] = board_tasks(json.loads(text))
        elif p.name.startswith("board_read") and p.suffix == ".json":
            out[p.name] = board_read(json.loads(text))
        elif p.suffix == ".jsonl":
            out[p.name] = [tail_line(json.loads(line)) for line in text.splitlines() if line.strip()]
        elif p.suffix == ".json":
            try:
                out[p.name] = json.loads(text) if text.strip() else text
            except ValueError:
                out[p.name] = text
        else:
            out[p.name] = text
    for name, obj in out.items():
        if name.startswith("pr") and not isinstance(obj, str):
            synthetic_review_text(obj)
    if isinstance(out.get("pr_statuses.json"), dict) and "repository" in out["pr_statuses.json"]:
        repo = out["pr_statuses.json"]["repository"]
        out["pr_statuses.json"]["repository"] = {k: repo[k] for k in ("name", "full_name", "private") if k in repo}
    if "board_tasks_work.json" in out:
        add_synthetic_tasks(out["board_tasks_work.json"])
        if "board_tail.jsonl" in out:
            add_synthetic_tail(out["board_tail.jsonl"], out["board_tasks_work.json"])
    if "sandbox_list.txt" in out:
        out["sandbox_list.txt"] = add_synthetic_sandbox(out["sandbox_list.txt"])
        out["sandbox_read_syn-running-otter-AAAAAA.txt"] = START_LOG
    if "gateway_requests.json" in out:
        add_synthetic_402(out["gateway_requests.json"])
    if "tick_logs.jsonl" in out:
        out["tick_logs.jsonl"] = add_synthetic_tick(out["tick_logs.jsonl"])
    if "prs.json" in out:
        out["prs.json"] = synthetic_pr(out["prs.json"])
        if "pr_view.json" in out and "pr_checks.json" in out:
            out["pr_view_346.json"], out["pr_checks_346.json"] = synthetic_pr_detail(out["pr_view.json"], out["pr_checks.json"], out["prs.json"][0])
    if "pr_threads.json" in out:
        out["pr_threads_346.json"] = synthetic_threads(out["pr_threads.json"])
    for name, obj in out.items():
        if name.endswith(".jsonl"):
            text = "".join(json.dumps(o, separators=(",", ":"), ensure_ascii=False) + "\n" for o in obj)
        elif name.endswith(".json") and not isinstance(obj, str):
            text = dump_json(obj)
        else:
            text = obj
        (args.dst / name).write_text(scrub_text(text, keys, renames, table=name.endswith(".txt")))
        print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
