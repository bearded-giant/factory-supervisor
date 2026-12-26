import tomllib

from conftest import FACTORY

from fsup.app import FsupApp
from fsup.config import CONFIG_TOML, WINDOWS_TOML, Config, check_windows
from fsup.keys import resolve_keys
from fsup.status import counts, lane_of

LIMITS = tomllib.loads(CONFIG_TOML)["limits"]


def test_lane_by_longest_branch_prefix():
    lanes = LIMITS["lane"]
    assert lane_of("factory/build/adapters-v1/x", lanes) == "adapter"
    assert lane_of("factory/build/q1-proof/a", lanes) == "build"
    assert lane_of("factory/proof/x", lanes) == "proof"
    assert lane_of("feature/x", lanes) is None
    assert [lane_of(f"factory/maint/{job}/x", lanes) for job in ("feedback", "ask", "finding", "ci-health")] == ["feedback"] * 3 + ["maint"]


def test_counts_live_sandboxes_and_open_pulls():
    boxes = [
        {"status": "running", "tags": {"lane": "adapter"}},
        {"status": "stopped", "tags": {"lane": "adapter"}},
        {"status": "pending", "tags": {"lane": "proof"}},
    ]
    prs = [{"state": "OPEN", "headRefName": "factory/build/adapters-v1/a"}, {"state": "MERGED", "headRefName": "factory/build/adapters-v1/b"}]
    got = counts(boxes, prs, LIMITS)
    assert got["live"] == {"adapter": 1, "build": 0, "maint": 0, "feedback": 0, "proof": 1}
    assert got["open"] == {"adapter": 1, "build": 0, "maint": 0, "feedback": 0, "proof": 0}


async def test_status_strip_and_limits_counts_from_the_fake_factory(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    starter = tomllib.loads(CONFIG_TOML)
    cfg = Config(
        factory=dict(FACTORY),
        keys=resolve_keys({}),
        windows=check_windows(tomllib.loads(WINDOWS_TOML)["window"], "test"),
        source=starter["source"],
        limits=starter["limits"],
    )
    app = FsupApp(cfg, window="tick")
    async with app.run_test(size=(184, 50)) as pilot:
        want = (
            "factory live",
            "adapter ● runs 1/4 pulls 2/8",
            "proof ○ off",
            "tick ",
            " done",
            "app ok 0.1.4",
            "spend $8.63 of $300.00 today",
            "needs you 2",
            "actions off",
        )
        for _ in range(120):
            await pilot.pause(0.05)
            line = app.status_bar.render().plain
            if all(w in line for w in want):
                break
        assert all(w in line for w in want), line
        limits = app.feeds[("tick", "limits")]
        assert any(r.cells.get("name") == "adapter" and r.cells.get("live") == 1 and r.cells.get("open") == 2 for r in limits.rows)
    await app.runner.close()


def test_open_pull_counts_take_bot_opened_ones_only():
    bot, person = {"is_bot": True, "login": "app/storefront-factory"}, {"is_bot": False, "login": "owner"}
    prs = [
        {"state": "OPEN", "headRefName": "factory/proof/a", "author": bot},
        {"state": "OPEN", "headRefName": "factory/proof/b", "author": person},
        {"state": "OPEN", "headRefName": "factory/maint/p2/c", "author": bot},
        {"state": "OPEN", "headRefName": "factory/maint/ask/d", "author": bot},
        {"state": "OPEN", "headRefName": "factory/maint/finding/e", "author": bot},
    ]
    assert counts([], prs, LIMITS)["open"] | {} == {"adapter": 0, "build": 0, "maint": 1, "feedback": 2, "proof": 1}


def test_strip_tick_status_colors_follow_the_tick_flags():
    from fsup.model import Row  # pylint: disable=import-outside-toplevel
    from fsup.status import strip  # pylint: disable=import-outside-toplevel
    from fsup.theme import P  # pylint: disable=import-outside-toplevel

    def color(status):
        rows = {"ticks": [Row(cells={"kind": "tick", "time": "18:15:10", "status": status})]}
        text = strip(rows, [], {"live": {}, "open": {}}, {})
        start = text.plain.index(f"18:15:10 {status}")
        return {str(s.style) for s in text.spans if s.start <= start < s.end}

    assert color("done") == {P["green"]} and color("off") == {P["sub"]}
    assert color("busy") == {P["yellow"]} and color("weird") == {P["red"]}
