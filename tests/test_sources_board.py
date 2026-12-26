import json

import pytest
from conftest import FACTORY, recorded

from fsup.config import Config
from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources.base import argvs
from fsup.sources.board import SOURCES, held, last_said, load_tasks, short_name, short_result, stamp, standing

WORK = recorded("board_tasks_work.json")
PROOF = recorded("board_tasks_proof.json")
PRS = recorded("prs.json")
TAIL = recorded("board_tail.jsonl")
READ = recorded("board_read.json")
BOARD_TAIL = ["--name", "factory", "--scope", "acme"]


def parse(name, outputs, cfg, ctx=None, **opts):
    return SOURCES[name].parse(outputs, ctx or Context(), {"_prev": [], **opts}, cfg)


def render(name, rows, ctx=None, **opts):
    return SOURCES[name].render(rows, opts, ctx or Context(), 200).plain.split("\n")


def pieces(cfg, outputs=None):
    return {r.key[1]: r for r in parse("pieces", outputs or [WORK, PROOF, PRS], cfg)}


def prs_with(number, **fields):
    prs = json.loads(PRS)
    for p in prs:
        if p["number"] == number:
            p.update(fields)
    return json.dumps(prs)


def only(text, state):
    data = json.loads(text)
    return json.dumps({**data, "tasks": [t for t in data["tasks"] if t["message"]["task"]["state"] == state]})


def test_short_names():
    assert short_name("Judge.me source: plan\nrepo: x\nkey: adapters-v1/judge_me-plan\nbranch: b") == "judge_me-plan"
    assert short_name("Fix pull request #346\nkey: storefront-pr-346-fix-1") == "storefront-pr-346-fix-1"
    assert short_name("S4 A: made by producer\nmore") == "S4 A: made by producer"
    assert short_name(None) == ""
    assert short_result("https://github.com/o/r/pull/357 c6c2be9cae1e788ed93c91fe4aa46b3a787170e6") == "PR #357 c6c2be9"
    assert short_result("merged 99649b8e12a950317111186a666a03b4689e8739") == "merged 99649b8"
    assert short_result("06176578e84c956c0915271f0db53f62f594a7d5") == "0617657"


def test_commands_share_one_fetch_and_end_with_board():
    ctx = Context(piece="attentive")
    board = argvs(SOURCES["pieces"], {}, ctx, FACTORY)
    assert board == argvs(SOURCES["stages"], {}, ctx, FACTORY)
    assert [a[3] for a in board[:2]] == ["storefront/work", "factory/proof"]
    assert board[-1][:3] == ["gh", "pr", "list"]
    assert argvs(SOURCES["tasks"], {}, ctx, FACTORY) == board[:2]
    assert argvs(SOURCES["tasks"], {"state": "all"}, ctx, FACTORY) == board[:2]
    blocked = argvs(SOURCES["tasks"], {"state": "blocked", "label": "piece={piece}"}, ctx, FACTORY)
    assert blocked[0][4:8] == ["--state", "blocked", "--label", "piece=attentive"]
    assert argvs(SOURCES["tasks"], {"label": "piece={piece}"}, Context(), FACTORY) == "pick a piece"
    feed = argvs(SOURCES["feed"], {"label": "piece={piece}"}, ctx, FACTORY)
    assert feed[0][:8] == ["vercel", "board", "tail", "storefront/work", "--last", "50", "--json", "--label"]
    for argv in board[:2] + blocked + feed + argvs(SOURCES["feed"], {}, ctx, FACTORY):
        assert argv[-4:] == BOARD_TAIL
    assert SOURCES["feed"].stream and SOURCES["feed"].every is None
    assert all(SOURCES[n].every == 15 for n in ("stages", "pieces", "tasks"))


def test_fix_and_notice_tasks_join_their_piece_by_branch(cfg):
    attentive = pieces(cfg)["attentive"]
    names = [short_name(m["text"]) for m in attentive.raw]
    assert names == ["attentive-plan", "attentive", "attentive-land", "storefront-pr-346-fix-1", "storefront-pr-346-stuck"]
    assert attentive.cells["fixes"] == 1 and attentive.cells["fix"] == "ready"


def test_every_stage_the_recordings_reach(cfg):
    stage = {name: r.cells["stage"] for name, r in pieces(cfg).items()}
    assert stage == {
        "judge_me": "merge",
        "attentive": "fix",
        "gorgias": "blocked",
        "klaviyo": "running",
        "omnisend": "landed",
        "mailchimp": "landed",
        "okendo": "failed",
        "a": "landed",
        "b": "canceled",
    }


def test_merge_needs_a_clean_pull_with_score_five(cfg):
    assert pieces(cfg, [WORK, prs_with(357, comments=[])])["judge_me"].cells["stage"] == "review"
    four = [{"author": {"login": "greptile-apps"}, "body": "<!-- greptile_confidence_score:4 -->"}]
    assert pieces(cfg, [WORK, prs_with(357, comments=four)])["judge_me"].cells["stage"] == "review"
    assert pieces(cfg, [WORK, prs_with(357, mergeStateStatus="BLOCKED")])["judge_me"].cells["stage"] == "review"
    assert pieces(cfg, [WORK, prs_with(357, state="CLOSED")])["judge_me"].cells["stage"] == "queued"
    assert pieces(cfg, [WORK, "[]"])["judge_me"].cells["stage"] == "review"


def test_pull_request_of_a_piece(cfg):
    rows = pieces(cfg)
    judge = rows["judge_me"]
    assert judge.url == "https://github.com/acme/storefront/pull/357"
    assert judge.cells["pr"] == 357 and judge.cells["score"] == 5
    assert judge.cells["checks"]["fail"] == 0 and judge.cells["checks"]["pass"] == judge.cells["checks"]["total"]
    assert rows["attentive"].cells["pr"] == 346 and rows["attentive"].cells["checks"]["fail"] > 0
    assert rows["klaviyo"].cells["pr"] is None and rows["klaviyo"].url is None
    data = json.loads(WORK)
    for t in data["tasks"]:
        if t["message"]["id"] == judge.raw[1]["id"]:
            t["message"]["task"]["result"] = None
    by_branch = pieces(cfg, [json.dumps(data), PRS])["judge_me"]
    assert by_branch.cells["pr"] == 357 and by_branch.url == judge.url


def test_piece_flags_keys_and_notes(cfg):
    rows = pieces(cfg)
    assert {name: r.flag for name, r in rows.items() if r.flag} == {"gorgias": "bad", "okendo": "bad"}
    assert rows["gorgias"].cells["note"] == "needs_input, try 2 of 2"
    assert rows["okendo"].cells["note"].startswith("budget:")
    assert rows["klaviyo"].cells["note"] == "try 1 of 2"
    for name, r in rows.items():
        assert r.key == ("piece", name) and r.flag_key == name
    tight = Config(factory=dict(FACTORY), limits={"job": {"adapter-build": {"tries": 1}}})
    assert pieces(tight)["klaviyo"].flag == "warn"
    assert pieces(tight)["klaviyo"].cells["note"] == "try 1 of 1"
    assert pieces(tight)["judge_me"].flag is None


def test_stages_grid(cfg):
    rows = parse("stages", [WORK, PROOF, PRS], cfg)
    placed = [c["piece"] for r in rows for c in r.cells.values()]
    assert sorted(placed) == sorted(n for n, r in pieces(cfg).items() if r.cells["stage"] != "canceled")
    assert [r.key[1] for r in rows[:3]] == ["gorgias", "okendo", "a"]
    assert rows[0].picks == [
        (s, name, ("piece", name))
        for s, name in (("running", "klaviyo"), ("fix", "attentive"), ("merge", "judge_me"), ("landed", "omnisend"), ("blocked", "gorgias"))
    ]
    blocked = next(r for r in rows if "blocked" in r.cells)
    assert blocked.flag == "bad" and blocked.flag_key in ("gorgias", "okendo")
    assert {r.flag_key for r in rows if r.flag} <= {"gorgias", "okendo"}
    lines = render("stages", rows, Context(piece="attentive"))
    assert "NEEDS YOU 2" in lines[0] and "LANDED 3" in lines[0]
    assert "▸ attentive" in "\n".join(lines)
    assert parse("stages", ['{"tasks": []}', "[]"], cfg) == []


def test_tasks_rows(cfg):
    rows = parse("tasks", [WORK], cfg)
    assert len(rows) == len(json.loads(WORK)["tasks"])
    by = {r.cells["name"]: r for r in rows}
    assert by["gorgias-plan"].flag == "bad" and by["gorgias-plan"].flag_key == "gorgias"
    assert [r.cells["name"] for r in rows if r.flag] == ["gorgias-plan", "okendo-plan"]
    assert by["storefront-pr-346-fix-1"].flag_key == "attentive"
    assert by["klaviyo"].cells["detail"] == f"by adapter-1 until {hhmm('2026-12-18T20:40:00.000Z')}"
    assert by["judge_me-proof"].cells["detail"] == "needs judge_me-land"
    assert by["judge_me"].cells["detail"] == "PR #357 c6c2be9" and by["judge_me"].url.endswith("/pull/357")
    assert by["judge_me"].key == ("task", "msg_6e2f717e-d2b8-4542-9b8a-f3c91a3658ea_1")
    assert by["judge_me"].raw["id"] == by["judge_me"].key[1]


def test_tasks_blocked_view_puts_the_reason_on_its_own_row(cfg):
    rows = parse("tasks", [only(WORK, "blocked")], cfg, state="blocked")
    assert len(rows) == 2 and rows[0].key == rows[1].key and rows[0].flag == "bad"
    lines = render("tasks", rows, state="blocked")
    assert "needs_input" in lines[1] and "2 of 2" in lines[1]
    assert lines[2].strip().startswith("the reference sits behind a partner login")
    assert [r.cells for r in parse("tasks", [recorded("board_tasks_blocked.json")], cfg, state="blocked")] == [{"reason": "nothing waits on you"}]


def test_tasks_from_several_channels_merge(cfg):
    rows = parse("tasks", [WORK, PROOF], cfg)
    assert len(rows) == len(json.loads(WORK)["tasks"]) + len(json.loads(PROOF)["tasks"])
    assert {r.raw.get("channel") for r in rows} == {"storefront/work", "factory/proof"}


def feed_len(text):
    events = [json.loads(x) for x in text.strip().splitlines()]
    pairs = {(e["payload"].get("thread"), e["createdAt"]) for e in events if e["type"] == "task.created"}
    return sum(1 for e in events if e["type"] != "message.posted" or (e["payload"].get("thread"), e["createdAt"]) not in pairs)


def test_feed_newest_first_with_notes(cfg):
    rows = parse("feed", [TAIL], cfg)
    assert len(rows) == feed_len(TAIL) < len(TAIL.strip().splitlines())
    times = [r.cells["time"] for r in rows]
    assert times == sorted(times, reverse=True)
    top = rows[0]
    assert top.cells["event"] == "task.blocked" and top.flag == "bad" and top.flag_key == "gorgias"
    assert top.key == ("task", "msg_syn-gorgias-plan_1")
    assert [r for r in rows if r.flag] == [top]
    reply = next(r for r in rows if r.cells["event"] == "message.posted" and r.cells["note"].startswith("Pull request"))
    assert reply.cells["task"] == "judge_me" and reply.key == ("task", "msg_6e2f717e-d2b8-4542-9b8a-f3c91a3658ea_1")
    notes = {(r.cells["event"], r.cells["task"]): r.cells["note"] for r in rows}
    assert notes[("labels.changed", "judge_me-plan")] == "runs=1"
    assert notes[("task.completed", "judge_me")] == "PR #357 c6c2be9"
    assert notes[("task.claimed", "omnisend")] == "by claude-adapter-queue"


def test_feed_reads_a_string_message_like_a_dict(cfg):
    lines = []
    for raw in TAIL.strip().splitlines():
        e = json.loads(raw)
        lines.append(json.dumps({**e, "message": json.dumps(e["message"])}))
    as_strings = parse("feed", ["\n".join(lines)], cfg)
    assert [r.cells for r in as_strings] == [r.cells for r in parse("feed", [TAIL], cfg)]


def test_feed_owner_notice_warns(cfg):
    work = {t["message"]["id"]: t["message"] for t in json.loads(WORK)["tasks"]}
    stuck = next(m for m in work.values() if m["labels"].get("notice") == "owner")
    build = next(m for m in work.values() if m["id"] == "msg_syn-attentive-build_1")
    events = [
        {"type": "task.created", "createdAt": "2026-12-18T20:00:00.000Z", "payload": {"id": stuck["id"]}, "message": stuck},
        {"type": "task.ready", "createdAt": "2026-12-18T19:00:00.000Z", "payload": {"id": build["id"]}, "message": build},
    ]
    rows = parse("feed", ["\n".join(json.dumps(e) for e in events)], cfg)
    assert rows[0].flag == "warn" and rows[0].flag_key == "attentive"
    assert rows[1].flag is None
    text = "\n".join(json.dumps(e) for e in events)
    assert parse("feed", [text], cfg, _open={stuck["labels"]["pr"]})[0].flag == "warn"
    assert parse("feed", [text], cfg, _open=set())[0].flag is None
    done = {**stuck, "id": "msg_plan_done_1", "labels": {"notice": "owner"}, "text": "plan adapters-v2 is done: its 9 pieces landed"}
    created = {"type": "task.created", "createdAt": "2026-12-18T21:00:00.000Z", "payload": {"id": done["id"]}, "message": done}
    assert parse("feed", [json.dumps(created)], cfg)[0].flag is None


def test_feed_merges_channels_and_keeps_500(cfg):
    lines = TAIL.strip().splitlines()
    merged = parse("feed", ["\n".join(lines[0::2]), "\n".join(lines[1::2])], cfg)
    one = parse("feed", [TAIL], cfg)
    assert sorted(json.dumps(r.cells, sort_keys=True) for r in merged) == sorted(json.dumps(r.cells, sort_keys=True) for r in one)
    assert [r.cells["time"] for r in merged] == [r.cells["time"] for r in one]
    tie = [r.cells["event"] for r in one if r.cells["time"] == "2026-12-18T18:24:09.307Z"]
    assert tie == [json.loads(x)["type"] for x in lines if json.loads(x)["createdAt"] == "2026-12-18T18:24:09.307Z"][::-1]
    many = [
        json.dumps({"type": "task.ready", "createdAt": f"2026-12-18T{i // 3600:02d}:{i // 60 % 60:02d}:{i % 60:02d}Z", "payload": {"id": f"m{i}"}})
        for i in range(600)
    ]
    rows = parse("feed", ["\n".join(many)], cfg)
    assert len(rows) == 500 and rows[0].key == ("task", "m599") and rows[-1].key == ("task", "m100")


def test_render_has_one_line_a_row_under_one_header(cfg):
    ctx = Context(piece="attentive")
    cases = [
        ("stages", [WORK, PROOF, PRS], {}),
        ("pieces", [WORK, PROOF, PRS], {}),
        ("tasks", [WORK, PROOF], {}),
        ("tasks", [only(WORK, "blocked")], {"state": "blocked"}),
        ("feed", [TAIL], {}),
        ("replies", [READ], {}),
        ("stages", ['{"tasks": []}', "[]"], {}),
        ("feed", [""], {}),
    ]
    for name, outputs, opts in cases:
        rows = parse(name, outputs, cfg, ctx, **opts)
        assert len(render(name, rows, ctx, **opts)) == 1 + len(rows), (name, opts)
    lines = render("pieces", parse("pieces", [WORK, PRS], cfg), ctx)
    assert lines[1].startswith("▸  attentive") and any(s.startswith("!  gorgias") for s in lines)


@pytest.mark.parametrize("name", ["stages", "pieces", "tasks"])
def test_parse_raises_on_output_it_cannot_read(cfg, name):
    with pytest.raises(ValueError):
        parse(name, ["not json", "[]"], cfg)


def test_feed_raises_when_no_line_is_json(cfg):
    with pytest.raises(ValueError):
        parse("feed", ["garbage\nmore garbage"], cfg)
    assert len(parse("feed", [TAIL + "\nnot json"], cfg)) == feed_len(TAIL)


def test_keyless_names_drop_links_and_stay_short():
    notice = "pull request #356 (https://github.com/acme/storefront/pull/356) still needs work after 3 fix tasks: red checks: x\nmore"
    assert short_name(notice) == "pull request #356 still needs work afte…" and len(short_name(notice)) == 40
    assert short_name("S4 B: run claims first") == "S4 B: run claims first"
    assert short_name("Omnisend source: plan\nkey: adapters-pilot/omnisend-plan") == "omnisend-plan"


def event_task(name, kind, actor=None):
    for raw in recorded(name).splitlines():
        e = json.loads(raw)
        m = e.get("message")
        m = json.loads(m) if isinstance(m, str) else m
        if e["type"] == kind and m and m.get("task") and (actor is None or actor in str(m["task"].get("claim"))):
            return e, m
    raise AssertionError(f"no {kind} in {name}")


def one_task(m):
    return json.dumps({"tasks": [{"message": m}], "cursor": "0"})


class Tail:
    def __init__(self, lines, argv=("vercel", "board", "tail", "factory/proof", "--last", "50", "--json")):
        self.argv, self.lines = list(argv), list(lines)


def hhmm(iso):
    return stamp(iso).astimezone().strftime("%H:%M")


def test_blocked_task_reads_reason_and_kind_from_task_blocked(cfg):
    e, m = event_task("board_tail_proof.jsonl", "task.blocked")
    assert m["task"]["reason"] is None and m["task"]["blocked"]["reason"]
    rows = parse("tasks", [one_task(m)], cfg, state="blocked")
    assert rows[0].cells["reason"] == " ".join(m["task"]["blocked"]["reason"].split()) and rows[0].cells["kind"] == m["task"]["blocked"]["kind"]
    lines = render("tasks", rows, state="blocked")
    assert m["task"]["blocked"]["kind"] in lines[1] and lines[1].rstrip().endswith("-")
    assert lines[2].strip() == rows[0].cells["reason"][: len(lines[2].strip())]


def test_blocked_since_comes_from_the_newest_blocked_event_in_the_feed_stream(cfg):
    e, m = event_task("board_tail_proof.jsonl", "task.blocked")
    older = {**e, "createdAt": "2026-01-01T00:00:00.000Z"}
    other = {**e, "payload": {**e["payload"], "id": "msg_other_1"}, "createdAt": "2026-12-18T23:00:00.000Z"}
    streams = [Tail([json.dumps(older), json.dumps(e), json.dumps(other), "not json"]), Tail([json.dumps(other)], argv=("vercel", "logs"))]
    rows = parse("tasks", [one_task(m)], cfg, state="blocked", _streams=streams)
    assert rows[0].cells["since"] == e["createdAt"]
    assert parse("tasks", [one_task(m)], cfg, state="blocked")[0].cells["since"] is None


def test_claimed_task_shows_its_holder_and_lease_end(cfg):
    _, m = event_task("board_tail.jsonl", "task.claimed", actor="+")
    claim = m["task"]["claim"]
    assert set(claim) == {"actor", "until"}
    row = parse("tasks", [one_task(m)], cfg)[0]
    assert row.cells["detail"] == f"by {claim['actor'].rpartition('+')[2]} until {hhmm(claim['until'])}"
    m["task"]["claim"] = {"actor": "vercel:project:prj_X:", "until": claim["until"]}
    assert parse("tasks", [one_task(m)], cfg)[0].cells["detail"] == f"by factory until {hhmm(claim['until'])}"


def test_blocked_piece_note_and_unblock_dialog_reason_use_the_real_shape(cfg):
    _, m = event_task("board_tail_proof.jsonl", "task.blocked")
    t = load_tasks([one_task(m)], cfg)[0]
    assert t["reason"] and t["kind"] == m["task"]["blocked"]["kind"]
    gorgias = pieces(cfg)["gorgias"]
    assert gorgias.cells["note"] == "needs_input, try 2 of 2"


def at_utc(iso):
    return stamp(iso).timestamp()


def proof_failed():
    return [t for t in json.loads(PROOF)["tasks"] if t["message"]["task"]["state"] == "failed"]


def mk(tid, state, step, piece=None, branch=None, needs=(), reason="", at="2026-12-19T00:00:00Z"):
    blocked = {"kind": "needs_input", "reason": reason or "why"} if state == "blocked" else {}
    return {
        "id": tid,
        "name": tid,
        "state": state,
        "step": step,
        "piece": piece,
        "branch": branch,
        "needs": list(needs),
        "blocked": blocked,
        "raw": {"createdAt": at},
    }


def test_needs_you_is_only_what_still_holds_something_up():
    tasks = [
        mk("p-build", "completed", "adapter-build", "p", "b/p"),
        mk("p-land", "completed", "land", "p", "b/p"),
        mk("p-fix", "blocked", "fix", None, "b/p"),
        mk("p-proof", "blocked", "adapter-proof", "p", "b/p"),
        mk("q-build-1", "failed", "adapter-build", "q", "b/q", at="2026-12-18T00:00:00Z"),
        mk("q-build-2", "failed", "adapter-build", "q", "b/q"),
        mk("q-land", "waiting", "land", "q", "b/q", needs=["q-build-2"]),
        mk("r-plan", "blocked", "adapter-plan", "r", "b/r", reason="park: no api"),
        mk("check-1", "failed", "proof"),
        mk("check-2", "failed", "proof"),
        mk("after-check-2", "ready", "proof", needs=["check-2"]),
        mk("ci-health", "blocked", "ci-health"),
    ]
    why = standing(tasks)
    assert {k for k, v in why.items() if not v} == held(tasks) == {"p-proof", "q-build-2", "check-2", "ci-health"}
    assert why["p-fix"] == "its piece landed" and why["q-build-1"] == "a newer try replaced it"
    assert why["check-1"] == "nothing waits on it" and why["r-plan"].startswith("the tick")
    assert "p-build" not in why and "q-land" not in why


def test_needs_you_leaves_out_checks_nothing_waits_on_and_history_keeps_them(cfg):
    rows = parse("tasks", [PROOF], cfg)
    failed = {r.cells["name"] for r in rows if r.cells["state"] == "failed"}
    assert failed == {"l1-budget", "l1-turns", "l1-draft-land"} and not [r for r in rows if r.flag]
    now = parse("tasks", [WORK, PROOF], cfg, state="blocked,failed")
    named = [r for r in now if "name" in r.cells]
    assert [r.cells["name"] for r in named] == ["gorgias-plan", "okendo-plan"] and all(r.flag == "bad" for r in named)
    lines = render("tasks", now, state="blocked,failed")
    assert lines[0].split()[:4] == ["TASK", "REASON", "TRY", "SINCE"] and len(lines) == 1 + len(now)
    past = parse("tasks", [WORK, PROOF], cfg, state="blocked,failed", past=True)
    names = [r.cells["name"] for r in past if "name" in r.cells]
    assert set(names) == {"l1-budget", "l1-turns", "l1-draft-land"} and not [r for r in past if r.flag]
    assert {r.cells["why"] for r in past if "name" in r.cells} == {"nothing waits on it"}
    assert any(r.cells.get("reason", "").startswith("error_max_budget_usd") for r in past)
    shown = render("tasks", past, state="blocked,failed", past=True)
    assert shown[0].split()[:4] == ["TASK", "WAS", "PAST", "BECAUSE"] and len(shown) == 1 + len(past) and "nothing waits on it" in shown[1]
    assert [r.cells["name"] for r in parse("tasks", [WORK, PROOF], cfg, state="blocked,failed", past="true") if "name" in r.cells] == names


def test_an_empty_needs_you_says_so_and_counts_the_past(cfg):
    rows = parse("tasks", [PROOF], cfg, state="blocked,failed")
    assert len(rows) == 1 and rows[0].key is None and rows[0].flag is None
    assert rows[0].cells == {"reason": "nothing waits on you; 3 past issues are in the history window"}
    assert render("tasks", rows, state="blocked,failed")[1].strip() == rows[0].cells["reason"]
    none = parse("tasks", ['{"tasks": []}'], cfg, state="blocked,failed")
    assert none[0].cells == {"reason": "nothing waits on you"}
    assert parse("tasks", ['{"tasks": []}'], cfg, state="blocked,failed", past=True)[0].cells == {"reason": "no past issues"}


def test_a_landed_piece_with_a_fix_task_left_blocked_reads_landed(cfg):
    work = json.loads(WORK)
    base = next(t for t in work["tasks"] if t["message"]["id"] == "msg_syn-storefront-pr-346-fix-1_1")
    left = json.loads(json.dumps(base))
    left["message"]["id"] = "msg_left_1"
    left["message"]["labels"].update(branch="factory/build/adapters-v1/omnisend-omnisend-source")
    left["message"]["labels"]["board.task"] = "blocked"
    left["message"]["task"].update(state="blocked", blocked={"kind": "needs_input", "reason": "ok to queue it?"})
    branch = next(t["message"]["labels"]["branch"] for t in work["tasks"] if t["message"]["labels"].get("piece") == "omnisend")
    left["message"]["labels"]["branch"] = branch
    work["tasks"].append(left)
    row = pieces(cfg, [json.dumps(work), PROOF, PRS])["omnisend"]
    assert (row.cells["stage"], row.flag, row.cells["note"], row.cells["fix"]) == ("landed", None, "", "past")
    grid = parse("stages", [json.dumps(work), PROOF, PRS], cfg)
    assert "omnisend" in [r.cells["landed"]["piece"] for r in grid if "landed" in r.cells]
    assert "omnisend" not in [r.cells["blocked"]["piece"] for r in grid if "blocked" in r.cells]


def test_feed_flags_only_what_still_needs_you_once_the_app_says_which(cfg):
    blocked = [r for r in parse("feed", [TAIL], cfg) if r.cells["event"] == "task.blocked" and r.flag == "bad"]
    assert blocked
    tid = blocked[0].key[1]
    assert not [r for r in parse("feed", [TAIL], cfg, _held=set()) if r.flag == "bad"]
    assert [r.key[1] for r in parse("feed", [TAIL], cfg, _held={tid}) if r.flag == "bad"] == [tid]


def test_needs_you_reads_all_states_once_and_shares_the_pieces_read():
    ctx = Context()
    got = argvs(SOURCES["tasks"], {"state": "blocked,failed"}, ctx, FACTORY)
    assert got == argvs(SOURCES["pieces"], {}, ctx, FACTORY)[:2]
    assert argvs(SOURCES["tasks"], {"state": "blocked"}, ctx, FACTORY)[0][5] == "blocked"


def piece_tasks(*specs):
    base = json.loads(WORK)["tasks"][0]
    out = []
    for n, (step, state, extra) in enumerate(specs):
        t = json.loads(json.dumps(base))
        m = t["message"]
        m["id"], m["createdAt"] = f"msg_p{n}_1", f"2026-12-18T1{n}:00:00.000Z"
        m["text"] = f"P {step}\nkey: adapters-v1/p-{step}-{n}"
        m["labels"] = {"piece": "p", "branch": "factory/build/adapters-v1/p-p-source", "lane": "adapter", "step": step, **extra.get("labels", {})}
        m["task"].update(state=state, reason=extra.get("reason"), result=extra.get("result"), claim=None, blocked=None, needs=[])
        out.append(t)
    return json.dumps({"tasks": out, "cursor": "0"})


def test_a_failed_step_makes_the_piece_failed_until_it_lands(cfg):
    failed = piece_tasks(("adapter-plan", "completed", {}), ("adapter-build", "failed", {"reason": "the run pushed nothing"}))
    p = parse("pieces", [failed, "[]"], cfg)[0]
    assert (p.cells["stage"], p.flag, p.cells["note"]) == ("failed", "bad", "the run pushed nothing")
    retried = piece_tasks(("fix", "failed", {"reason": "timed out after 3000s"}), ("fix", "completed", {"result": "abc"}))
    assert parse("pieces", [retried, "[]"], cfg)[0].cells["stage"] != "failed" and parse("pieces", [retried, "[]"], cfg)[0].flag is None
    landed = piece_tasks(("fix", "failed", {"reason": "x"}), ("land", "completed", {"result": "merged abc"}))
    assert parse("pieces", [landed, "[]"], cfg)[0].cells["stage"] == "landed"
    assert {r.flag for r in parse("tasks", [landed], cfg)} == {None}
    grid = parse("stages", [failed, "[]"], cfg)
    assert "blocked" in grid[0].cells and grid[0].cells["blocked"]["note"] == "build failed"
    assert "NEEDS YOU 1" in render("stages", grid)[0]


def test_blocked_comes_before_failed_in_needs_you(cfg):
    rows = parse("pieces", [WORK, piece_tasks(("adapter-build", "failed", {"reason": "x"})), PRS], cfg)
    stages = [r.cells["stage"] for r in rows]
    assert stages.index("blocked") < stages.index("failed")
    grid = parse("stages", [WORK, piece_tasks(("adapter-build", "failed", {"reason": "x"})), PRS], cfg)
    column = [r.cells["blocked"]["piece"] for r in grid if "blocked" in r.cells]
    assert column[0] == "gorgias" and "p" in column[1:]


def test_an_all_canceled_piece_is_canceled_last_and_out_of_stages(cfg):
    rows = parse("pieces", [WORK, PROOF, PRS], cfg)
    b = next(r for r in rows if r.key == ("piece", "b"))
    assert b.cells["stage"] == "canceled" and rows[-1] is b and b.flag is None
    placed = {c["piece"] for r in parse("stages", [WORK, PROOF, PRS], cfg) for c in r.cells.values()}
    assert "b" not in placed


@pytest.mark.parametrize(
    "label, now, rest",
    [
        ("d-2026-12-18", "2026-12-18T19:00:00Z", "budget rest until 00:00 UTC"),
        ("w-2026-12-14", "2026-12-18T19:00:00Z", "budget rest until Mon 00:00 UTC"),
        ("d-2026-12-17", "2026-12-18T19:00:00Z", None),
        ("w-2026-12-07", "2026-12-18T19:00:00Z", None),
        ("2", "2026-12-18T19:00:00Z", None),
        ("daily", "2026-12-18T19:00:00Z", None),
    ],
)
def test_budget_rest_only_for_the_current_period(cfg, label, now, rest):
    tasks = piece_tasks(("adapter-plan", "failed", {"reason": "budget: project factory is over its daily limit", "labels": {"budget": label}}))
    p = parse("pieces", [tasks, "[]"], cfg, _now=at_utc(now))[0]
    assert p.cells["stage"] == "failed" and p.flag == "bad"
    assert p.cells["note"] == (rest or "budget: project factory is over its daily limit")
    assert (p.cells["brief"] == "budget rest") == bool(rest)


PROOF_TAIL = recorded("board_tail_proof.jsonl")


def ev(event, tid, at, **payload):
    return json.dumps({"type": event, "createdAt": f"2026-12-18T{at}:00.000Z", "payload": {"id": tid, "thread": tid.replace("msg_", "thr_"), **payload}})


def flags(lines, cfg):
    return [(r.cells["event"], r.flag) for r in parse("feed", ["\n".join(lines)], cfg)]


def test_feed_blocked_events_since_lifted_raise_nothing(cfg):
    rows = parse("feed", [PROOF_TAIL], cfg)
    blocked = [r for r in rows if r.cells["event"] == "task.blocked"]
    assert len(blocked) == 5 and all(r.flag is None for r in blocked)


def test_feed_flags_follow_the_newest_task_event(cfg):
    assert flags([ev("task.blocked", "msg_a_1", "10:00", kind="needs_input", reason="x")], cfg) == [("task.blocked", "bad")]
    assert flags([ev("task.blocked", "msg_a_1", "10:00"), ev("task.unblocked", "msg_a_1", "10:05")], cfg) == [("task.unblocked", None), ("task.blocked", None)]
    assert flags([ev("task.failed", "msg_a_1", "10:00", reason="r")], cfg) == [("task.failed", "bad")]
    assert flags([ev("task.failed", "msg_a_1", "10:00"), ev("task.ready", "msg_a_1", "10:05")], cfg) == [("task.ready", None), ("task.failed", None)]
    assert flags([ev("task.released", "msg_a_1", "10:00")], cfg) == [("task.released", "warn")]
    assert flags([ev("task.released", "msg_a_1", "10:00"), ev("task.claimed", "msg_a_1", "10:01")], cfg) == [("task.claimed", None), ("task.released", None)]
    assert flags([ev("task.blocked", "msg_a_1", "10:00"), ev("task.ready", "msg_b_1", "10:05")], cfg) == [("task.ready", None), ("task.blocked", "bad")]


def test_feed_stuck_notice_warns_on_its_created_row_only(cfg):
    work = {t["message"]["id"]: t["message"] for t in json.loads(WORK)["tasks"]}
    stuck = next(m for m in work.values() if m["labels"].get("notice") == "owner")
    events = [
        {"type": "task.created", "createdAt": "2026-12-18T20:00:00.000Z", "payload": {"id": stuck["id"]}, "message": stuck},
        {"type": "task.completed", "createdAt": "2026-12-18T20:05:00.000Z", "payload": {"id": stuck["id"], "result": "notice"}, "message": stuck},
    ]
    rows = parse("feed", ["\n".join(json.dumps(e) for e in events)], cfg)
    assert [(r.cells["event"], r.flag) for r in rows] == [("task.completed", None), ("task.created", "warn")]


def test_feed_posted_and_created_pair_is_one_created_row(cfg):
    rows = parse("feed", [TAIL], cfg)
    created = [r for r in rows if r.cells["event"] == "task.created"]
    assert created
    for r in created:
        twins = [
            o
            for o in rows
            if o.cells["event"] == "message.posted"
            and o.cells["time"] == r.cells["time"]
            and o.raw.get("payload", {}).get("thread") == (r.raw.get("payload") or {}).get("thread")
        ]
        assert twins == [] and r.cells["note"]


def test_feed_new_kinds_have_colors_notes_and_factory_claims(cfg):
    rows = {r.cells["event"]: r for r in parse("feed", [PROOF_TAIL], cfg)}
    assert rows["task.failed"].cells["note"] and rows["task.canceled"].cells["note"]
    assert rows["task.released"].cells["note"].startswith("try spent")
    assert rows["task.unblocked"].cells["note"].startswith("by ")
    from fsup.sources.board import EVENT_COLOR  # pylint: disable=import-outside-toplevel

    assert {"failed", "canceled", "released", "unblocked"} <= set(EVENT_COLOR)
    bare = ev(
        "task.claimed",
        "msg_a_1",
        "10:00",
        epoch=1,
        by={"actor": "vercel:project:prj_X:production", "principal": "vercel:project:prj_X:production", "profile": None},
    )
    assert parse("feed", [bare], cfg)[0].cells["note"] == "by factory"


def test_merge_needs_the_score_on_the_head(cfg):
    stale = prs_with(357, headRefOid="f" * 40)
    judge = pieces(cfg, [WORK, stale])["judge_me"]
    assert judge.cells["stage"] == "review" and judge.cells["score_old"] is True and "old" in judge.cells["brief"]


def big_board(tmp_path, monkeypatch, n):
    base = json.loads(WORK)["tasks"][0]
    tasks = []
    for i in range(n):
        t = json.loads(json.dumps(base))
        m = t["message"]
        m["id"], m["createdAt"] = f"msg_big{i:05d}_1", f"2026-12-18T00:00:00.{i:05d}Z"
        m["text"] = f"Big {i}\nkey: adapters-v1/big{i}-plan"
        m["labels"] = {"piece": f"big{i}", "step": "adapter-plan", "lane": "adapter"}
        m["task"].update(state="ready", claim=None, blocked=None, reason=None, result=None, needs=[])
        tasks.append(t)
    (tmp_path / "board_tasks_work.json").write_text(json.dumps({"tasks": tasks, "cursor": "0"}))
    (tmp_path / "board_tasks_proof.json").write_text(json.dumps({"tasks": [], "cursor": "0"}))
    monkeypatch.setenv("FSUP_FAKE_OVERRIDE", str(tmp_path))


async def test_tasks_follow_the_cursor_past_200(fake, cfg, tmp_path, monkeypatch):
    big_board(tmp_path, monkeypatch, 450)
    feed = Feed(SOURCES["tasks"], {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error is None and len(feed.rows) == 450 and not feed.capped
    work = [a for a in fake.argvs() if a[:4] == ["vercel", "board", "tasks", "storefront/work"]]
    assert len(work) == 3 and "--after" not in work[0] and work[1][work[1].index("--after") + 1] == "msg_big00199_1"
    assert any(r.cells["name"] == "big449-plan" for r in feed.rows)


async def test_tasks_stop_at_ten_pages_and_say_so(fake, cfg, tmp_path, monkeypatch):
    big_board(tmp_path, monkeypatch, 2100)
    feed = Feed(SOURCES["pieces"], {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error is None and len(feed.rows) == 2000 and feed.capped
    assert SOURCES["pieces"].cap_note == SOURCES["tasks"].cap_note == "first 2000 tasks"


async def test_a_failed_page_is_a_failed_read(fake, cfg, tmp_path, monkeypatch):
    big_board(tmp_path, monkeypatch, 450)
    monkeypatch.setenv("FSUP_FAKE_FAIL", "msg_big00399_1")
    feed = Feed(SOURCES["tasks"], {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error and feed.rows == []


def test_a_fix_task_takes_its_tries_from_its_lanes_job():
    lanes = Config(factory=dict(FACTORY), limits={"job": {"pr-fix": {"tries": 3}, "proof": {"tries": 1}, "build": {"tries": 4}}})
    tasks = json.loads(piece_tasks(("fix", "ready", {"labels": {"lane": "proof"}}), ("fix", "ready", {}), ("build", "ready", {"labels": {"lane": "build"}})))
    got = [t["tries"] for t in load_tasks([json.dumps(tasks)], lanes)]
    assert got == [1, 3, 4]


def test_the_feedback_lanes_steps_take_their_tries_from_its_two_jobs():
    limits = Config(factory=dict(FACTORY), limits={"job": {"pr-fix": {"tries": 3}, "feedback": {"tries": 1}, "feedback-fix": {"tries": 4}}})
    on = {"labels": {"lane": "feedback"}}
    tasks = json.loads(piece_tasks(("feedback", "ready", on), ("finding", "ready", on), ("fix", "ready", on)))
    assert [t["tries"] for t in load_tasks([json.dumps(tasks)], limits)] == [1, 1, 4]


def test_a_warden_task_takes_its_tries_from_the_data_warden_job():
    limits = Config(factory=dict(FACTORY), limits={"job": {"pr-fix": {"tries": 3}, "data-warden": {"tries": 1}}})
    on = {"labels": {"lane": "maint"}}
    tasks = json.loads(piece_tasks(("data-warden-fix", "ready", on), ("fix", "ready", on)))
    assert [t["tries"] for t in load_tasks([json.dumps(tasks)], limits)] == [1, 3]


def park_blocked(text):
    data = json.loads(text)
    for t in data["tasks"]:
        if t["message"]["id"] == "msg_syn-gorgias-plan_1":
            t["message"]["task"]["blocked"] = {"kind": "needs_input", "reason": "park:oauth the reporting API takes OAuth only"}
    return json.dumps(data)


def test_a_park_block_is_the_ticks_to_settle_so_nothing_flags_it(cfg):
    work = park_blocked(WORK)
    held = parse("tasks", [work, PROOF], cfg, state="blocked,failed")
    assert "msg_syn-gorgias-plan_1" not in {r.key[1] for r in held}
    gorgias = pieces(cfg, [work, PROOF, PRS])["gorgias"]
    assert gorgias.flag is None and gorgias.cells["stage"] != "blocked"


@pytest.mark.parametrize(
    "reason, stage", [("parked: oauth", "parked"), ("parked on the OAuth kit: reporting needs OAuth", "parked"), ("superseded by v2", "canceled")]
)
def test_a_piece_canceled_by_a_park_reads_parked(cfg, reason, stage):
    data = json.loads(WORK)
    for t in data["tasks"]:
        if t["message"]["labels"].get("piece") == "klaviyo":
            t["message"]["task"].update(state="canceled", reason=reason, claim=None)
    row = pieces(cfg, [json.dumps(data), PROOF, PRS])["klaviyo"]
    assert row.cells["stage"] == stage and row.flag is None


def test_park_records_and_plan_done_notices_read_short():
    assert short_name("attentive is parked (OAuth only, waits on the OAuth kit): the API wants OAuth\nIts tasks are canceled") == "attentive parked"
    assert short_name("plan adapters-v2 is done: its 5 pieces landed (a, b, c, d, e). The factory runs nothing more of it") == "plan adapters-v2 done"


def test_feed_leaves_a_park_block_unflagged(cfg):
    tail = [json.loads(line) for line in TAIL.splitlines()]
    blocked = next(e for e in tail if e.get("cursor") == "c1.syn-blocked")
    blocked["payload"]["reason"] = "park:no_reporting nothing a key can read"
    rows = parse("feed", ["\n".join(json.dumps(e) for e in tail)], cfg)
    assert next(r for r in rows if r.cells["event"] == "task.blocked" and r.cells["id"] == "msg_syn-gorgias-plan_1").flag is None


def test_replies_read_newest_first_with_the_block_on_top_and_the_brief_last(cfg):
    rows = parse("replies", [READ], cfg, Context(task="msg_x"))
    by = [r for r in rows if r.cells["kind"] == "by"]
    assert [r.cells["line"] for r in by] == ["adapter-1", "adapter-1", "factory"]
    assert [r.raw["id"][-2:] for r in by] == ["_3", "_2", "_1"]
    first = rows[0].cells
    assert (first["name"], first["state"], first["replies"]) == ("pr-375-fix-1", "blocked", 2)
    assert first["kind"] == "blocked" and first["line"].startswith("blocked (needs_input): PR #375")
    assert all(r.key == ("task", json.loads(READ)["message"]["id"]) for r in rows)
    assert (rows[3].cells["kind"], rows[3].cells["line"]) == ("same", "repeats the block reason above") and rows[3].raw["text"].startswith("@[vercel:user:")
    assert rows[6].cells["line"].startswith("I fixed the red check") and rows[-1].cells["line"].startswith("exit: checks green")
    lines = render("replies", rows)
    assert len(lines) == 1 + len(rows) and lines[0].split() == ["pr-375-fix-1", "blocked", "2", "replies"]
    text = "\n".join(lines)
    assert "**" not in text and "`" not in text and "• factory-pr: the pull request" in text


def test_a_thread_with_no_task_and_no_reply_is_its_text(cfg):
    rows = parse("replies", [json.dumps({"message": {"id": "msg_1", "text": "deploys are green\nagain", "by": {"profile": "ops-1"}}})], cfg)
    assert [(r.cells["kind"], r.cells["line"]) for r in rows] == [("by", "ops-1"), ("text", "deploys are green"), ("text", "again")]
    assert render("replies", rows)[0].split() == ["deploys", "are", "green", "thread", "0", "replies"]


def test_replies_with_nothing_read(cfg):
    assert parse("replies", [""], cfg) == [] and render("replies", []) == ["no thread read for this task"]
    assert argvs(SOURCES["replies"], {}, Context(), FACTORY) == "pick a task"
    assert argvs(SOURCES["replies"], {}, Context(task="msg_1"), FACTORY) == [["vercel", "board", "read", "msg_1", "--json", *BOARD_TAIL]]


async def test_replies_read_the_selected_task_through_the_fake(fake, cfg):
    feed = Feed(SOURCES["replies"], {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.waiting == "pick a task" and not fake.argvs()
    await feed.refresh(Context(task="msg_9"))
    assert fake.argvs() == [["vercel", "board", "read", "msg_9", "--json", *BOARD_TAIL]] and feed.rows[0].cells["replies"] == 2


def test_task_rows_count_replies_and_needs_you_shows_the_latest(cfg):
    rows = parse("tasks", [PROOF], cfg)
    assert sum(1 for r in rows if r.cells["replies"]) == 8 and max(r.cells["replies"] for r in rows) == 2
    shown = render("tasks", rows)
    assert shown[0].split()[:4] == ["TASK", "STEP", "STATE", "RESULT"] and sum(" ↳" in x for x in shown) == 8
    at = shown[0].index("STEP")
    assert all(x[at:].startswith(r.cells["step"] or "-") for x, r in zip(shown[1:], rows))
    past = parse("tasks", [PROOF], cfg, state="blocked,failed", past=True)
    said = [r for r in past if "reply" in r.cells]
    assert len(said) == 2 and all(r.cells["reply"].startswith("↳ builder-1 ") for r in said)
    assert said[0].raw["id"] != said[0].key[1] and len(render("tasks", past, state="blocked,failed", past=True)) == 1 + len(past)


def test_a_last_reply_that_repeats_the_block_reason_is_left_out():
    t = {"reason": "needs a key", "last": {"text": "@[vercel:user:U1] this run is blocked and needs you: needs a key", "by": {"profile": "a-1"}}}
    assert last_said(t) == ""
    t["last"]["text"] = "\n@[vercel:user:U1] here is the key\nmore"
    assert last_said(t) == "↳ a-1: @user here is the key"


def test_stages_marks_where_each_cell_sits_so_a_pane_can_light_one(cfg):
    rows = parse("stages", [WORK, PROOF, PRS], cfg)
    text = SOURCES["stages"].render(rows, {}, Context(), 200)
    first = text.split("\n")[1]
    cells = {s.style.meta["pick"]: first.plain[s.start : s.end] for s in first.spans if getattr(s.style, "meta", None) and "pick" in s.style.meta}
    assert cells == {"running": "klaviyo", "fix": "attentive", "merge": "judge_me", "landed": "omnisend", "blocked": "gorgias"}


def test_a_blocked_fix_task_says_when_its_pull_request_merged(cfg):
    work = json.loads(WORK)
    fix = next(t["message"] for t in work["tasks"] if t["message"]["id"] == "msg_syn-storefront-pr-346-fix-1_1")
    fix["task"].update(state="blocked", blocked={"kind": "needs_input", "reason": "ok to queue it?"})
    fix["labels"]["board.task"] = "blocked"
    held = pieces(cfg, [json.dumps(work), PROOF, prs_with(346, state="MERGED")])["attentive"]
    assert held.cells["stage"] == "blocked" and held.cells["note"] == "needs_input, try 0 of 2, pull merged"
    assert pieces(cfg, [json.dumps(work), PROOF, PRS])["attentive"].cells["note"] == "needs_input, try 0 of 2"


def test_feed_notes_shorten_a_mention(cfg):
    event = {"type": "message.posted", "createdAt": "2026-12-19T00:00:00.000Z", "payload": {"id": "msg_9", "text": "@[vercel:user:U1] plan done"}}
    assert parse("feed", [json.dumps(event)], cfg)[0].cells["note"] == "@user plan done"
