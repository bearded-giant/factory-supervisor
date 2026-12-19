import asyncio
import json
import time

from fsup.actions import call
from fsup.model import Context, Row
from fsup.runner import Feed, Runner, Stream, age, first_line, said
from fsup.sources.base import BOARD, Source, argvs, checks_summary, greptile

TAIL = ["vercel", "board", "tail", "storefront/work", "--last", "5", "--json", "--name", "factory", "--scope", "acme"]


def channels_source(**kw):
    def parse(outputs, ctx, opts, config):
        return [Row(cells={"path": c["path"]}) for out in outputs for c in json.loads(out)["channels"]]

    return Source(name="t", what="test", commands=[["vercel", "board", "channels", "--json", *BOARD]], every=15, parse=parse, render=None, **kw)


async def test_same_argv_runs_once(fake):
    runner = Runner()
    argv = ["vercel", "board", "channels", "--json"]
    a, b = await asyncio.gather(runner.run(argv), runner.run(argv))
    assert a is b and runner.spawned == 1 and len(fake.entries()) == 1
    await runner.run(argv, max_age=60)
    assert runner.spawned == 1
    await runner.run(argv, max_age=0)
    assert runner.spawned == 2


async def test_timeout_kills_child():
    started = time.time()
    result = await Runner(timeout=0.2).run(["sleep", "5"])
    assert result.code == 124 and "timed out" in result.stderr and time.time() - started < 3


async def test_missing_binary():
    result = await Runner().run(["fsup-no-such-binary"])
    assert result.code == 127


async def test_vercel_token_never_reaches_child(fake, monkeypatch):
    monkeypatch.setenv("VERCEL_TOKEN", "stale")
    await Runner().run(["vercel", "whoami"])
    assert fake.entries()[0]["vercel_token"] is None


async def test_board_profile_never_reaches_child(fake, monkeypatch):
    # vercel board writes as an agent profile when BOARD_PROFILE is set; fsup acts as the person at the keyboard
    monkeypatch.setenv("BOARD_PROFILE", "builder-1")
    await Runner().run(["vercel", "whoami"])
    assert fake.entries()[0]["board_profile"] is None


def test_channel_expands_and_context_waits(cfg):
    src = Source(name="t", what="", commands=[["vercel", "board", "tasks", "{channel}", "--label", "{label}", *BOARD]], every=1, parse=None, render=None)
    got = argvs(src, {"label": "piece=x"}, Context(), cfg.factory)
    assert [a[3] for a in got] == ["storefront/work", "factory/proof"] and got[0][-4:] == ["--name", "factory", "--scope", "acme"]
    assert argvs(src, {"label": "piece={piece}"}, Context(), cfg.factory) == "pick a piece"
    assert argvs(src, {"label": "piece={piece}"}, Context(piece="omnisend"), cfg.factory)[0][5] == "piece=omnisend"


async def test_failure_keeps_last_rows(fake, cfg, monkeypatch):
    feed = Feed(channels_source(), {}, Runner(), cfg)
    await feed.refresh(Context())
    assert len(feed.rows) == 5 and feed.error is None and feed.stale() is None
    monkeypatch.setenv("FSUP_FAKE_FAIL", "channels")
    await feed.refresh(Context(), force=True)
    assert len(feed.rows) == 5
    assert feed.error == "fake: failing on purpose: channels"
    assert feed.stale().startswith("stale 0s: fake: failing")


def broken(*_args):
    raise ValueError("drift")


async def test_parse_error_keeps_rows(fake, cfg):
    feed = Feed(channels_source(), {}, Runner(), cfg)
    await feed.refresh(Context())
    feed.source.parse = broken
    await feed.refresh(Context(), force=True)
    assert len(feed.rows) == 5 and feed.error.startswith("parse:")


async def test_on_fail_turns_exit_into_rows(fake, cfg, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "gone")
    src = Source(
        name="t",
        what="",
        commands=[["vercel", "sandbox", "read", "{sandbox}", "/vercel/sandbox/start.log"]],
        every=10,
        parse=lambda *a: [],
        render=None,
        on_fail=lambda err, code, ctx, opts: [Row(cells={"line": "run ended"})] if code == 1 else None,
    )
    feed = Feed(src, {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.waiting == "pick a sandbox"
    await feed.refresh(Context(sandbox="gone"))
    assert feed.error is None and feed.rows[0].cells["line"] == "run ended"


async def test_prev_rows_reach_parse(fake, cfg):
    seen = []
    src = channels_source()
    inner = src.parse
    src.parse = lambda outputs, ctx, opts, config: seen.append(len(opts["_prev"])) or inner(outputs, ctx, opts, config)
    feed = Feed(src, {}, Runner(), cfg)
    await feed.refresh(Context())
    await feed.refresh(Context(), force=True)
    assert seen == [0, 5]


async def test_stream_restarts_after_cursor(fake):
    runner = Runner(backoff=0.05)
    stream = runner.acquire(TAIL)
    for _ in range(100):
        if stream.starts >= 2 and len(fake.entries()) >= 2:
            break
        await asyncio.sleep(0.05)
    await runner.release(stream)
    first, second = fake.argvs()[:2]
    assert first == TAIL
    assert "--last" not in second and second[-2:] == ["--after", stream.cursor]
    assert len(stream.lines) == 5 and stream.cursor == json.loads(stream.lines[-1])["cursor"]
    assert not runner.streams and stream.task is None


async def test_shared_stream_refcount(fake):
    runner = Runner(backoff=10)
    a, b = runner.acquire(TAIL), runner.acquire(TAIL)
    assert a is b and a.users == 2
    await runner.release(a)
    assert runner.streams
    await runner.release(b)
    assert not runner.streams


def test_age():
    assert (age(5), age(125), age(7300)) == ("5s", "2m", "2h 1m")


async def test_ok_codes_parse_stdout_and_source_options(fake, cfg, monkeypatch):
    monkeypatch.setenv("FSUP_FAKE_FAIL", "channels")
    feed = Feed(channels_source(ok_codes=(0, 1)), {}, Runner(), cfg)
    await feed.refresh(Context())
    assert feed.error and feed.error.startswith("parse:")
    cfg.source = {"t": {"every": 5}}
    assert Feed(channels_source(), {}, Runner(), cfg).every == 5.0
    assert Feed(channels_source(), {"every": 7}, Runner(), cfg).every == 7.0


def test_repo_owner_and_name(cfg):
    src = Source(
        name="t",
        what="",
        commands=[["gh", "api", "graphql", "-F", "owner={repo_owner}", "-F", "name={repo_name}", "-f", "query=query {{ x }}"]],
        every=1,
        parse=None,
        render=None,
    )
    assert argvs(src, {}, Context(), cfg.factory)[0][4:] == ["owner=acme", "-F", "name=storefront", "-f", "query=query { x }"]


def test_score_and_checks():
    comments = [
        {"author": {"login": "greptile-apps"}, "body": "<!-- greptile_summary --><!-- greptile_confidence_score:4 -->"},
        {"author": {"login": "x"}, "body": "greptile_confidence_score:1"},
    ]
    assert greptile(comments) == (4, None) and greptile([]) == (None, None)
    rollup = [
        {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"},
        {"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "FAILURE"},
        {"__typename": "CheckRun", "status": "IN_PROGRESS", "conclusion": ""},
        {"__typename": "StatusContext", "state": "PENDING", "context": "ci/x"},
        {"__typename": "StatusContext", "state": "FAILURE", "context": "automerge"},
    ]
    assert checks_summary(rollup) == {"pass": 1, "fail": 1, "pending": 2, "total": 4}


def test_first_line_skips_agent_hint_tags():
    assert first_line('<claude-code-hint v="1" type="plugin" value="x" />\nFile not found: y\n') == "File not found: y"
    assert first_line("\n  plain error\n") == "plain error"


NO_TTY = ["python3", "-c", "import os; print(os.getsid(0) == os.getpid(), os.path.samestat(os.fstat(0), os.stat(os.devnull)))"]


async def test_read_and_stream_children_get_no_terminal():
    assert (await Runner().spawn(NO_TTY)).stdout.split() == ["True", "True"]
    stream = Stream(NO_TTY)
    stream.start()
    for _ in range(100):
        if stream.lines:
            break
        await asyncio.sleep(0.05)
    await stream.stop()
    assert list(stream.lines)[0].split() == ["True", "True"]


async def test_action_children_get_no_terminal():
    code, lines, _ = await call(NO_TTY)
    assert code == 0 and lines[0].split() == ["True", "True"]


BOARD_ERROR = json.dumps(
    {
        "status": "error",
        "reason": "message_not_found",
        "message": "Couldn't find message #msg_1.",
        "data": {"error": {"code": "message_not_found", "status": 404}},
        "feedback": {"message": "Please send one brief feedback report about this error."},
    }
)


def test_first_line_reads_the_message_out_of_a_json_error():
    assert first_line(BOARD_ERROR + "\n") == "Couldn't find message #msg_1."
    assert first_line(f'<claude-code-hint v="1" />\n{BOARD_ERROR}\n') == "Couldn't find message #msg_1."
    assert first_line('{"status":"error"}') == '{"status":"error"}' and first_line("{not json") == "{not json"
    assert said("ok") == "ok" and said("") == ""
