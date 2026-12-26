import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

RECORDED = Path(__file__).resolve().parent.parent / "recorded"
OK = '{"ok":true}\n'
ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z")
START = re.compile(r'(?<="start": )\d+(?:\.\d+)?')
CALLS = {"30m": "cron_calls.json", "3d": "cron_calls_3d.json"}


def log(prog: str, argv: list) -> None:
    path = os.environ.get("FSUP_FAKE_LOG")
    if not path:
        return
    entry = {"prog": prog, "argv": argv, "vercel_token": os.environ.get("VERCEL_TOKEN"), "board_profile": os.environ.get("BOARD_PROFILE")}
    if "--input" in argv:
        entry["input"] = Path(argv[argv.index("--input") + 1]).read_text(encoding="utf-8")
    if argv[:2] == ["board", "reply"] and argv[3:4] == ["-"]:
        entry["stdin"] = sys.stdin.read()
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def mapped(name: str) -> str:
    swaps = dict(pair.split("=", 1) for pair in os.environ.get("FSUP_FAKE_MAP", "").split(",") if "=" in pair)
    return swaps.get(name, name)


def found(name: str) -> Path | None:
    name = mapped(name)
    override = os.environ.get("FSUP_FAKE_OVERRIDE")
    return next((base / name for base in ([Path(override)] if override else []) + [RECORDED] if (base / name).exists()), None)


def recorded(name: str) -> str:
    path = found(name)
    if not path:
        die(f"no recording named {name}")
    return path.read_text(encoding="utf-8")


def sandbox_status(name: str) -> str | None:
    for line in recorded("sandbox_list.txt").splitlines():
        parts = line.split()
        if len(parts) > 1 and parts[0] == name:
            return parts[1]
    return None


def die(msg: str, code: int = 2) -> None:
    sys.stderr.write(f"fake: {msg}\n")
    sys.exit(code)


def flag(argv: list, name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv and argv.index(name) + 1 < len(argv) else None


def board_tasks(argv: list) -> str:
    channel = argv[2] if len(argv) > 2 and not argv[2].startswith("-") else None
    state = flag(argv, "--state") or "ready"
    label = flag(argv, "--label")
    files = {"storefront/work": "board_tasks_work.json", "factory/proof": "board_tasks_proof.json"}
    tasks = []
    for ch, name in files.items():
        if channel in (None, ch):
            tasks += json.loads(recorded(name))["tasks"]
    if state != "all":
        tasks = [t for t in tasks if t["message"]["task"]["state"] == state]
    if label:
        k, _, v = label.partition("=")
        tasks = [t for t in tasks if k in t["message"]["labels"] and (not v or t["message"]["labels"][k] in v.split("|"))]
    ids = [t["message"]["id"] for t in tasks]
    after = flag(argv, "--after")
    start = ids.index(after) + 1 if after in ids else 0
    page = tasks[start : start + int(flag(argv, "-n") or 50)]
    return json.dumps({"tasks": page, "cursor": page[-1]["message"]["id"] if page else "0"})


def shifted(text: str, runs: list, ago: int = 60) -> str:
    # a process row's state depends on the present time, so the newest run of the recording lands ago seconds back
    if not runs:
        return text
    by = datetime.now(timezone.utc) - timedelta(seconds=ago) - datetime.fromisoformat(max(runs))
    return ISO.sub(lambda m: (datetime.fromisoformat(m[0]) + by).isoformat(timespec="milliseconds").replace("+00:00", "Z"), text)


def cron_calls(since: str) -> str:
    text = recorded(CALLS[since])
    return shifted(text, [r["timestamp"] for r in json.loads(text)["data"] if r["vercel_function_invocation_count_count"]])


def newest_run(project: str) -> list:
    return [r["updatedAt"] for r in json.loads(recorded(f"runs_{project}.json"))["runs"]]


def agent_runs(argv: list) -> str:
    cursor = flag(argv, "--next")
    if cursor and "--since" in argv:
        die("--since cannot be used with --next", 1)
    first = f"runs_{flag(argv, '-p')}.json"
    text = recorded(first.replace(".json", f"{cursor.removeprefix('PAGE')}.json") if cursor else first)
    # every page moves by the first one's newest run, so the pages keep their order
    return shifted(text, newest_run(flag(argv, "-p")))


def channel_of(line: str) -> str | None:
    obj = json.loads(line)
    for part in ("message", "payload"):
        msg = obj.get(part)
        if isinstance(msg, str):
            msg = json.loads(msg)
        if isinstance(msg, dict) and msg.get("channel"):
            return msg["channel"]
    return None


def board_tail(argv: list) -> str:
    lines = [line for line in recorded("board_tail.jsonl").splitlines() if line.strip()]
    channel = argv[2] if len(argv) > 2 and not argv[2].startswith("-") else None
    if channel:
        lines = [line for line in lines if channel_of(line) in (channel, None)]
    after = flag(argv, "--after")
    if after:
        cursors = [json.loads(line).get("cursor") for line in lines]
        lines = lines[cursors.index(after) + 1 :] if after in cursors else []
    elif flag(argv, "--last"):
        lines = lines[-int(flag(argv, "--last")) :]
    label = flag(argv, "--label")
    if label:
        k, _, v = label.partition("=")
        keep = []
        for line in lines:
            msg = json.loads(line).get("message") or {}
            if isinstance(msg, str):
                msg = json.loads(msg)
            if msg.get("labels", {}).get(k) == v:
                keep.append(line)
        lines = keep
    return "".join(line + "\n" for line in lines)


def vercel(argv: list) -> str:
    a = argv
    if a[:2] == ["board", "tasks"] and len(a) > 2 and a[2] in ("unblock", "claim", "complete", "block", "cancel", "reopen"):
        return OK
    if a[:2] == ["board", "tasks"]:
        return board_tasks(a)
    if a[:2] == ["board", "channels"]:
        return recorded("board_channels.json")
    if a[:2] == ["board", "tail"]:
        return board_tail(a)
    if a[:2] in (["board", "reply"], ["board", "label"]):
        return OK
    if a[:2] == ["board", "read"]:
        return recorded("board_read.json")
    if a[:2] == ["sandbox", "list"]:
        return recorded("sandbox_list.txt")
    if a[:2] == ["sandbox", "read"]:
        status = sandbox_status(a[2])
        if status != "running":
            die(f"sandbox read on {a[2]} ({status or 'not listed'}): a real read would start a new session on it")
        name = f"sandbox_read_{a[2]}.txt"
        if not found(name):
            die(f"File not found: {a[3]} in sandbox {a[2]}.", 1)
        return recorded(name)
    if a[:1] == ["logs"]:
        return recorded("tick_logs.jsonl")
    if a[:1] == ["api"] and re.fullmatch(r"/v1/edge-config/[^/]+/item/(factory|shop)", a[1]):
        return recorded(f"edge_item_{a[1].rsplit('/', 1)[1]}.json")
    if a[:1] == ["api"] and re.fullmatch(r"/v1/edge-config/[^/]+/items", a[1]) and flag(a, "-X") == "PATCH":
        return '{"status":"ok"}\n'
    if a[:3] == ["ai-gateway", "budgets", "inspect"]:
        return recorded(f"budget_{a[3]}.json")
    if a[:3] == ["ai-gateway", "requests", "list"]:
        return recorded("gateway_requests.json")
    if a[:2] == ["crons", "list"]:
        return recorded(f"crons_{flag(a, '-p')}.json")
    if a[:2] == ["metrics", "vercel.function_invocation.count"] and flag(a, "--since") in CALLS:
        return cron_calls(flag(a, "--since"))
    if a[:2] == ["agent-runs", "list"]:
        return agent_runs(a)
    if a[:2] == ["agent-runs", "trace"]:
        # a trace moves with its project's list, so a run starts at the same time in both
        return shifted(recorded("trace.json"), newest_run(flag(a, "-p")))
    if a[:1] == ["whoami"]:
        return "USER\n"
    die("no recording for vercel " + " ".join(a))
    return ""


def gh(argv: list) -> str:
    a = argv
    if a[:2] == ["pr", "list"]:
        prs = json.loads(recorded("prs.json"))
        state = flag(a, "--state") or "open"
        if state != "all":
            prs = [p for p in prs if str(p.get("state", "OPEN")).lower() == state]
        return json.dumps(prs[: int(flag(a, "-L") or 30)])
    if a[:2] in (["pr", "view"], ["pr", "checks"]):
        name = f"pr_{a[1]}_{a[2]}.json"
        return recorded(name if (RECORDED / name).exists() else f"pr_{a[1]}.json")
    if a[:2] == ["auth", "status"]:
        return "github.com\n  Logged in to github.com account USER\n"
    if a[:1] == ["api"] and a[1] == "graphql":
        return recorded("pr_threads.json")
    if a[:1] == ["api"] and re.fullmatch(r"repos/[^/]+/[^/]+/commits/[^/]+/status", a[1]):
        return recorded("pr_statuses.json")
    if a[:1] == ["api"] and re.fullmatch(r"repos/[^/]+/[^/]+/pulls/\d+/comments", a[1]):
        return recorded("pr_review_comments.json")
    die("no recording for gh " + " ".join(a))
    return ""


def curl(argv: list) -> str:
    if argv and argv[-1].endswith("/healthz"):
        return recorded("healthz.json")
    if argv and argv[-1].endswith("/down/v1/health"):
        sys.stderr.write("curl: (22) The requested URL returned error: 503\n")
        sys.exit(22)
    if argv and argv[-1].endswith("/health"):
        return recorded("health_agent.json")
    die("no recording for curl " + " ".join(argv))
    return ""


def pnpm(argv: list) -> str:
    if "factory:status" in argv:
        banner = "" if "--silent" in argv else "\n> storefront@0.1.0 factory:status /src/storefront\n> tsx scripts/factory_status.ts --json\n\n"
        return banner + recorded("factory_status.json")
    die(f"no recording for pnpm {' '.join(argv)}")
    return ""


def sentry(argv: list) -> str:
    if argv[:2] == ["monitor", "list"]:
        text = recorded("monitors.json")
        # each fake reads its own clock: at the same distance as the cron calls, either could be the newest
        return shifted(text, re.findall(r'"lastCheckIn": "([^"]+)"', text), ago=90)
    die(f"no recording for sentry {' '.join(argv)}")
    return ""


def tail(argv: list) -> str:
    if Path(argv[-1]).name != "ticks.jsonl":
        sys.stderr.write(f"tail: {argv[-1]}: No such file or directory\n")
        sys.exit(1)
    text = recorded("ticks.jsonl")
    starts = [float(at) for at in START.findall(text)]
    by = time.time() - 300 - max(starts, default=0)
    return "".join(START.sub(lambda m: str(float(m[0]) + by), text).splitlines(True)[-int(flag(argv, "-n")) :])


def main(prog: str) -> None:
    argv = sys.argv[1:]
    log(prog, argv)
    if os.environ.get("FSUP_FAKE_HINT"):
        sys.stderr.write('<claude-code-hint v="1"/>\n')
    fail = os.environ.get("FSUP_FAKE_FAIL")
    if fail and fail in " ".join(argv):
        die(f"failing on purpose: {fail}", 1)
    sys.stdout.write({"vercel": vercel, "gh": gh, "curl": curl, "pnpm": pnpm, "sentry": sentry, "tail": tail}[prog](argv))
