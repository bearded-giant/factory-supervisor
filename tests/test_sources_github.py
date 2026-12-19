import copy
import json

from conftest import recorded

from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources.base import argvs, greptile
from fsup.sources.github import SOURCES

PRS = SOURCES["prs"]
PR = SOURCES["pr"]
CHECKS = SOURCES["checks"]
THREADS = SOURCES["threads"]


def lines(source, rows, ctx):
    return source.render(rows, {}, ctx, 180).plain.split("\n")


def by_number(rows):
    return {r.cells["pr"]: r for r in rows}


def test_prs_order_score_checks_automerge(cfg):
    rows = PRS.parse([recorded("prs.json")], Context(), {}, cfg)
    assert [r.cells["pr"] for r in rows] == [357, 346, 344, 343]
    assert [r.cells["state"] for r in rows] == ["OPEN", "OPEN", "MERGED", "MERGED"]
    r346, r357 = by_number(rows)[346], by_number(rows)[357]
    assert r346.cells["score"] == 3 and r357.cells["score"] == 5
    assert r346.cells["checks"] == "11/12" and r346.cells["failed"] == 1
    assert r357.cells["checks"] == "12/12" and r357.cells["failed"] == 0
    assert r346.cells["automerge"] == "FAILURE" and "needs 5/5" in r346.cells["automerge_says"]
    assert r357.cells["automerge"] is None
    assert r346.cells["branch"] == "build/adapters-v1/attentive-attentive-source" and r346.cells["score_old"] is False
    assert r346.cells["merge"] == "BLOCKED" and by_number(rows)[344].cells["merge"] == "MERGED"
    assert r346.key == ("pr", "346") and r346.flag_key == "#346"
    assert r346.url == "https://github.com/acme/storefront/pull/346"
    assert r346.flag == "bad" and r357.flag is None
    assert all(r.flag is None for r in rows if r.cells["state"] != "OPEN")
    json.dumps([r.to_json() for r in rows])


def test_prs_each_flag_alone(cfg):
    base = next(p for p in json.loads(recorded("prs.json")) if p["number"] == 357)

    def flag_of(pr):
        return PRS.parse([json.dumps([pr])], Context(), {}, cfg)[0].flag

    assert flag_of(base) is None
    low = copy.deepcopy(base)
    for c in low["comments"]:
        c["body"] = c["body"].replace("greptile_confidence_score:5", "greptile_confidence_score:4")
    assert flag_of(low) == "warn"
    red = copy.deepcopy(base)
    red["statusCheckRollup"][0]["conclusion"] = "FAILURE"
    assert flag_of(red) == "bad"
    for state, want in (("ERROR", "bad"), ("FAILURE", "bad"), ("PENDING", None), ("SUCCESS", None)):
        auto = copy.deepcopy(base)
        auto["statusCheckRollup"].append({"__typename": "StatusContext", "context": "automerge", "state": state, "description": "why"})
        assert flag_of(auto) == want, state
    merged = copy.deepcopy(red)
    merged["state"] = "MERGED"
    assert flag_of(merged) is None


def test_prs_render_one_line_a_row(cfg):
    rows = PRS.parse([recorded("prs.json")], Context(), {}, cfg)
    out = lines(PRS, rows, Context())
    assert len(out) == 2 + len(rows)
    assert out[0].startswith("open 2  merged 2")
    assert "#346" in out[3] and "failure: score 3/5" in out[3] and out[3].startswith("!")
    assert PRS.render([], {}, Context(), 180).plain.split("\n")[0] == "no pull requests"


async def test_prs_through_fake(fake, cfg):
    feed = Feed(PRS, {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error is None
    assert [r.cells["pr"] for r in feed.rows] == [357, 346, 344, 343]
    assert sorted(fake.argvs()) == sorted(argvs(PRS, {}, Context(), cfg.factory))


def test_pr_rows_and_flags(cfg):
    rows = PR.parse([recorded("pr_view_346.json")], Context(pr="346"), {}, cfg)
    fields = {r.cells["field"]: r for r in rows}
    assert list(fields) == ["pull", "state", "head", "merge", "automerge", "score", "checks", "opened"]
    assert fields["pull"].cells["value"] == "#346  feat(sources): Attentive source"
    assert fields["state"].cells["value"] == "open, not a draft"
    assert fields["head"].cells["value"] == "a41c9e7  build/adapters-v1/attentive-attentive-source"
    assert fields["automerge"].cells["value"] == "failure: score 3/5 on head, needs 5/5"
    assert fields["score"].cells["value"] == "3/5"
    assert fields["checks"].cells["value"] == "11 of 12 passed, 1 failed"
    assert {k: r.flag for k, r in fields.items() if r.flag} == {"automerge": "bad", "score": "warn", "checks": "bad"}
    assert all(r.key == ("pr", "346") and r.flag_key == "#346" for r in rows)
    out = lines(PR, rows, Context(pr="346"))
    assert len(out) == 1 + len(rows)
    assert out[-1].startswith("opened") and out[-1].endswith("ago")


def test_pr_tolerates_missing_fields(cfg):
    view = {
        k: v
        for k, v in json.loads(recorded("pr_view.json")).items()
        if k in ("number", "mergeStateStatus", "statusCheckRollup", "comments", "reviews", "headRefOid")
    }
    rows = PR.parse([json.dumps(view)], Context(pr="357"), {}, cfg)
    fields = {r.cells["field"]: r.cells["value"] for r in rows}
    assert fields["pull"] == "#357" and fields["score"] == "5/5" and fields["automerge"] == "no status on head"
    assert not any(r.flag for r in rows)


async def test_pr_through_fake(fake, cfg):
    feed = Feed(PR, {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.waiting == "pick a pr" and not fake.argvs()
    await feed.refresh(Context(pr="346"))
    assert feed.error is None and feed.rows[0].cells["value"].startswith("#346")
    assert fake.argvs()[0][:5] == ["gh", "pr", "view", "346", "-R"]


def test_checks_failed_first_and_flagged(cfg):
    assert CHECKS.ok_codes == (0, 1, 8)
    rows = CHECKS.parse([recorded("pr_checks_346.json")], Context(pr="346"), {}, cfg)
    assert [r.cells["bucket"] for r in rows[:2]] == ["fail", "fail"]
    assert {r.cells["name"] for r in rows[:2]} == {"test-db", "automerge"}
    assert rows[-1].cells["bucket"] == "skipping"
    assert [r.flag for r in rows].count("bad") == 2 and all(r.flag is None for r in rows[2:])
    assert rows[0].flag_key == "#346" and rows[0].key is None
    assert rows[2].url and rows[2].url.startswith("https://github.com/")
    out = lines(CHECKS, rows, Context(pr="346"))
    assert len(out) == 1 + len(rows)
    assert out[0] == "#346  2 failed  10 passed  1 skipped"
    assert CHECKS.parse([""], Context(pr="346"), {}, cfg) == []


async def test_checks_through_fake(fake, cfg):
    feed = Feed(CHECKS, {}, Runner(), cfg)
    await feed.refresh(Context(pr="346"))
    assert feed.error is None and feed.rows[0].flag == "bad"
    assert fake.argvs()[0][:4] == ["gh", "pr", "checks", "346"]


def test_threads_query_braces_fill(cfg):
    got = argvs(THREADS, {}, Context(pr="357"), cfg.factory)
    assert got[0][:10] == ["gh", "api", "graphql", "-F", "owner=acme", "-F", "name=storefront", "-F", "number=357", "-f"]
    query = got[0][10].removeprefix("query=")
    assert "{{" not in query and query.count("{") == query.count("}")
    assert query.startswith(
        "query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){number headRefOid "
    )
    assert argvs(THREADS, {}, Context(), cfg.factory) == "pick a pr"


def test_threads_open_first_and_flags(cfg):
    rows = THREADS.parse([recorded("pr_threads_346.json")], Context(pr="346"), {}, cfg)
    head, threads = rows[0], rows[1:]
    assert head.cells == {"greptile": 3, "old": False, "head": "a41c9e7", "open": 2, "threads": 4}
    assert head.flag == "warn" and head.key == ("pr", "346") and head.url.endswith("/pull/346")
    assert [t.cells["state"] for t in threads] == ["open", "open", "outdated", "resolved"]
    assert [t.flag for t in threads] == ["warn", "warn", None, None]
    assert threads[0].cells["sev"] == "P1" and threads[0].cells["note"] == "Cursor dropped on an empty page"
    assert all(t.flag_key == "#346" and t.url.startswith("https://github.com/") for t in threads)
    out = lines(THREADS, rows, Context(pr="346"))
    assert len(out) == 1 + len(rows)
    assert out[1].startswith("greptile 3/5") and "2 open of 4" in out[1]
    assert "attentive.ts:88" in out[2] and "pack.json " in out[4]


def test_threads_real_recording(cfg):
    rows = THREADS.parse([recorded("pr_threads.json")], Context(pr="357"), {}, cfg)
    assert rows[0].cells["greptile"] == 5 and rows[0].flag is None
    assert [r.cells["state"] for r in rows[1:]] == ["resolved"] and rows[1].cells["line"] is None
    assert not any(r.flag for r in rows)
    assert THREADS.parse(['{"data": {"repository": {"pullRequest": null}}}'], Context(pr="1"), {}, cfg) == []


async def test_threads_through_fake(fake, cfg):
    feed = Feed(THREADS, {}, Runner(), cfg)
    await feed.refresh(Context(pr="357"))
    assert feed.error is None and feed.rows[0].cells["greptile"] == 5
    assert fake.argvs()[0][:3] == ["gh", "api", "graphql"]


def test_follows_and_every():
    assert not PRS.follows and all(SOURCES[n].follows == ("pr",) for n in ("pr", "checks", "threads"))
    assert all(s.every == 60 for s in SOURCES.values())


HEAD = "c6c2be9cae1e788ed93c91fe4aa46b3a787170e6"
SUMMARY = "<!-- greptile_summary -->\n<!-- greptile_confidence_score:{n} -->\nLast reviewed commit: [x](https://github.com/o/r/commit/{sha})"


def test_greptile_takes_the_summary_comment_and_its_commit():
    comments = [
        {"author": {"login": "greptile-apps"}, "body": SUMMARY.format(n=4, sha=HEAD)},
        {"author": {"login": "greptile-apps"}, "body": "<!-- greptile_confidence_score:1 --> a reply, not the summary"},
        {"author": {"login": "x"}, "body": SUMMARY.format(n=2, sha="0" * 40)},
    ]
    assert greptile(comments) == (4, HEAD)
    assert greptile([]) == (None, None)
    assert greptile([{"author": {"login": "greptile-apps"}, "body": "<!-- greptile_summary --> score:5 without a link"}]) == (None, None)


def test_prs_read_open_and_recent_lists_with_author(cfg):
    got = argvs(PRS, {}, Context(), cfg.factory)
    assert [a[a.index("--state") + 1 : a.index("--state") + 4] for a in got] == [["open", "-L", "100"], ["all", "-L", "30"]]
    assert all("head:factory/" in a and "author" in a[-1].split(",") for a in got)
    assert cfg.factory["branch_prefix"] == "factory/"


def many_prs():
    base = json.loads(recorded("prs.json"))[-1]
    out = []
    for n in range(40, 0, -1):
        p = copy.deepcopy(base)
        p.update(
            number=n, state="OPEN" if n == 1 else "MERGED", headRefName=f"factory/build/adapters-v1/p{n}", createdAt=f"2026-12-{(n % 28) + 1:02d}T00:00:00Z"
        )
        out.append(p)
    return out


async def test_an_old_open_pull_request_past_thirty_rows_still_shows(fake, cfg, tmp_path, monkeypatch):
    (tmp_path / "prs.json").write_text(json.dumps(many_prs()))
    monkeypatch.setenv("FSUP_FAKE_OVERRIDE", str(tmp_path))
    feed = Feed(PRS, {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error is None and 1 in by_number(feed.rows) and len(feed.rows) == 31
    assert by_number(feed.rows)[1].cells["state"] == "OPEN" and feed.rows[0].cells["pr"] == 1


async def test_proof_and_maint_pull_requests_show_with_the_prefix_cut(fake, cfg, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_MAP", "prs.json=prs_factory.json")
    feed = Feed(PRS, {}, Runner(), cfg)
    await feed.refresh(Context())
    branches = {r.cells["pr"]: r.cells["branch"] for r in feed.rows}
    assert branches[356] == "proof/l4-ready" and branches[169].startswith("maint/") and branches[357].startswith("build/adapters-v1/")


def test_a_score_on_an_old_head_is_dim_unflagged_and_not_merge(cfg):
    prs = json.loads(recorded("prs.json"))
    p357 = next(p for p in prs if p["number"] == 357)
    p357["headRefOid"] = "f" * 40
    rows = by_number(PRS.parse([json.dumps(prs)], Context(), {}, cfg))
    assert rows[357].cells["score"] == 5 and rows[357].cells["score_old"] is True and rows[357].flag is None
    assert "5/5 old head" in "\n".join(lines(PRS, list(rows.values()), Context()))
    p357["comments"] = [{"author": {"login": "greptile-apps"}, "body": SUMMARY.format(n=3, sha="0" * 40)}]
    assert by_number(PRS.parse([json.dumps(prs)], Context(), {}, cfg))[357].flag is None
    fields = {r.cells["field"]: r for r in PR.parse([json.dumps(p357)], Context(pr="357"), {}, cfg)}
    assert fields["score"].cells["value"].startswith("3/5 old head") and fields["score"].flag is None
