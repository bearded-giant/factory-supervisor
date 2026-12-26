import json
import re
import string
from dataclasses import dataclass, replace
from typing import Callable

from fsup.model import CONTEXT_NAMES, Context

BOARD = ["--name", "{board}", "--scope", "{scope}"]
PROJECT = ["--project", "{project}", "--scope", "{scope}"]
PR_FIELDS = "number,title,headRefName,headRefOid,state,isDraft,mergeStateStatus,statusCheckRollup,createdAt,url,comments,author"


def pr_list(state: str, limit: str) -> list:
    return ["gh", "pr", "list", "-R", "{repo}", "--search", "head:{branch_prefix}", "--state", state, "-L", limit, "--json", PR_FIELDS]


# an old open pull request can sit past the newest 30, so read every open one too
PR_LISTS = [pr_list("open", "100"), pr_list("all", "30")]
SCORE = re.compile(r"greptile_confidence_score:(\d)")
SUMMARY = "<!-- greptile_summary -->"
REVIEWED = re.compile(r"/commit/([0-9a-f]{40})")
CHECK_PASS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
CHECK_FAIL = {"FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE", "ERROR", "STALE"}


@dataclass
class Source:
    name: str
    what: str
    commands: list | Callable
    every: float | None
    parse: Callable
    render: Callable
    follows: tuple = ()
    stream: bool = False
    on_fail: Callable | None = None
    ok_codes: tuple = (0,)
    gate: Callable | None = None
    pages: Callable | None = None
    cap_note: str = ""

    def templates(self, opts: dict) -> list:
        return self.commands(opts) if callable(self.commands) else self.commands


def pinned(opts: dict, ctx: Context) -> Context:
    return replace(ctx, process=opts["process"]) if opts.get("process") else ctx


def pin(source: Source, opts: dict) -> Source:
    if not opts.get("process") or "process" not in source.follows:
        return source
    # without the follow, the app polls, flags and keeps the pane as it does one that follows no selection
    return replace(
        source,
        follows=tuple(name for name in source.follows if name != "process"),
        gate=source.gate and (lambda runner, ctx, config: source.gate(runner, pinned(opts, ctx), config)),
        render=lambda rows, shown, ctx, width: source.render(rows, shown, pinned(opts, ctx), width),
    )


def fields(text: str) -> list:
    try:
        return [name for _, name, _, _ in string.Formatter().parse(text) if name]
    except ValueError:
        return []


def fill(text: str, values: dict) -> str:
    return text.format_map(values)


def template_values(ctx: Context, factory: dict) -> dict:
    values = {k: v for k, v in factory.items() if not isinstance(v, list)}
    owner, _, name = str(factory.get("repo", "")).partition("/")
    return {**values, "repo_owner": owner, "repo_name": name, **ctx.values()}


def greptile(comments: list) -> tuple:
    score = sha = None
    for c in comments or []:
        body = c.get("body") or ""
        if str((c.get("author") or {}).get("login", "")).startswith("greptile") and SUMMARY in body:
            m, k = SCORE.search(body), REVIEWED.search(body)
            score, sha = (int(m.group(1)), k.group(1) if k else None) if m else (None, None)
    return score, sha


def old_head(pr: dict, score, sha) -> bool:
    return score is not None and sha != pr.get("headRefOid")


def merge_prs(texts: list) -> list:
    seen: dict = {}
    for text in texts:
        for p in json.loads(text.strip() or "[]"):
            seen.setdefault(p.get("number"), p)
    return list(seen.values())


def checks_summary(rollup: list) -> dict:
    out = {"pass": 0, "fail": 0, "pending": 0, "total": 0}
    for c in rollup or []:
        if c.get("context") == "automerge":
            continue
        out["total"] += 1
        state = c.get("conclusion") if c.get("__typename", "CheckRun") == "CheckRun" else c.get("state")
        if c.get("__typename", "CheckRun") == "CheckRun" and c.get("status") not in (None, "COMPLETED"):
            out["pending"] += 1
        elif state in CHECK_PASS:
            out["pass"] += 1
        elif state in CHECK_FAIL:
            out["fail"] += 1
        else:
            out["pending"] += 1
    return out


def fill_opts(opts: dict, ctx: Context, factory: dict) -> dict:
    values = template_values(ctx, factory)
    out = {}
    for k, v in opts.items():
        try:
            out[k] = fill(v, values) if isinstance(v, str) else v
        except (KeyError, ValueError, IndexError):
            out[k] = v
    return out


def argvs(source: Source, opts: dict, ctx: Context, factory: dict) -> list | str:
    ctx = pinned(opts, ctx)
    values = template_values(ctx, factory)
    opts = fill_opts(opts, ctx, factory)
    templates = source.templates(opts)
    texts = [v for v in opts.values() if isinstance(v, str)] + [tok for t in templates for tok in t]
    missing = [n for text in texts for n in fields(text) if n in CONTEXT_NAMES and n not in values]
    if missing:
        return f"pick a {missing[0]}"
    values.update({k: v for k, v in opts.items() if isinstance(v, str) and not k.startswith("_")})
    out = []
    try:
        for template in templates:
            channels = factory.get("channels", []) if any("{channel}" in tok for tok in template) else [None]
            for channel in channels:
                out.append([fill(tok, {**values, "channel": channel}) for tok in template])
    except KeyError as e:
        return f"no value for {{{e.args[0]}}}"
    return out
