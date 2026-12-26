import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest
from conftest import RECORDED, recorded

LEAKS = re.compile(
    r"vercel:user:(?!USER)|prj_(?!X)[A-Za-z0-9]|team_(?!X)[A-Za-z0-9]|ecfg_(?!X)|avatars\.githubusercontent"
    r"|Bryan|Grimes|bearded-giant|MDQ6VXNlcj|[A-Z]_k[wg]DO|MDEy|\beyJ"
)
# sha256 of names that must never reach the public repo, so this file does not publish them
INTERNAL = (
    (8, b"r", "fe7280cbed88608f16bac4c90d0bc3700d3eae3d6af167be975e94afbb921093"),
    (13, b"r", "7f7902e6a7eb84a227a17aeb5597714a81714f44fd40f1c5c69803efb6ef689d"),
    (10, b"a", "507b3560865e47b79612f0fea698c7f7fa70911ab2ade044cfca2ff0ce0dad63"),
    (11, b"a", "ffc2fda7848798283dcaf28d1e3307c2182f29b1d0f21b3309adc16ffed19921"),
    (10, b"a", "da0598908e0bed7e8522e5fcf3b9de767c50ff21fdefd8f7f5a67bb64f4b18d6"),
    (8, b"r", "2984b61af0b52136788fae556e0758972429dfe41f7e69ea53048b2842f090c8"),
    (28, b"h", "72583ffe1a746eeff10f724efe895ae8e3d05b6edc7c8e689583d8ee93f63484"),
    (24, b"5", "5b2a2238284bfac9d96d4d56c0dbed5619847c324d46ce36098d12c3c7906a79"),
    (28, b"q", "c4a4b66d7c91e80520aeb644e711c83e1c16a8ebc70dbdf1a5d2a1950c634902"),
    (8, b"3", "ce9d7a4dcf8576bdca1cc5ab43c26a3ce309f75a42facf520dd517454ac7cb6b"),
    (10, b"1", "5ae5ca577e160408566b363fd0a22a0703095c7542f5f55c38a92bb9343a952d"),
    (5, b"w", "872238febc9b69cfce1763def60f00684baa373c155e04327bf32200a6db9d90"),
    (18, b"b", "ef388c07b5d70bcd2c4534d32be1ac774228c1484cdddef6629c7c41c9770ac8"),
    (9, b"a", "305a6aeb4aba6d867123d9c1a34727aec665594871b66539d10850ee1a33f8c5"),
    (9, b"a", "c8eed6d5092c874c720c784a7a988ddfb52ce320e2f70711bdee98f2717d8235"),
    (15, b"i", "64857bfe8840ccc599e17e0314bef93de2bcaaf4b399788d12430f392da17083"),
    (12, b"a", "397f314b04023b7c47dfdfd664be2fcd823f8d0e4c5467ef7af5ce78b489583f"),
    (12, b"a", "b0ca3a6376c55edf9969af908a38252add748b6a9e4e33c3c92662be7762c6ab"),
    (16, b"a", "abd1e5269aba7605184f7e33b21aa506ae84174dc5ac67b8bf5fc3933ff31959"),
    (4, b"h", "4e4780ecef248dd993fb474ca3b4779f752c74ac72faebd9ec880378b9ad6e02"),
    (6, b"r", "7e0bb2518606cadf4e38d8ba8464c573b2dbff3fa65ed64dce45e441ca1a39b5"),
    (7, b"s", "899088f6c83049a6f98573b95da90890432e915fc3877a95d2b64213d1d87d23"),
    (17, b"e", "f099444a302091efd5efad0cd41a37d52dabc7007e04e3729948e5155784ea79"),
    (20, b"e", "0c3b2b223c40ce776d11253a9ec8b60b84b16d564dd26919bc7de9058186a70e"),
    (24, b"e", "c01a47ac023d1e0ce2dfd7f2c77236e9245ed7c1d4d820d7fc2564ef7f3993fb"),
    (21, b"a", "2eaea5f50908c642e62de5e09a00f40681720053e1ae66ab295d75e3fbe9e09f"),
    (17, b"h", "02b1b5469a57b2c5293dedd9131e07fe9b59fa1d38d253f4a0b96f9e498bbc2b"),
    (18, b"a", "4d8dcfe07667a7c91d06248380c7c27d63a4abef8cb76e23f988609333c71b27"),
    (18, b"a", "d5bd8628254e4938f9e08385214329f622653fe4e6ea667421307053864e1f24"),
    (17, b"a", "a24ad4377c5cca077296bd63241f2ab3353b70334d7a6a338bdae39d61f12053"),
    (12, b"w", "5e4905a90b404e942720690a4eb50a0ad5e497941d70ba8ab4ccf7aa2d0ade7a"),
    (12, b"w", "8604d1ca520ab4585a058d79d51dd4ed46fe793fd6d95b5b58a673bc859f3117"),
    (11, b"s", "aeaa7d30aa7f3bb8afbecdfb9bf0ba20cee78f95c48d305ddbbd88d50232609e"),
    (10, b"s", "bd86bc9e01db630abfc80929f1b25e3d013db93445dcaab9b9de151445f3d065"),
    (11, b"s", "41006c80eb5ad88e4dd6ed6a1ba68be59d1847be8994d7edb4a270df69cdc647"),
    (17, b"a", "fd683551e6bf065aa6cb50ac404d32a0f85de7b74aa6e6c67135a1d0f307c65b"),
    (12, b"s", "316a49332ddc06d657160a2e979c17cc5549d15415d03921c0d6cfac0bc5f872"),
    (9, b"l", "ed667a6dbff440c38887fedcab800c3820d565ac1fbc09c311b0bda4d156f246"),
)
REPO = Path(__file__).resolve().parent.parent


def internal_names(data: bytes, guard: tuple = INTERNAL) -> list:
    data = data.lower()
    hits = []
    for n, (size, first, digest) in enumerate(guard):
        i = data.find(first)
        while i != -1:
            if hashlib.sha256(data[i : i + size]).hexdigest() == digest:
                hits.append((n, i))
            i = data.find(first, i + 1)
    return hits


def test_no_ids_or_briefs_leak():
    for path in RECORDED.iterdir():
        assert not LEAKS.search(path.read_text()), path.name


def test_internal_names_finder_matches_any_case_inside_a_word():
    guard = [(10, b"s", hashlib.sha256(b"storefront").hexdigest())]
    assert internal_names(b"x.StoreFront/y", guard) == [(0, 2)]
    assert not internal_names(b"store front", guard)


def test_no_internal_names_in_tracked_files():
    files = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True).stdout.decode().split("\0")
    hits = {f: internal_names((REPO / f).read_bytes()) for f in files if f and (REPO / f).is_file()}
    assert not {f: h for f, h in hits.items() if h}


def test_hand_made_rows_cover_every_flag():
    tasks = [t["message"] for t in json.loads(recorded("board_tasks_work.json"))["tasks"]]
    states = {m["task"]["state"] for m in tasks}
    assert {"blocked", "claimed", "failed", "ready", "waiting", "completed"} <= states
    assert any(m["labels"].get("budget") for m in tasks)
    assert any(m["labels"].get("runs") == "2" for m in tasks)
    assert any(m["labels"].get("notice") == "owner" for m in tasks)
    assert any(m["labels"].get("step") == "fix" and "piece" not in m["labels"] for m in tasks)
    assert any(r["httpStatus"] == 402 for r in json.loads(recorded("gateway_requests.json"))["requests"])
    assert any(c["bucket"] == "fail" for c in json.loads(recorded("pr_checks_346.json")))
    assert any(json.loads(line).get("type") == "task.blocked" for line in recorded("board_tail.jsonl").splitlines())
    assert "running" in recorded("sandbox_list.txt")


def events(name):
    out = []
    for line in recorded(name).splitlines():
        obj = json.loads(line)
        msg = obj.get("message")
        out.append((obj, json.loads(msg) if isinstance(msg, str) else msg))
    return out


def test_audit_recordings_hold_the_shapes_later_fixes_read():
    tail = events("board_tail_proof.jsonl")
    assert {"task.blocked", "task.failed", "task.canceled", "task.released", "task.unblocked"} <= {o["type"] for o, _ in tail}
    blocked = next(m["task"] for o, m in tail if o["type"] == "task.blocked")
    assert set(blocked["blocked"]) == {"kind", "reason"} and blocked["reason"] is None
    claim = next(m["task"]["claim"] for o, m in events("board_tail.jsonl") if o["type"] == "task.claimed" and m and m["task"]["claim"])
    assert set(claim) == {"actor", "until"}
    failed = json.loads(recorded("board_tasks_failed.json"))["tasks"]
    assert len(failed) == 3 and all(t["message"]["task"]["state"] == "failed" and t["message"]["task"]["reason"] for t in failed)
    assert len(json.loads(recorded("board_tasks_ops.json"))["tasks"]) == 1
    ticks = [json.loads(json.loads(line)["data"]["message"]) for line in recorded("tick_logs_6h.jsonl").splitlines() if "data" in json.loads(line)]
    statuses = {t.get("status") for t in ticks if isinstance(t, dict)}
    assert {"done", "off", "overtime"} <= statuses and any(t.get("outcome") == "stuck" for t in ticks if isinstance(t, dict))
    heads = {p["headRefName"].split("/")[1] for p in json.loads(recorded("prs_factory.json"))}
    assert heads == {"build", "proof", "maint"} and all("author" in p for p in json.loads(recorded("prs_factory.json")))
    assert len(json.loads(recorded("gateway_requests_6h.json"))["requests"]) > 100
    assert re.search(r"^\S+\s+running\s+3 hours ago", recorded("sandbox_list_resumed.txt"), re.M)
    assert "sbx_" in recorded("sandbox_sessions.txt")


@pytest.mark.parametrize(
    "argv, swap, want",
    [
        (["gh", "pr", "list", "--state", "all"], "prs.json=prs_factory.json", "factory/proof/"),
        (["vercel", "sandbox", "list"], "sandbox_list.txt=sandbox_list_resumed.txt", "3 hours ago"),
        (["vercel", "logs"], "tick_logs.jsonl=tick_logs_6h.jsonl", "overtime"),
        (["vercel", "ai-gateway", "requests", "list"], "gateway_requests.json=gateway_requests_6h.json", "gen_"),
        (["vercel", "board", "tasks", "factory/proof", "--state", "all"], "board_tasks_proof.json=board_tasks_failed.json", "failed"),
        (["vercel", "board", "tail", "factory/proof", "--last", "100"], "board_tail.jsonl=board_tail_proof.jsonl", "task.released"),
    ],
)
def test_fake_map_serves_the_audit_recordings(fake, monkeypatch, argv, swap, want):
    plain = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
    monkeypatch.setenv("FSUP_FAKE_MAP", swap)
    swapped = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
    assert want in swapped and swapped != plain


def test_hand_made_blocked_and_claimed_rows_use_the_real_shapes():
    tasks = {t["message"]["id"]: t["message"]["task"] for t in json.loads(recorded("board_tasks_work.json"))["tasks"]}
    blocked, claimed = tasks["msg_syn-gorgias-plan_1"], tasks["msg_syn-klaviyo-build_1"]
    assert set(blocked["blocked"]) == {"kind", "reason"} and blocked["reason"] is None
    assert set(claimed["claim"]) == {"actor", "until"} and "+" in claimed["claim"]["actor"]
    tail = [json.loads(line) for line in recorded("board_tail.jsonl").splitlines()]
    syn = next(e for e in tail if e.get("cursor") == "c1.syn-blocked")
    assert {"id", "thread", "kind", "reason", "by"} <= set(syn["payload"])
