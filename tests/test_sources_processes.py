import json
import subprocess
from dataclasses import replace

import pytest
from conftest import FACTORY, recorded

from fsup import cli
from fsup.app import FsupApp
from fsup.config import Config, config_dir, init
from fsup.keys import resolve_keys
from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources.processes import NO_ROWS, SOURCES
from fsup.theme import P

SHOP = {"name": "shop", "vercel": "storefront", "monitors": "shop-"}
HELPERS = {"name": "helpers", "vercel": "helpers", "monitors": "helpers-", "cron": {"/eve/judge/v1/cron/TOKEN_A": {"monitor": "shop-judge-agent"}}}
HELPERS_TOML = '[[project]]\nname = "helpers"\nvercel = "helpers"\n\n[keys]\n'
COUNT = "vercel_function_invocation_count_count"
HELPER = {"name": "helper", "health": "/eve/v1/health"}
JUDGE = {"name": "judge", "health": "/eve/judge/v1/health", "runs": "judge", "every": 60, "monitor": "shop-judge-agent"}
SHOP_ROWS = ["search", "compare", "guard", "intake", "import", "notes", "sync", "notify"]
HELPERS_ROWS = ["nightly_clean", "quiet_check", "stage_check", "judge"]
# the starter config's five lanes, over a tick log that ended days ago
LANE_ROWS = ["adapter", "maint", "feedback", "build", "proof"]


def config(*projects, ticks=(), **processes):
    return Config(factory=dict(FACTORY), processes={"sentry": "acme", **processes}, projects=list(projects), ticks=list(ticks))


def with_agent(project, *specs):
    return {**project, "host": f"https://{project['name']}.example.com", "agent": list(specs)}


def runs_argv(project, *page):
    return ["vercel", "agent-runs", "list", "-p", project, "--scope", "acme", *page, "-n", "100", "--json"]


def with_switch(project, **entries):
    cron = {**project.get("cron", {}), **{f"/api/{path.replace('__', '/')}": {"switch": switch} for path, switch in entries.items()}}
    return {**project, "edge_config": "ecfg_X", "cron": cron}


def item_argv(item, store="ecfg_X", scope="acme"):
    return ["vercel", "api", f"/v1/edge-config/{store}/item/{item}", "--raw", "--scope", scope]


def tick(name, group="shop", file="/state/ticks.jsonl", **more):
    return {"name": name, "group": group, "file": file, **more}


def feed_of(cfg, runner=None):
    return Feed(SOURCES["processes"], {}, runner or Runner(), cfg)


async def read(cfg, runner=None):
    feed = feed_of(cfg, runner)
    await feed.refresh(Context(), force=True)
    return feed


def cells(feed, *names):
    return {(r.cells["group"], r.cells["name"]): tuple(r.cells[n] for n in names) for r in feed.rows}


def metrics_argv(since, granularity, names='projectName:"storefront" OR projectName:"helpers"', scope="acme"):
    groups = ["--group-by", "projectName", "--group-by", "requestPath", "--group-by", "httpStatus"]
    query = ["-q", f'clientUserAgent:"vercel-cron/1.0" AND ({names})', "-n", "100", "--json"]
    head = ["vercel", "metrics", "vercel.function_invocation.count", "--all", "--scope", scope, "--since", since, "--granularity", granularity]
    return head + groups + query


@pytest.fixture
def override(tmp_path, monkeypatch):
    base = tmp_path / "over"
    base.mkdir()
    monkeypatch.setenv("FSUP_FAKE_OVERRIDE", str(base))
    return lambda name, text: (base / name).write_text(text)


def test_pane_json_through_the_fake_clis(fake, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    init()
    path = config_dir() / "config.toml"
    path.write_text(path.read_text().replace("[keys]\n", HELPERS_TOML))
    assert cli.main(["pane", "processes", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert [r["cells"]["name"] for r in rows] == SHOP_ROWS + ["helper", "reader"] + HELPERS_ROWS + LANE_ROWS
    assert [r["cells"]["group"] for r in rows] == ["shop"] * 10 + ["helpers"] * 4 + ["factory"] * 5
    assert [r["cells"]["state"] for r in rows] == ["late"] + ["ok"] * 7 + ["idle", "ok", "failed"] + ["ok"] * 3 + ["failed", "late", "late", "off", "off"]
    assert [(r["key"], r["flag"]) for r in rows if r["flag"]][:2] == [(["process", "shop/search"], "warn"), (["process", "helpers/nightly_clean"], "bad")]


async def test_every_command_exactly_and_in_the_copied_text(fake):
    feed = await read(config(SHOP, HELPERS))
    want = [
        ["vercel", "crons", "list", "-p", "storefront", "--scope", "acme", "--json"],
        ["vercel", "crons", "list", "-p", "helpers", "--scope", "acme", "--json"],
        metrics_argv("30m", "1m"),
        metrics_argv("3d", "1h"),
        ["sentry", "monitor", "list", "acme/*", "--json", "--fresh"],
    ]
    assert feed.error is None and sorted(fake.argvs()) == sorted(want)
    copied = feed.rows[0].command.split("\n")
    assert (
        len(copied) == 5 and copied[0] == "vercel crons list -p storefront --scope acme --json" and copied[-1] == "sentry monitor list 'acme/*' --json --fresh"
    )


async def test_own_scope_and_no_sentry(fake):
    feed = await read(config(SHOP, sentry=None, scope="other"))
    assert sorted(fake.argvs()) == sorted(
        [
            ["vercel", "crons", "list", "-p", "storefront", "--scope", "other", "--json"],
            metrics_argv("30m", "1m", 'projectName:"storefront"', "other"),
            metrics_argv("3d", "1h", 'projectName:"storefront"', "other"),
        ]
    )
    assert all(set(r.raw["signals"]) == {"calls"} for r in feed.rows)


async def test_a_failed_sentry_leaves_every_row_with_its_note(fake, monkeypatch):
    cfg = config(SHOP, HELPERS, {"name": "bare", "vercel": "storefront"})
    good = cells(await read(cfg), "state")
    monkeypatch.setenv("FSUP_FAKE_FAIL", "monitor list")
    feed = await read(cfg)
    assert feed.error is None and cells(feed, "state") == good
    waits = {k: v[0] for k, v in cells(feed, "waits").items()}
    assert waits.pop(("shop", "search")) == waits.pop(("bare", "search")) == "no run for 31m"
    assert waits.pop(("helpers", "nightly_clean")) == "calls 503"
    assert {k[0]: v for k, v in waits.items()} == {"shop": "no signal: sentry", "helpers": "no signal: sentry", "bare": ""}


async def test_failed_metrics_blank_only_the_crons_they_serve(fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--since 30m")
    got = cells(await read(config(SHOP, HELPERS)), "state", "waits")
    assert got[("shop", "guard")] == ("ok", "no signal: calls")
    assert got[("shop", "import")] == ("unknown", "no signal: calls, monitor")
    assert got[("helpers", "nightly_clean")] == ("failed", "calls 503")
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--since 3d")
    got = cells(await read(config(SHOP, HELPERS)), "state", "waits")
    assert got[("helpers", "nightly_clean")] == ("unknown", "no signal: calls, monitor") and got[("shop", "import")] == ("ok", "")


async def test_a_500_as_the_newest_bucket_reads_failed(fake, override):
    data = json.loads(recorded("cron_calls.json"))
    newest = max(r["timestamp"] for r in data["data"] if r[COUNT])
    data["data"].append({"timestamp": newest, "projectName": "storefront", "requestPath": "/api/cron/sync", "httpStatus": "500", COUNT: 1})
    override("cron_calls.json", json.dumps(data))
    feed = await read(config(SHOP, HELPERS))
    assert cells(feed, "state", "result", "waits")[("shop", "sync")] == ("failed", "500", "calls 500")
    assert [r.cells["name"] for r in feed.rows[:3]] == ["sync", "search", "compare"]


async def test_a_disabled_monitor_changes_nothing(fake, override):
    names = ("state", "result", "waits")
    before = cells(await read(config(SHOP, HELPERS)), *names)
    active = [m for m in json.loads(recorded("monitors.json")) if m["status"] == "active"]
    override("monitors.json", json.dumps(active, indent=1))
    assert len(active) == 3 and cells(await read(config(SHOP, HELPERS)), *names) == before


@pytest.mark.parametrize("broken", [False, True])
async def test_a_project_without_its_cron_list_is_one_row(fake, override, monkeypatch, broken):
    if broken:
        override("crons_helpers.json", '{"error": "forbidden"}')
    else:
        monkeypatch.setenv("FSUP_FAKE_FAIL", "-p helpers")
    feed = await read(config(HELPERS, SHOP))
    said = "parse: vercel crons: no crons list" if broken else "fake: failing on purpose: -p helpers"
    assert feed.error is None and [r.cells["name"] for r in feed.rows] == [""] + SHOP_ROWS
    assert feed.rows[0].cells["group"] == "helpers" and feed.rows[0].cells["state"] == "unknown" and feed.rows[0].cells["waits"] == said


async def test_every_command_failed_is_a_failed_read(fake, monkeypatch):
    feed = await read(config(SHOP, HELPERS))
    assert len(feed.rows) == 12
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--json")
    for result in feed.runner.cache.values():
        result.at -= 700
    await feed.refresh(Context())
    assert feed.error == "fake: failing on purpose: --json" and len(feed.rows) == 12
    assert (await read(config(SHOP))).stale() == "failed: fake: failing on purpose: --json"


async def test_a_poll_reads_calls_and_monitors_again_and_keeps_the_slow_reads(fake):
    feed = await read(config(SHOP))
    first = len(fake.argvs())
    await feed.refresh(Context())
    assert first == 4 and len(fake.argvs()) == first
    for result in feed.runner.cache.values():
        result.at -= 56
    await feed.refresh(Context())
    assert sorted(a[0:2] for a in fake.argvs()[first:]) == [["sentry", "monitor"], ["vercel", "metrics"]]
    assert all("3d" not in a for a in fake.argvs()[first:])


async def test_a_failed_slow_read_is_tried_again_on_the_next_poll(fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "crons list")
    feed = await read(config(SHOP))
    assert len(feed.rows) == 1
    monkeypatch.delenv("FSUP_FAKE_FAIL")
    for result in feed.runner.cache.values():
        result.at -= 56
    await feed.refresh(Context())
    assert len(feed.rows) == 8


async def test_an_agent_reads_its_health_and_both_pages_of_its_runs(fake):
    feed = await read(config(with_agent(SHOP, HELPER, JUDGE)))
    names = ("kind", "state", "last", "result", "every", "waits")
    got = cells(feed, *names)
    assert got[("shop", "helper")] == ("agent", "idle", "", "ready", "on request", "")
    assert got[("shop", "judge")] == ("agent", "ok", "1m", "ok", "1m", "")
    assert cells(feed, "cost")[("shop", "judge")][0] == pytest.approx(0.080718 + 0.0400026)
    assert [r.raw["signals"]["runs"]["result"] for r in feed.rows if r.raw["runs"]] == ["2 runs"]
    asked = [a for a in fake.argvs() if a[1] == "agent-runs"]
    assert asked == [runs_argv("storefront", "--since", "24h"), runs_argv("storefront", "--next", "PAGE_2")]
    health = [["curl", "-fsS", "-m", "10", f"https://shop.example.com/eve/{path}v1/health"] for path in ("judge/", "")]
    assert sorted(a for a in fake.argvs() if a[0] == "curl") == health
    copied = feed.rows[0].command.split("\n")
    assert len(copied) == 7 and copied[-1] == "vercel agent-runs list -p storefront --scope acme --since 24h -n 100 --json"


async def test_an_agent_changes_no_cron_row(fake):
    plain = await read(config(SHOP, HELPERS))
    more = await read(config(with_agent(SHOP, HELPER), HELPERS), plain.runner)
    assert [r.cells for r in more.rows if r.cells["name"] != "helper"] == [r.cells for r in plain.rows]
    assert not [a for a in fake.argvs() if a[1] == "agent-runs"]


async def test_an_agent_and_its_schedule_are_one_row(fake):
    spec = {"name": "judge", "runs": "nightly", "health": "/eve/judge/v1/health"}
    feed = await read(config(with_agent(HELPERS, spec)))
    assert [r.cells["name"] for r in feed.rows] == HELPERS_ROWS
    row = feed.rows[-1]
    assert (row.cells["kind"], row.cells["state"], row.cells["every"], row.raw["path"]) == ("agent", "ok", "1m", "/eve/judge/v1/cron/TOKEN_A")
    assert set(row.raw["signals"]) == {"calls", "monitor", "health", "runs"} and all(row.raw["signals"].values())
    assert row.cells["cost"] == pytest.approx(0.00317086 + 0.00304139)


async def test_a_503_fails_the_agent_and_a_dead_host_is_no_signal(fake, monkeypatch):
    down = {**JUDGE, "health": "/eve/down/v1/health"}
    names = ("state", "result", "waits")
    assert cells(await read(config(with_agent(SHOP, down))), *names)[("shop", "judge")] == ("failed", "503", "health 503")
    monkeypatch.setenv("FSUP_FAKE_FAIL", "/health")
    got = cells(await read(config(with_agent(SHOP, HELPER, JUDGE))), *names)
    assert got[("shop", "helper")] == ("unknown", "", "no signal: health") and got[("shop", "judge")] == ("ok", "ok", "no signal: health")


async def test_a_missed_check_in_makes_a_scheduled_agent_late(fake, override):
    said = json.loads(recorded("monitors.json"))
    next(m for m in said if m["slug"] == "shop-judge-agent")["environments"][0]["status"] = "missed_checkin"
    override("monitors.json", json.dumps(said, indent=1))
    feed = await read(config(with_agent(SHOP, JUDGE)))
    row = next(r for r in feed.rows if r.cells["name"] == "judge")
    assert (row.cells["state"], row.flag, row.cells["waits"]) == ("late", "warn", "monitor missed a check-in")


async def test_a_run_without_a_label_lands_nowhere(fake):
    feed = await read(config(with_agent(SHOP, HELPER, JUDGE, {"name": "door", "runs": "door", "kind": "app"})))
    got = {r.cells["name"]: r.raw["signals"]["runs"]["result"] for r in feed.rows if "runs" in r.raw["signals"]}
    assert got == {"judge": "2 runs", "door": "0 runs"}


async def test_a_failed_page_drops_the_whole_runs_signal(fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--next")
    names = ("state", "waits", "cost")
    feed = await read(config(with_agent(SHOP, JUDGE), with_agent(HELPERS, {"name": "clerk", "runs": "nightly"})))
    got = cells(feed, *names)
    assert feed.error is None and got[("shop", "judge")] == ("ok", "no signal: runs", None)
    assert got[("helpers", "clerk")][:2] == ("ok", "") and got[("helpers", "clerk")][2] > 0


async def test_runs_stop_at_five_pages(fake, override):
    page = json.loads(recorded("runs_storefront_2.json"))
    for n in range(2, 8):
        override(f"runs_storefront_{n}.json", json.dumps({**page, "pagination": {"next": f"PAGE_{n + 1}"}}))
    await read(config(with_agent(SHOP, JUDGE)))
    assert [a[8] for a in fake.argvs() if a[1] == "agent-runs"] == ["24h", "PAGE_2", "PAGE_3", "PAGE_4", "PAGE_5"]


async def test_runs_are_kept_two_minutes_and_old_pages_are_dropped(fake):
    feed = await read(config(with_agent(SHOP, JUDGE)))

    def paged():
        return [a for a in fake.argvs() if a[1] == "agent-runs"]

    old = ("vercel", "agent-runs", "list", "--next", "PAGE_OLD")
    feed.runner.cache[old] = replace(feed.runner.cache[tuple(paged()[1])])
    for result in feed.runner.cache.values():
        result.at -= 60
    await feed.refresh(Context())
    assert len(paged()) == 2 and old in feed.runner.cache
    for result in feed.runner.cache.values():
        result.at -= 61
    await feed.refresh(Context())
    assert len(paged()) == 4 and old not in feed.runner.cache


async def test_an_agent_keeps_its_row_without_the_cron_list(fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "crons list")
    feed = await read(config(with_agent(SHOP, HELPER)))
    assert [(r.cells["name"], r.cells["state"]) for r in feed.rows] == [("", "unknown"), ("helper", "idle")]


def test_the_fake_refuses_since_beside_next(fake):
    got = subprocess.run(runs_argv("storefront", "--since", "24h", "--next", "PAGE_2"), capture_output=True, text=True, check=False)
    assert got.returncode == 1 and "--since" in got.stderr


async def test_ticks_sit_under_their_project_or_after_them_all(fake, monkeypatch):
    monkeypatch.setenv("HOME", "/home/user")
    ticks = [tick("porter", "home", "/x/~/ticks.jsonl"), tick("reader", file="~/state/ticks.jsonl", every=900), tick("clerk", "attic")]
    feed = await read(config(with_agent(SHOP, HELPER), HELPERS, ticks=ticks))
    assert [r.cells["name"] for r in feed.rows] == SHOP_ROWS + ["helper", "reader"] + HELPERS_ROWS + ["porter", "clerk"]
    names = ("kind", "state", "last", "result", "every", "waits")
    assert cells(feed, *names)[("shop", "reader")] == ("tick", "ok", "5m", "two notes read and one o", "15m", "")
    assert cells(feed, "cost")[("shop", "reader")][0] == pytest.approx(0.5 + 0.25 + 0.1 + 1.34)
    asked = sorted(a for a in fake.argvs() if a[0] == "tail")
    assert asked == [["tail", "-n", "50", file] for file in ("/home/user/state/ticks.jsonl", "/state/ticks.jsonl", "/x/~/ticks.jsonl")]
    assert "tail -n 50 /home/user/state/ticks.jsonl" in feed.rows[0].command.split("\n")


async def test_a_config_with_ticks_alone_reads_only_its_files(fake):
    feed = await read(config(ticks=[tick("reader"), tick("gone", file="/state/gone.jsonl", every=60)]))
    assert feed.error is None and {a[0] for a in fake.argvs()} == {"tail"} and len(fake.argvs()) == 2
    assert cells(feed, "state", "waits") == {("shop", "reader"): ("ok", ""), ("shop", "gone"): ("unknown", "no signal: ticks")}
    feed = await read(config(ticks=[tick("gone", file="/state/gone.jsonl")]))
    assert feed.error is None and [r.cells["state"] for r in feed.rows] == ["unknown"]


async def test_a_missing_tick_file_leaves_the_other_rows_alone(fake):
    plain = await read(config(SHOP, HELPERS))
    more = await read(config(SHOP, HELPERS, ticks=[tick("gone", file="/state/gone.jsonl")]), plain.runner)
    assert cells(more, "state", "result", "waits").pop(("shop", "gone")) == ("unknown", "", "no signal: ticks")
    assert [r.cells for r in more.rows if r.cells["name"] != "gone"] == [r.cells for r in plain.rows]


@pytest.mark.parametrize("text", ["", "half a row}\n"])
async def test_a_tick_file_without_a_row_is_no_signal(fake, override, text):
    override("ticks.jsonl", text)
    assert cells(await read(config(ticks=[tick("reader")])), "state", "waits") == {("shop", "reader"): ("unknown", "no signal: ticks")}


async def test_a_failed_tick_leads_its_project(fake, override):
    override("ticks.jsonl", '{"start": 1.5, "ok": true}\n{"start": 9.5, "ok": false, "rc": 1, "result": "no list"}\n')
    feed = await read(config(SHOP, ticks=[tick("reader")]))
    assert [r.cells["name"] for r in feed.rows[:2]] == ["reader", "search"]
    assert (feed.rows[0].cells["state"], feed.rows[0].flag, feed.rows[0].cells["waits"]) == ("failed", "bad", "ticks no list")


async def test_a_tick_keeps_its_row_when_every_other_command_fails(fake, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "--json")
    feed = await read(config(SHOP, ticks=[tick("reader")]))
    assert feed.error is None and [(r.cells["name"], r.cells["state"]) for r in feed.rows] == [("", "unknown"), ("reader", "ok")]
    assert (await read(config(SHOP, ticks=[tick("gone", file="/state/gone.jsonl")]))).error == "fake: failing on purpose: --json"


async def test_a_row_holds_the_command_and_error_of_its_tick_and_switches(fake):
    ticks = [tick("reader"), tick("gone", file="/state/a gone.jsonl")]
    shop = with_switch(SHOP, cron__import=["shop:judges.live", "lost:live", "shop:imports.live", "shop:judges"])
    reads = {r.cells["name"]: r.raw["reads"] for r in (await read(config(shop, ticks=ticks))).rows}
    assert reads["reader"] == {"ticks": {"command": "tail -n 50 /state/ticks.jsonl", "error": None}}
    said = "read failed: tail: /state/a gone.jsonl: No such file or directory"
    assert reads["gone"] == {"ticks": {"command": "tail -n 50 '/state/a gone.jsonl'", "error": said}}
    assert list(reads["import"]) == ["calls", "monitor", "switch shop", "switch lost"] and "switch shop" not in reads["sync"]
    paths = {"shop:judges.live": True, "shop:imports.live": False, "shop:judges": None}
    assert reads["import"]["switch shop"] == {"command": " ".join(item_argv("shop")), "error": None, "paths": paths}
    lost = reads["import"]["switch lost"]
    assert lost["command"] == " ".join(item_argv("lost")) and lost["error"].startswith("read failed: fake: no recording") and lost["paths"] == {}


async def test_a_found_cron_gives_its_name_to_a_tick(fake):
    feed = await read(config(SHOP, ticks=[tick("sync")]))
    keys = [r.key[1] for r in feed.rows]
    assert len(set(keys)) == len(keys) == 9 and {"shop/sync", "shop//api/cron/sync"} <= set(keys)


async def test_a_false_switch_turns_a_row_off_whatever_its_cron_answers(fake):
    before = await read(config(SHOP, HELPERS))
    feed = await read(
        config(with_switch(SHOP, cron__compare=["shop:imports.live"]), with_switch(HELPERS, nightly_clean=["shop:judges.live", "shop:imports.live"])),
        before.runner,
    )
    assert [r.cells["name"] for r in feed.rows] == [n for n in SHOP_ROWS if n != "compare"] + ["compare"] + HELPERS_ROWS[1:] + ["nightly_clean"]
    names = ("last", "result", "every", "next")
    for row, code in ((("shop", "compare"), "200"), (("helpers", "nightly_clean"), "503")):
        assert cells(feed, "state", "waits", "result")[row] == ("off", "switch shop:imports.live off", code)
        assert cells(feed, *names)[row] == cells(before, *names)[row]
    assert [r.flag for r in feed.rows if r.cells["state"] == "off"] == [None, None]
    assert cells(before, "state")[("helpers", "nightly_clean")] == ("failed",)
    shown = SOURCES["processes"].render(feed.rows, {}, Context(), 100)
    off = next(at for at, text in enumerate(shown.plain.split("\n")) if " compare " in text)
    assert {str(span.style) for span in shown.split("\n")[off].spans} == {P["dim"]}


async def test_a_switch_that_is_on_or_not_found_keeps_the_state(fake):
    before = cells(await read(config(SHOP)), "state", "waits")
    entries = {"cron__sync": ["shop:judges.live"], "cron__notes": ["shop:gone.live"], "cron__intake": ["shop:judges"], "cron__search": ["shop:gone.live"]}
    got = cells(await read(config(with_switch(SHOP, **entries))), "state", "waits")
    assert got.pop(("shop", "notes")) == ("ok", "switch shop:gone.live not found") and got.pop(("shop", "intake")) == ("ok", "switch shop:judges not found")
    assert got[("shop", "search")] == ("late", "no run for 31m") and got.items() <= before.items()


@pytest.mark.parametrize("broken", [False, True])
async def test_a_failed_switch_read_is_never_off(fake, override, monkeypatch, broken):
    if broken:
        override("edge_item_shop.json", '{"error": {"code": "forbidden"}}')
    else:
        monkeypatch.setenv("FSUP_FAKE_FAIL", "edge-config")
    got = cells(await read(config(with_switch(SHOP, cron__sync=["shop:imports.live"], cron__search=["shop:imports.live"]))), "state", "waits")
    assert got[("shop", "sync")] == ("ok", "no signal: switch") and got[("shop", "search")] == ("late", "no run for 31m")


async def test_one_read_for_each_store_and_item_and_never_a_write(fake):
    judge = {**JUDGE, "switch": ["shop:imports.live"]}
    shop = with_agent(with_switch(SHOP, cron__sync=["shop:judges.live"], cron__notes=["shop:imports.live", "shop:judges.live"]), judge)
    feed = await read(config(shop, {**with_switch(HELPERS, stage_check=["shop:judges.live"]), "edge_config": "ecfg_other"}, scope="apps"))
    asked = [a for a in fake.argvs() if a[1] == "api"]
    assert sorted(asked) == [item_argv("shop", scope="apps"), item_argv("shop", "ecfg_other", "apps")]
    assert not {"-X", "--method", "PATCH", "--input", "-F", "-f"} & {word for a in fake.argvs() for word in a}
    assert {name for (_, name), (what,) in cells(feed, "state").items() if what == "off"} == {"notes", "judge"}
    assert "vercel api /v1/edge-config/ecfg_X/item/shop --raw --scope apps" in feed.rows[0].command.split("\n")


async def test_no_project_is_one_line_and_no_command(fake):
    feed = await read(config())
    assert feed.error is None and feed.rows == [] and fake.argvs() == []
    assert SOURCES["processes"].render(feed.rows, {}, Context(), 100).plain == NO_ROWS


async def test_render_has_one_line_a_row(fake):
    rows = (await read(config(SHOP, HELPERS))).rows
    lines = SOURCES["processes"].render(rows, {}, Context(), 60).plain.split("\n")
    assert lines[0].split() == ["GROUP", "NAME", "KIND", "STATE", "LAST", "RESULT", "WAITS", "EVERY", "NEXT", "COST"] and len(lines) == 1 + len(rows)
    assert lines[1].split() == ["!", "shop", "search", "cron", "late", "-", "-", *"no run for 31m".split(), "5m", "-", "-"]
    assert lines[9].split()[:7] == ["!", "helpers", "nightly_clean", "cron", "failed", "1m", "503"]
    assert lines[1].index("no run for 31m") == lines[0].index("WAITS") and lines[1].index("5m", 60) == lines[0].index("EVERY")
    for r in rows:
        r.cells["waits"] = ""
    assert "WAITS  EVERY" in SOURCES["processes"].render(rows, {}, Context(), 60).plain
    rows[1].cells["waits"] = "x" * 60
    long = SOURCES["processes"].render(rows, {}, Context(), 60).plain.split("\n")
    every = long[0].index("EVERY")
    assert every == long[0].index("WAITS") + 27 and long[1][every - 1 : every + 2] == " 5m" and f"{'x' * 60}  10m  " in long[2]


async def test_the_pane_in_the_app(fake):
    cfg = config(SHOP, HELPERS)
    cfg.keys, cfg.windows = resolve_keys({}), [{"name": "agents", "layout": "processes"}]
    app = FsupApp(cfg)
    async with app.run_test(size=(184, 50)) as pilot:
        for _ in range(100):
            await pilot.pause(0.05)
            if app.feeds[("agents", "processes")].rows:
                break
        await pilot.pause(0.1)
        pane = app.panes[("agents", "processes")]
        assert len(pane.shown) == 12 and pane.flags == 2 and pane.worst == "bad"
