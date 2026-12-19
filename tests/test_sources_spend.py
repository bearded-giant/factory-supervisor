import json
import time

import pytest
from conftest import recorded

from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources.base import argvs
from fsup.sources.spend import SOURCES

KEY = "factory-storefront-build"
BUDGETS = [recorded("budget_project.json"), recorded("budget_api-key.json"), recorded("budget_team.json")]


@pytest.fixture(autouse=True)
def utc(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def budget_rows(cfg, texts=None, keys=(KEY,)):
    return SOURCES["budgets"].parse(texts or BUDGETS, Context(), {"keys": list(keys)}, cfg)


def request_doc(mutate=None, more=None):
    doc = json.loads(recorded("gateway_requests.json"))
    if mutate:
        mutate(doc["requests"])
    doc["pagination"]["next"] = more
    return json.dumps(doc)


def parse(name, cfg, text=None):
    return SOURCES[name].parse([text or recorded("gateway_requests.json")], Context(), {}, cfg)


def lines(name, rows, width=120):
    return SOURCES[name].render(rows, {}, Context(), width).plain.split("\n")


def test_budget_rows_in_order(cfg):
    rows = budget_rows(cfg)
    assert [r.cells["scope"] for r in rows] == ["project factory", f"key {KEY}", "team"]
    assert [r.cells["period"] for r in rows] == ["daily", "daily", "monthly"]
    assert [r.cells["limit"] for r in rows] == [300, 300, 18000]
    assert rows[2].cells["spent"] == pytest.approx(6525.705987107)
    assert [r.cells["pct"] for r in rows] == [2.9, 2.9, 36.3]
    assert [r.raw["scopeType"] for r in rows] == ["project", "api-key", "team"]
    assert all(r.flag is None and r.flag_key is None and r.key is None and r.url is None for r in rows)


@pytest.mark.parametrize(
    ("spend", "pct", "flag"),
    [(0, 0.0, None), (179, 59.7, None), (180, 60.0, "warn"), (239, 79.7, "warn"), (240, 80.0, "bad"), (300, 100.0, "bad"), (330, 110.0, "bad")],
)
def test_budget_thresholds(cfg, spend, pct, flag):
    data = json.loads(BUDGETS[0])
    data["currentSpend"] = spend
    (row,) = budget_rows(cfg, [json.dumps(data)], keys=())
    assert row.cells["pct"] == pct and row.flag == flag
    assert row.flag_key == ("budget:project factory" if flag else None)


def test_budget_without_limit_has_no_meter_or_flag(cfg):
    data = json.loads(BUDGETS[2])
    del data["limitAmount"]
    (row,) = budget_rows(cfg, [json.dumps(data)])
    assert row.cells["pct"] is None and row.flag is None
    assert "n/a" in lines("budgets", [row])[1]


def test_budget_argvs_follow_keys(cfg):
    got = argvs(SOURCES["budgets"], {"keys": ["a", "b"]}, Context(), cfg.factory)
    tail = ["--json", "--scope", "acme"]
    inspect = ["vercel", "ai-gateway", "budgets", "inspect"]
    assert got == [[*inspect, "project", "factory", *tail], [*inspect, "api-key", "a", *tail], [*inspect, "api-key", "b", *tail], [*inspect, "team", *tail]]
    assert len(argvs(SOURCES["budgets"], {}, Context(), cfg.factory)) == 2
    assert argvs(SOURCES["budgets"], {"keys": "solo"}, Context(), cfg.factory)[1][4:6] == ["api-key", "solo"]


async def test_budgets_through_the_fake_cli(cfg, fake):
    feed = Feed(SOURCES["budgets"], {"keys": [KEY]}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error is None
    assert [r.cells["scope"] for r in feed.rows] == ["project factory", f"key {KEY}", "team"]
    assert [r.raw["scopeType"] for r in feed.rows] == ["project", "api-key", "team"]
    assert [r.cells["limit"] for r in feed.rows] == [300, 300, 18000]
    assert [a[3:6] for a in feed.argvs] == [["inspect", "project", "factory"], ["inspect", "api-key", KEY], ["inspect", "team", "--json"]]
    assert sorted(fake.argvs()) == sorted(feed.argvs)


async def test_budget_keys_come_from_config_source_table(cfg, fake):
    cfg.source = {"budgets": {"keys": [KEY]}}
    feed = Feed(SOURCES["budgets"], {}, Runner(), cfg)
    await feed.refresh(Context())
    assert [r.cells["scope"] for r in feed.rows] == ["project factory", f"key {KEY}", "team"]


async def test_requests_and_rollup_share_one_fetch(cfg, fake):
    runner = Runner()
    a, b = Feed(SOURCES["requests"], {}, runner, cfg), Feed(SOURCES["rollup"], {}, runner, cfg)
    await a.refresh(Context())
    await b.refresh(Context())
    assert a.error is None and b.error is None and a.rows and b.rows
    assert runner.spawned == 1 and len(fake.entries()) == 1


def test_requests_and_rollup_use_the_same_argv(cfg):
    assert SOURCES["requests"].commands == SOURCES["rollup"].commands
    got = [argvs(SOURCES[n], {}, Context(), cfg.factory) for n in ("requests", "rollup")]
    assert (
        got[0] == got[1] == [["vercel", "ai-gateway", "requests", "list", "--since", "1h", "-n", "1000", "--json", "--project", "factory", "--scope", "acme"]]
    )


def test_requests_newest_first(cfg):
    rows = parse("requests", cfg)
    raws = json.loads(recorded("gateway_requests.json"))["requests"]
    assert len(rows) == len(raws) == 19
    assert [r.raw["timestamp"] for r in rows] == sorted((r["timestamp"] for r in raws), reverse=True)
    shuffled = request_doc(lambda reqs: reqs.reverse())
    assert [r.raw["generationId"] for r in parse("requests", cfg, shuffled)] == [r.raw["generationId"] for r in rows]


def test_request_cells(cfg):
    rows = parse("requests", cfg)
    row = rows[1].cells
    assert row == {
        "time": "18:54:19",
        "model": "anthropic/claude-opus-5.5",
        "in": 2 + 140287 + 583,
        "out": 433,
        "billed": 0.04380444,
        "http": 200,
        "key": "key1",
        "session": "1d91faf2-f6e2-44ed-82a4-a4144e6001be",
        "more": False,
    }
    assert rows[1].key is None and rows[1].url is None
    assert rows[9].cells["in"] == 2 + 0 + 135637


def test_402_rows_are_flagged(cfg):
    rows = parse("requests", cfg)
    assert [(r.cells["http"], r.flag, r.flag_key) for r in rows[:2]] == [(402, "bad", "402"), (200, None, None)]
    assert sum(r.flag == "bad" for r in rows) == 1
    clean = parse("requests", cfg, request_doc(lambda reqs: reqs.pop(0)))
    assert all(r.flag is None and r.flag_key is None for r in clean)


def test_more_pages_say_so_in_the_header(cfg):
    for name in ("requests", "rollup"):
        assert "more on the next page" not in lines(name, parse(name, cfg))[0]
        assert "more on the next page" in lines(name, parse(name, cfg, request_doc(more="cursor-1")))[0]


def test_rollup_sums_equal_billed_cost(cfg):
    rows = parse("rollup", cfg)
    raws = json.loads(recorded("gateway_requests.json"))["requests"]
    total = sum(r["billedCost"] for r in raws)
    for group in ("key", "hour", "session"):
        part = [r.cells for r in rows if r.cells["group"] == group]
        assert sum(c["billed"] for c in part) == pytest.approx(total)
        assert sum(c["calls"] for c in part) == len(raws)


def test_rollup_blocks(cfg):
    rows = parse("rollup", cfg)
    assert [(r.cells["group"], r.cells["name"], r.cells["calls"]) for r in rows] == [
        ("key", "key1", 19),
        ("hour", "19:00", 1),
        ("hour", "18:00", 18),
        ("session", "1d91faf2-f6e2-44ed-82a4-a4144e6001be", 19),
    ]
    assert rows[3].cells["span"] == "18:33-19:05"
    assert all(r.key is None and r.url is None for r in rows)


def test_rollup_keys_by_billed_and_sessions_by_latest(cfg):
    def mutate(reqs):
        for i, r in enumerate(reqs):
            r["keyId"] = "cheap" if i % 2 else "dear"
            r["clientSessionId"] = "old-run" if i > 12 else "new-run"
            r["billedCost"] = 1.0 if r["keyId"] == "dear" else 0.1

    rows = parse("rollup", cfg, request_doc(mutate))
    by = {g: [r.cells for r in rows if r.cells["group"] == g] for g in ("key", "session")}
    assert [c["name"] for c in by["key"]] == ["dear", "cheap"]
    assert [(c["name"], c["calls"]) for c in by["session"]] == [("new-run", 13), ("old-run", 6)]
    assert sum(c["billed"] for c in by["session"]) == pytest.approx(sum(c["billed"] for c in by["key"]))


def test_rollup_flags_a_402_once(cfg):
    rows = parse("rollup", cfg)
    assert [(r.flag, r.flag_key) for r in rows if r.flag] == [("bad", "402")]
    assert sum(r.cells["n402"] for r in rows if r.cells["group"] == "key") == 1
    clean = parse("rollup", cfg, request_doc(lambda reqs: reqs.pop(0)))
    assert all(r.flag is None and r.flag_key is None for r in clean)
    assert "no 402" in lines("rollup", clean)[0] and "402 x1" in lines("rollup", rows)[0]


def test_empty_window(cfg):
    empty = request_doc(lambda reqs: reqs.clear())
    for name in ("requests", "rollup"):
        rows = parse(name, cfg, empty)
        assert rows == [] and len(lines(name, rows)) == 1


@pytest.mark.parametrize("width", [60, 120, 240])
def test_render_is_one_header_plus_one_line_a_row(cfg, width):
    rows = {"budgets": budget_rows(cfg), "requests": parse("requests", cfg), "rollup": parse("rollup", cfg)}
    for name, got in rows.items():
        assert len(lines(name, got, width)) == 1 + len(got)
        assert lines(name, [], width) and len(lines(name, [], width)) == 1


def test_render_content(cfg):
    budgets = lines("budgets", budget_rows(cfg))
    assert (
        budgets[0].split()[:3] == ["BUDGET", "PERIOD", "SPENT"]
        and budgets[3].lstrip().startswith("team")
        and "36%" in budgets[3]
        and "$18,000.00" in budgets[3]
    )
    hot = json.loads(BUDGETS[0])
    hot["currentSpend"] = 270
    assert lines("budgets", budget_rows(cfg, [json.dumps(hot)], keys=()))[1].startswith("! project factory")
    requests = lines("requests", parse("requests", cfg))
    assert "402" in requests[1] and "$0.0000" in requests[1] and "$0.0438" in requests[2] and "18:54:19" in requests[2] and "1d91faf2" in requests[2]
    rollup = lines("rollup", parse("rollup", cfg))
    assert [ln[:7].strip() for ln in rollup[1:]] == ["key", "hour", "", "session"]
    assert "19 calls" in rollup[0] and "$1.38" in rollup[0] and "1d91faf2-f" not in rollup[4]


def test_cells_and_raw_are_json(cfg):
    for rows in (budget_rows(cfg), parse("requests", cfg), parse("rollup", cfg)):
        for row in rows:
            json.dumps(row.cells)
            json.dumps(row.raw)
            json.dumps(row.to_json())


@pytest.mark.parametrize("name", ["budgets", "requests", "rollup"])
def test_unparseable_output_raises(cfg, name):
    for bad in ("not json", "[]", ""):
        with pytest.raises(ValueError):
            SOURCES[name].parse([bad], Context(), {}, cfg)
    if name != "budgets":
        with pytest.raises(ValueError):
            SOURCES[name].parse(['{"nothing": 1}'], Context(), {}, cfg)
