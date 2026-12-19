import subprocess

import pytest
from conftest import FACTORY, recorded

from fsup.config import Config
from fsup.model import Context
from fsup.runner import Feed, Runner
from fsup.sources.sandboxes import ENDED, NO_LOG, SOURCES, STARTING, note, relative, untended

RUNNING = "syn-running-otter-AAAAAA"
STOPPED = "copper-allied-kingfisher-7LPoMQ"
COLUMNS = ["NAME", "STATUS", "CREATED", "REGION", "MEMORY", "VCPUS", "IMAGE", "TIMEOUT", "SNAPSHOT", "MOUNTS", "TAGS", "CPU", "NETWORK (OUT/IN)"]
LANES = Config(factory=dict(FACTORY), limits={"lane": {"adapter": {"live_runs": 2}, "proof": {"live_runs": 2}}})


def sandbox(name, status="running", tags="app:factory, job:adapter-build, lane:adapter, repo:storefront, task:msg_1", timeout="in 40 minutes"):
    return [
        name,
        status,
        "5 minutes ago",
        "iad1",
        "16,384 MB",
        "8",
        "vercel/sandbox/node@sha256:09d0e5165f0b…",
        timeout,
        "snap_e73c",
        "-",
        tags,
        "12.5s",
        "1 KiB / 2 KiB",
    ]


def listing(rows, lead="", tail=""):
    table = [COLUMNS] + rows
    widths = [max(len(r[i]) for r in table) + 3 for i in range(len(COLUMNS))]
    lines = ["".join(cell.ljust(w) for cell, w in zip(r, widths)).rstrip() for r in table]
    return lead + "\n".join(lines) + "\n" + tail


def run(name, output, cfg, ctx=None, **opts):
    return SOURCES[name].parse([output], ctx or Context(), opts, cfg)


def lines_of(name, rows, ctx=None, opts=None):
    return SOURCES[name].render(rows, opts or {}, ctx or Context(), 120).plain.split("\n")


def by_name(rows):
    return {r.cells["name"]: r for r in rows}


def test_sources_contract():
    assert set(SOURCES) == {"sandboxes", "runlog", "raw"}
    assert SOURCES["sandboxes"].every == 15 and SOURCES["runlog"].every == 10
    assert SOURCES["runlog"].follows == ("sandbox",) and not SOURCES["sandboxes"].follows and not SOURCES["raw"].commands
    assert SOURCES["runlog"].on_fail is not None and SOURCES["runlog"].ok_codes == (0,)
    assert SOURCES["runlog"].gate is not None and SOURCES["sandboxes"].gate is None


def test_recorded_table_by_header_offsets(cfg):
    rows = run("sandboxes", recorded("sandbox_list.txt"), cfg)
    assert len(rows) == 21
    first = by_name(rows)[RUNNING]
    assert first.key == ("sandbox", RUNNING) and first.url is None
    assert first.cells["status"] == "running" and first.cells["cpu"] == "212.4s" and first.cells["net"] == "3.1 MiB / 161 MiB"
    assert first.raw["network"] == "3.1 MiB / 161 MiB" and first.raw["image"] == "vercel/sandbox/node@sha256:09d0e5165f0b…" and first.raw["mounts"] == "-"
    assert first.raw["snapshot"] == "snap_e73c941462174624a601562b2475" and first.raw["memory"] == "16,384 MB" and first.raw["region"] == "iad1"
    assert by_name(rows)["tomato-ill-flyingfish-A6BDMM"].cells["cpu"] == "807ms"


def test_long_tags_cell_and_two_word_header(cfg):
    tags = "app:factory, job:adapter-build, lane:adapter, repo:storefront, task:msg_6e2f717e-d2b8-4542-9b8a-f3c91a3658ea_1, extra:" + "x" * 120
    rows = run("sandboxes", listing([sandbox("a-long-tagged-sandbox-AAAAAA", tags=tags), sandbox("b-short-BBBBBB", tags="-")]), cfg)
    long, short = rows
    assert long.raw["tags"]["extra"] == "x" * 120 and long.cells["task"] == "msg_6e2f717e-d2b8-4542-9b8a-f3c91a3658ea_1"
    assert long.cells["cpu"] == "12.5s" and long.cells["net"] == "1 KiB / 2 KiB" and "network" in long.raw and "network_out_in" not in long.raw
    assert short.raw["tags"] == {} and short.cells["job"] is None and short.cells["cpu"] == "12.5s"


def test_tags_become_job_lane_repo_task(cfg):
    rows = by_name(run("sandboxes", recorded("sandbox_list.txt"), cfg))
    copper = rows[STOPPED]
    assert (copper.cells["job"], copper.cells["lane"], copper.cells["repo"]) == ("adapter-build", "adapter", "storefront")
    assert copper.cells["task"] == "msg_6e2f717e-d2b8-4542-9b8a-f3c91a3658ea_1"
    assert copper.raw["tags"] == {"app": "factory", "job": "adapter-build", "lane": "adapter", "repo": "storefront", "task": copper.cells["task"]}
    proof = rows["pink-vocational-dinosaur-8w8WRf"]
    assert proof.raw["tags"] == {"app": "factory", "proof": "p1"} and proof.cells["job"] is None and proof.cells["lane"] is None and proof.cells["task"] is None


@pytest.mark.parametrize(
    "text,expected",
    [
        ("1 hour ago", (60, False)),
        ("in 33 minutes", (33, True)),
        ("22 minutes ago", (22, False)),
        ("6 days ago", (8640, False)),
        ("in 1 hour", (60, True)),
        ("in 2 days", (2880, True)),
        ("an hour ago", (60, False)),
        ("30 seconds ago", (0, False)),
        ("just now", (0, False)),
        ("-", None),
        ("", None),
    ],
)
def test_relative_time(text, expected):
    assert relative(text) == expected


def test_age_and_time_left_cells(cfg):
    rows = by_name(run("sandboxes", recorded("sandbox_list.txt"), cfg))
    assert rows[RUNNING].cells["age_min"] == 60 and rows[RUNNING].cells["left_min"] == 8
    assert rows["azure-faint-woodpecker-rbjPmE"].cells["age_min"] == 8640
    assert rows[STOPPED].raw["timeout"] == "in 33 minutes" and rows[STOPPED].cells["left_min"] is None
    assert rows["black-temporary-skink-KaWW2E"].cells["left_min"] is None


def test_running_first_then_the_rest(cfg):
    out = listing([sandbox("old-AAAAAA", "stopped"), sandbox("wait-BBBBBB", "pending"), sandbox("live-CCCCCC"), sandbox("gone-DDDDDD", "stopped")])
    assert [r.cells["name"] for r in run("sandboxes", out, cfg)] == ["live-CCCCCC", "wait-BBBBBB", "old-AAAAAA", "gone-DDDDDD"]


def test_near_timeout_warns_on_a_live_sandbox(cfg):
    rows = by_name(run("sandboxes", recorded("sandbox_list.txt"), cfg))
    assert (rows[RUNNING].flag, rows[RUNNING].flag_key) == ("warn", RUNNING)
    assert all(r.flag is None for n, r in rows.items() if n != RUNNING)
    out = listing(
        [
            sandbox("fine-AAAAAA", timeout="in 10 minutes"),
            sandbox("tight-BBBBBB", timeout="in 9 minutes"),
            sandbox("over-CCCCCC", "stopped", timeout="in 3 minutes"),
        ]
    )
    flags = {r.cells["name"]: r.flag for r in run("sandboxes", out, cfg)}
    assert flags == {"fine-AAAAAA": None, "tight-BBBBBB": "warn", "over-CCCCCC": None}


def test_live_count_over_the_lane_cap_flags_every_live_row_of_the_lane():
    out = listing(
        [
            sandbox("a-AAAAAA"),
            sandbox("b-BBBBBB"),
            sandbox("c-CCCCCC", "pending"),
            sandbox("d-DDDDDD", "stopped"),
            sandbox("p-PPPPPP", tags="app:factory, job:proof, lane:proof, repo:storefront, task:msg_2"),
            sandbox("n-NNNNNN", tags="app:factory, proof:p1"),
        ]
    )
    rows = by_name(run("sandboxes", out, LANES))
    for name in ("a-AAAAAA", "b-BBBBBB", "c-CCCCCC"):
        assert (rows[name].flag, rows[name].flag_key) == ("bad", "lane:adapter")
    assert rows["d-DDDDDD"].flag is None and rows["p-PPPPPP"].flag is None and rows["n-NNNNNN"].flag is None
    assert rows["a-AAAAAA"].raw["lane_live"] == 3 and rows["a-AAAAAA"].raw["lane_cap"] == 2 and rows["p-PPPPPP"].raw["lane_cap"] == 2
    assert (
        lines_of("sandboxes", list(rows.values()))[0].startswith("5 live of 6")
        and "live 3 of 2 on lane adapter" in lines_of("sandboxes", list(rows.values()))[0]
    )


def test_cap_breach_wins_over_near_timeout_and_unlimited_lane_has_no_cap(cfg):
    out = listing([sandbox("a-AAAAAA", timeout="in 4 minutes"), sandbox("b-BBBBBB"), sandbox("c-CCCCCC")])
    assert run("sandboxes", out, LANES)[0].flag == "bad"
    rows = run("sandboxes", out, cfg)
    assert [r.flag for r in rows] == ["warn", None, None] and rows[0].raw["lane_cap"] is None
    assert "live 3 on lane adapter" in lines_of("sandboxes", rows)[0]


def test_at_the_cap_is_not_over():
    rows = run("sandboxes", listing([sandbox("a-AAAAAA"), sandbox("b-BBBBBB")]), LANES)
    assert [r.flag for r in rows] == [None, None]


def test_spinner_line_leads_and_more_hint_trails(cfg):
    out = listing([sandbox("a-AAAAAA", "stopped")], lead="- Fetching sandboxes...\n", tail="More results available. Run again with --cursor abc123\n")
    rows = run("sandboxes", out, cfg)
    assert [r.cells["name"] for r in rows] == ["a-AAAAAA"]
    assert "more on the next page" in lines_of("sandboxes", rows)[0]
    plain = run("sandboxes", listing([sandbox("a-AAAAAA", "stopped")]), cfg)
    assert "more on the next page" not in lines_of("sandboxes", plain)[0]
    ansi = run("sandboxes", "\x1b[2K\x1b[1G- Fetching sandboxes...\n" + listing([sandbox("a-AAAAAA", "stopped")]), cfg)
    assert len(ansi) == 1


def test_empty_listing_and_garbage(cfg):
    assert run("sandboxes", "", cfg) == [] and run("sandboxes", "> No sandboxes found\n", cfg) == []
    assert len(lines_of("sandboxes", [])) == 2
    with pytest.raises(ValueError):
        run("sandboxes", "Error: something else entirely\n", cfg)


def test_render_one_line_per_row_under_the_header(cfg):
    rows = run("sandboxes", recorded("sandbox_list.txt"), cfg)
    lines = lines_of("sandboxes", rows)
    assert len(lines) == 2 + len(rows)
    assert lines[1].split()[:3] == ["NAME", "STATUS", "JOB"]
    assert lines[2].lstrip("! ").startswith(RUNNING) and lines[2].startswith("!")
    assert lines[3].startswith("  " + STOPPED)


def test_render_marks_flags_in_their_color():
    rows = run("sandboxes", listing([sandbox("a-AAAAAA"), sandbox("b-BBBBBB"), sandbox("c-CCCCCC")]), LANES)
    split = SOURCES["sandboxes"].render(rows, {}, Context(), 120).split("\n")
    assert split[0].plain.endswith("live 3 of 2 on lane adapter") and any(str(s.style) == "#f38ba8" for s in split[0].spans)
    assert all(line.plain.startswith("! ") and str(line.spans[0].style) == "#f38ba8" for line in split[2:])


RUNNING_LOG = recorded("sandbox_read_syn-running-otter-AAAAAA.txt")


def test_runlog_rows_are_the_raw_lines(cfg):
    rows = run("runlog", RUNNING_LOG, cfg, Context(sandbox=RUNNING))
    assert [r.cells["line"] for r in rows] == RUNNING_LOG.splitlines() and len(rows) == 4
    assert all(r.key is None and r.flag is None for r in rows) and rows[-1].raw["sandbox"] == RUNNING


def test_runlog_render_has_one_header_line_and_highlights_task_lines(cfg):
    ctx = Context(sandbox=RUNNING)
    rows = run("runlog", RUNNING_LOG, cfg, ctx)
    rendered = SOURCES["runlog"].render(rows, {}, ctx, 120)
    lines = rendered.plain.split("\n")
    assert len(lines) == 1 + len(rows) and lines[0].startswith("/vercel/sandbox/start.log") and RUNNING in lines[0]
    assert lines[1] == rows[0].cells["line"] and lines[4].startswith("task #msg_syn-klaviyo-build_1: ")
    split = rendered.split("\n")
    assert [str(s.style) for s in split[4].spans if s.start == 0] == ["bold #89b4fa"]
    assert all("#89b4fa" not in str(s.style) for s in split[2].spans)


def test_runlog_settle_and_could_not_lines_are_colored(cfg):
    log = "task #t_1: anthropic/claude-opus-5.5 on factory/build/x, at most 60s, $5, 10 turns\ntask #t_1: complete: opened a pull request\n"
    log += "task #t_1: block: needs input\ntask #t_1: fail: install failed: boom\nrun.sh: could not mention the owner on #t_1\nplain line\n"
    ctx = Context(sandbox=RUNNING)
    rows = run("runlog", log, cfg, ctx)
    split = SOURCES["runlog"].render(rows, {}, ctx, 120).split("\n")[1:]
    styles = [{str(s.style) for s in line.spans} for line in split]
    assert styles[0] == {"bold #89b4fa"} and styles[1] == {"bold #a6e3a1"} and styles[2] == {"bold #fab387"}
    assert styles[3] == {"bold #f38ba8"} and styles[4] == {"#f38ba8"} and styles[5] == {"#cdd6f4"}


def test_runlog_control_characters_do_not_split_or_break_cells(cfg):
    rows = run("runlog", "\x1b[32mok\x1b[0m\tgreen\n[red]not markup[/red]\n\n\n", cfg, Context(sandbox=RUNNING))
    assert [r.cells["line"] for r in rows] == ["ok  green", "[red]not markup[/red]"]
    assert len(lines_of("runlog", rows, Context(sandbox=RUNNING))) == 1 + len(rows)


def test_runlog_never_warns_on_a_quiet_log_and_shows_time_left(cfg):
    ctx = Context(sandbox=RUNNING)
    first = run("runlog", RUNNING_LOG, cfg, ctx, _now=1_000_000.0, _prev=[], _left=24)
    later = run("runlog", RUNNING_LOG, cfg, ctx, _now=1_000_000.0 + 40 * 60, _prev=first, _left=8)
    assert all(r.flag is None for r in first + later)
    assert "24m left" in lines_of("runlog", first, ctx)[0] and "8m left" in lines_of("runlog", later, ctx)[0]
    assert "left" not in lines_of("runlog", run("runlog", RUNNING_LOG, cfg, ctx), ctx)[0]


async def test_runlog_gate_hands_the_time_left_to_the_pane(fake, cfg):
    feed = Feed(SOURCES["runlog"], {}, Runner(), cfg)
    await feed.refresh(Context(sandbox=RUNNING), force=True)
    assert feed.error is None and feed.rows[-1].raw["left_min"] == 8
    assert "8m left" in lines_of("runlog", feed.rows, Context(sandbox=RUNNING))[0]


def test_runlog_empty_log_is_no_rows(cfg):
    rows = run("runlog", "\n\n", cfg, Context(sandbox=RUNNING))
    assert rows == [] and len(lines_of("runlog", rows, Context(sandbox=RUNNING))) == 1


@pytest.mark.parametrize("code", [2, 124, 127])
def test_runlog_other_failures_stay_errors(code):
    assert SOURCES["runlog"].on_fail("timed out", code, Context(sandbox=RUNNING), {}) is None


async def test_runlog_through_the_fake_cli_reads_a_running_sandbox(fake, cfg):
    feed = Feed(SOURCES["runlog"], {}, Runner(), cfg)
    assert await feed.refresh(Context()) and feed.waiting == "pick a sandbox" and feed.rows == []
    await feed.refresh(Context(sandbox=RUNNING))
    assert feed.error is None and feed.waiting is None
    assert fake.argvs() == [
        ["vercel", "sandbox", "list", "--all", "--tag", "app=factory", "--project", "factory", "--scope", "acme"],
        ["vercel", "sandbox", "read", RUNNING, "/vercel/sandbox/start.log", "--project", "factory", "--scope", "acme"],
    ]
    assert [r.cells["line"] for r in feed.rows] == RUNNING_LOG.splitlines()
    assert len(lines_of("runlog", feed.rows, Context(sandbox=RUNNING))) == 1 + len(feed.rows)


async def test_runlog_through_the_fake_cli_shows_a_stopped_sandbox_as_ended(fake, cfg):
    feed = Feed(SOURCES["runlog"], {}, Runner(), cfg)
    await feed.refresh(Context(sandbox=STOPPED))
    assert feed.error is None and feed.stale() is None and feed.good_at is not None
    assert [r.cells["line"] for r in feed.rows] == [ENDED]


async def test_sandboxes_through_the_fake_cli(fake, cfg):
    feed = Feed(SOURCES["sandboxes"], {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error is None and len(feed.rows) == 21 and feed.rows[0].cells["name"] == RUNNING
    assert fake.argvs() == [["vercel", "sandbox", "list", "--all", "--tag", "app=factory", "--project", "factory", "--scope", "acme"]]


NESTED = {"name": "x", "tags": {"job": "adapter-build", "lane": "adapter"}, "items": [1, {"a": True}], "gone": None, "none": {}, "multi": "a\nb", "ratio": 1.5}


def test_raw_flattens_to_one_row_per_leaf(cfg):
    rows = run("raw", "", cfg, Context(), _raw=NESTED)
    assert [(r.cells["field"], r.cells["value"]) for r in rows] == [
        ("name", "x"),
        ("tags.job", "adapter-build"),
        ("tags.lane", "adapter"),
        ("items[0]", "1"),
        ("items[1].a", "true"),
        ("gone", "null"),
        ("none", "{}"),
        ("multi", "a b"),
        ("ratio", "1.5"),
    ]
    assert all(r.key is None and r.flag is None and r.url is None for r in rows)
    assert [(r.cells["field"], r.cells["value"]) for r in run("raw", "", cfg, Context(), _raw=[{"a": 1}, 2])] == [("[0].a", "1"), ("[1]", "2")]
    assert [(r.cells["field"], r.cells["value"]) for r in run("raw", "", cfg, Context(), _raw=7)] == [("value", "7")]
    assert [(r.cells["field"], r.cells["value"]) for r in run("raw", "", cfg, Context(), _raw=0)] == [("value", "0")]


def test_raw_of_a_sandbox_row_lists_every_column_and_tag(cfg):
    row = by_name(run("sandboxes", recorded("sandbox_list.txt"), cfg))[RUNNING]
    fields = {r.cells["field"]: r.cells["value"] for r in run("raw", "", cfg, Context(), _raw=row.raw)}
    assert fields["tags.job"] == "adapter-build" and fields["tags.task"] == "msg_syn-klaviyo-build_1" and fields["network"] == "3.1 MiB / 161 MiB"
    assert {"name", "status", "created", "region", "memory", "vcpus", "image", "timeout", "snapshot", "mounts", "cpu"} <= set(fields)


def test_raw_render_is_one_header_plus_one_line_per_row(cfg):
    rows = run("raw", "", cfg, Context(), _raw=NESTED)
    lines = lines_of("raw", rows)
    assert len(lines) == 1 + len(rows) and lines[0].split() == ["FIELD", "VALUE"]
    assert lines[2].split() == ["tags.job", "adapter-build"]


@pytest.mark.parametrize("empty", [None, {}, [], ""])
def test_raw_without_a_row_says_to_move_the_cursor(cfg, empty):
    assert run("raw", "", cfg, Context(), _raw=empty) == []
    assert run("raw", "", cfg, Context()) == []
    lines = lines_of("raw", [])
    assert len(lines) == 1 and "move the cursor in another pane" in lines[0]


async def test_raw_runs_no_command(fake, cfg):
    feed = Feed(SOURCES["raw"], {"_raw": {"a": 1}}, Runner(), cfg)
    await feed.refresh(Context())
    assert fake.entries() == [] and [(r.cells["field"], r.cells["value"]) for r in feed.rows] == [("a", "1")]


def test_running_sandbox_without_start_log():
    rows = SOURCES["runlog"].on_fail("File not found: /vercel/sandbox/start.log in sandbox x.\nhint: ...", 1, Context(sandbox="x"), {})
    assert rows[0].cells["line"].startswith("no start.log in this sandbox") and rows[0].raw["ended"] is False


def reads(fake):
    return [a for a in fake.argvs() if a[:3] == ["vercel", "sandbox", "read"]]


def lists(fake):
    return [a for a in fake.argvs() if a[:3] == ["vercel", "sandbox", "list"]]


def test_fake_vercel_refuses_a_read_of_a_sandbox_the_list_does_not_show_running(fake):
    for name in (STOPPED, "never-listed-AAAAAA"):
        done = subprocess.run(["vercel", "sandbox", "read", name, "/vercel/sandbox/start.log"], capture_output=True, text=True, check=False)
        assert done.returncode == 2 and "would start a new session" in done.stderr


@pytest.mark.parametrize("name", [STOPPED, "never-listed-AAAAAA"])
async def test_runlog_never_reads_a_stopped_or_unlisted_sandbox(fake, cfg, name):
    feed = Feed(SOURCES["runlog"], {}, Runner(), cfg)
    await feed.refresh(Context(sandbox=name), force=True)
    assert feed.error is None and [r.cells["line"] for r in feed.rows] == [ENDED]
    assert feed.rows[0].raw["ended"] is True and feed.rows[0].flag is None
    assert reads(fake) == [] and len(lists(fake)) == 1


async def test_runlog_on_a_pending_sandbox_says_starting_and_reads_nothing(fake, cfg, tmp_path, monkeypatch):
    over = tmp_path / "over"
    over.mkdir()
    (over / "sandbox_list.txt").write_text(listing([sandbox("pending-otter-AAAAAA", status="pending")]))
    monkeypatch.setenv("FSUP_FAKE_OVERRIDE", str(over))
    feed = Feed(SOURCES["runlog"], {}, Runner(), cfg)
    await feed.refresh(Context(sandbox="pending-otter-AAAAAA"), force=True)
    assert [r.cells["line"] for r in feed.rows] == [STARTING] == ["starting: no log yet"]
    assert reads(fake) == []


async def test_runlog_with_a_failed_list_reads_nothing_and_says_why(fake, cfg, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "sandbox list")
    feed = Feed(SOURCES["runlog"], {}, Runner(), cfg)
    await feed.refresh(Context(sandbox=RUNNING), force=True)
    assert feed.rows == [] and reads(fake) == []
    assert "log not read" in feed.error and "failing on purpose" in feed.error


async def test_runlog_with_an_unreadable_list_reads_nothing(fake, cfg, tmp_path, monkeypatch):
    over = tmp_path / "over"
    over.mkdir()
    (over / "sandbox_list.txt").write_text("something else entirely\n")
    monkeypatch.setenv("FSUP_FAKE_OVERRIDE", str(over))
    feed = Feed(SOURCES["runlog"], {}, Runner(), cfg)
    await feed.refresh(Context(sandbox=RUNNING), force=True)
    assert feed.rows == [] and reads(fake) == [] and "log not read" in feed.error


async def test_runlog_lists_then_reads_a_running_sandbox_and_shares_the_list_read(fake, cfg):
    runner = Runner()
    boxes = Feed(SOURCES["sandboxes"], {}, runner, cfg)
    log = Feed(SOURCES["runlog"], {}, runner, cfg)
    await boxes.refresh(Context())
    await log.refresh(Context(sandbox=RUNNING))
    assert [a[:3] for a in fake.argvs()] == [["vercel", "sandbox", "list"], ["vercel", "sandbox", "read"]]
    assert [r.cells["line"] for r in log.rows] == RUNNING_LOG.splitlines()


async def test_runlog_running_sandbox_without_start_log_and_other_failures(fake, cfg, tmp_path, monkeypatch):
    over = tmp_path / "over"
    over.mkdir()
    (over / "sandbox_list.txt").write_text(listing([sandbox("fresh-otter-AAAAAA")]))
    monkeypatch.setenv("FSUP_FAKE_OVERRIDE", str(over))
    feed = Feed(SOURCES["runlog"], {}, Runner(), cfg)
    await feed.refresh(Context(sandbox="fresh-otter-AAAAAA"), force=True)
    assert feed.error is None and feed.rows[0].cells["line"] == NO_LOG and feed.rows[0].raw["ended"] is False
    assert SOURCES["runlog"].on_fail(f"Error: sandbox {STOPPED} is not running", 1, Context(sandbox=STOPPED), {}) is None


JOBS = Config(
    factory=dict(FACTORY),
    limits={"job": {"adapter-build": {"minutes": 90}, "adapter-plan": {"minutes": 40}}, "lane": {"adapter": {"live_runs": 4}}},
)


@pytest.mark.parametrize(
    "created, job, status, gone",
    [
        ("3 hours ago", "adapter-build", "running", True),
        ("2 hours ago", "adapter-plan", "running", True),
        ("1 hour ago", "adapter-build", "running", False),
        ("100 minutes ago", "adapter-plan", "running", True),
        ("50 minutes ago", "adapter-plan", "running", False),
        ("106 minutes ago", "adapter-build", "running", True),
        ("100 minutes ago", "adapter-build", "running", False),
        ("100 minutes ago", "no-such-job", "running", False),
        ("3 hours ago", "adapter-build", "stopped", False),
        ("3 hours ago", "adapter-build", "pending", False),
    ],
)
def test_untended_rule(created, job, status, gone):
    assert untended(status, created, job, JOBS.limits) is gone


def test_a_running_sandbox_nobody_tends_is_flagged_and_out_of_the_lane_count():
    rows = by_name(run("sandboxes", recorded("sandbox_list_resumed.txt"), JOBS))
    box = rows["copper-allied-kingfisher-7LPoMQ"]
    assert box.cells["status"] == "running" and box.flag == "bad" and box.raw["untended"] is True and box.raw["lane_live"] == 0
    lines = "\n".join(lines_of("sandboxes", list(rows.values())))
    assert "past its job's time: nobody tends it" in lines and "live 1" not in lines.split("\n")[0]
    from fsup.status import counts  # pylint: disable=import-outside-toplevel

    boxes = [{"status": "running", "created": "3 hours ago", "tags": {"lane": "adapter", "job": "adapter-build"}}]
    assert counts(boxes, [], JOBS.limits)["live"]["adapter"] == 0
