import asyncio
import json
import os
import re
import time
from collections import deque
from dataclasses import dataclass

from fsup.model import Context
from fsup.sources.base import Source, argvs, fill_opts, pin

TIMEOUT = 45.0
PAGES = 10
# vercel prints a self-closing hint tag before its error when it detects an agent session
HINT_TAG = re.compile(r"^<[\w-]+(\s[^>]*)?/>$")
STREAM_KEEP = 500


@dataclass
class Result:
    stdout: str
    stderr: str
    code: int
    at: float


# a stale VERCEL_TOKEN beats the CLI login; BOARD_PROFILE makes vercel board write as that agent profile
DROPPED_ENV = ("VERCEL_TOKEN", "BOARD_PROFILE")


def child_env() -> dict:
    return {k: v for k, v in os.environ.items() if k not in DROPPED_ENV}


def child_io() -> dict:
    # own session and no stdin: a child CLI can never read or change the terminal's modes, before or after fsup exits
    return {"stdin": asyncio.subprocess.DEVNULL, "start_new_session": True, "env": child_env()}


def said(line: str) -> str:
    # a --json command that fails prints its error as one JSON object, far too long for a title: keep what it says
    if line.startswith("{"):
        try:
            return str(json.loads(line).get("message") or line)
        except (ValueError, AttributeError):
            pass
    return line


def first_line(text: str) -> str:
    return said(next((line.strip() for line in text.splitlines() if line.strip() and not HINT_TAG.match(line.strip())), ""))


def age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h {seconds % 3600 // 60}m"


def joined(results: list) -> Result:
    failed = next((r for r in results if r.code), None)
    if failed:
        return failed
    return Result("\n".join(r.stdout for r in results), results[-1].stderr, 0, min(r.at for r in results))


class Stream:
    def __init__(self, argv: list, backoff: float = 2.0, cap: float = 60.0):
        self.argv = list(argv)
        self.backoff, self.cap = backoff, cap
        self.lines: deque = deque(maxlen=STREAM_KEEP)
        self.version = 0
        self.cursor: str | None = None
        self.error: str | None = None
        self.starts = 0
        self.users = 0
        self.proc = None
        self.task: asyncio.Task | None = None

    def argv_now(self) -> list:
        if not self.cursor:
            return self.argv
        argv = list(self.argv)
        if "--last" in argv:
            i = argv.index("--last")
            del argv[i : i + 2]
        return argv + ["--after", self.cursor]

    def start(self) -> None:
        if not self.task:
            self.task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            if self.proc and self.proc.returncode is None:
                self.proc.kill()
            try:
                await self.task
            except (asyncio.CancelledError, ProcessLookupError):
                pass
            self.task = None

    def take(self, line: str) -> None:
        self.lines.append(line)
        self.version += 1
        try:
            cursor = json.loads(line).get("cursor")
        except (ValueError, AttributeError):
            cursor = None
        if cursor:
            self.cursor = cursor

    async def run(self) -> None:
        delay = self.backoff
        while True:
            self.starts += 1
            got = False
            try:
                self.proc = await asyncio.create_subprocess_exec(*self.argv_now(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **child_io())
            except OSError as e:
                self.error = f"{self.argv[0]}: {e.strerror or e}"
            else:
                err = asyncio.create_task(self.proc.stderr.read())
                async for raw in self.proc.stdout:
                    line = raw.decode(errors="replace").rstrip("\n")
                    if line.strip():
                        got = True
                        self.error = None
                        self.take(line)
                code = await self.proc.wait()
                text = (await err).decode(errors="replace")
                if code:
                    self.error = first_line(text) or f"exit {code}"
            if got:
                delay = self.backoff
            await asyncio.sleep(delay)
            delay = min(delay * 2, self.cap)


class Runner:
    def __init__(self, timeout: float = TIMEOUT, backoff: float = 2.0):
        self.timeout = timeout
        self.backoff = backoff
        self.cache: dict = {}
        self.inflight: dict = {}
        self.streams: dict = {}
        self.spawned = 0

    async def run(self, argv: list, max_age: float = 0.0) -> Result:
        key = tuple(argv)
        hit = self.cache.get(key)
        if hit and time.time() - hit.at <= max_age:
            return hit
        task = self.inflight.get(key)
        if not task:
            task = asyncio.create_task(self.spawn(argv))
            self.inflight[key] = task
            task.add_done_callback(lambda _t: self.inflight.pop(key, None))
        result = await asyncio.shield(task)
        self.cache[key] = result
        return result

    async def run_paged(self, argv: list, max_age: float, next_page, pages: int = PAGES) -> tuple:
        cur, results = argv, [await self.run(argv, max_age)]
        while results[-1].code == 0:
            nxt = next_page(cur, results[-1].stdout)
            if not nxt:
                break
            if len(results) >= pages:
                return joined(results), True
            cur = nxt
            results.append(await self.run(cur, max_age))
        return joined(results), False

    async def spawn(self, argv: list) -> Result:
        self.spawned += 1
        try:
            proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **child_io())
        except OSError as e:
            return Result("", f"{argv[0]}: {e.strerror or e}", 127, time.time())
        try:
            out, err = await asyncio.wait_for(proc.communicate(), self.timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return Result("", f"timed out after {self.timeout:g}s", 124, time.time())
        return Result(out.decode(errors="replace"), err.decode(errors="replace"), proc.returncode, time.time())

    def acquire(self, argv: list) -> Stream:
        key = tuple(argv)
        stream = self.streams.get(key)
        if not stream:
            stream = self.streams[key] = Stream(argv, backoff=self.backoff)
        stream.users += 1
        stream.start()
        return stream

    async def release(self, stream: Stream) -> None:
        stream.users -= 1
        if stream.users <= 0:
            self.streams.pop(tuple(stream.argv), None)
            await stream.stop()

    async def close(self) -> None:
        for stream in list(self.streams.values()):
            await stream.stop()
        self.streams.clear()


class Feed:
    def __init__(self, source: Source, opts: dict, runner: Runner, config):
        self.source, self.opts, self.runner, self.config = source, opts, runner, config
        self.source = pin(source, self.options)
        self.rows: list = []
        self.argvs: list = []
        self.waiting: str | None = None
        self.error: str | None = None
        self.good_at: float | None = None
        self.streams: list = []
        self.seen = -1
        self.capped = False

    @property
    def options(self) -> dict:
        return {**self.config.source.get(self.source.name, {}), **self.opts}

    @property
    def every(self) -> float | None:
        every = self.options.get("every") or self.source.every
        return float(every) if every else None

    async def refresh(self, ctx: Context, force: bool = False) -> bool:
        got = argvs(self.source, self.options, ctx, self.config.factory)
        if isinstance(got, str):
            changed = self.waiting != got or bool(self.rows)
            await self.drop_streams()
            self.waiting, self.rows, self.argvs, self.error = got, [], [], None
            return changed
        self.waiting = None
        opts = {**fill_opts(self.options, ctx, self.config.factory), "_prev": self.rows, "_streams": list(self.runner.streams.values())}
        if self.source.gate:
            verdict = await self.source.gate(self.runner, ctx, self.config)
            if isinstance(verdict, dict):
                opts.update(verdict)
            elif verdict is not None:
                self.argvs = got
                if isinstance(verdict, str):
                    self.error = verdict
                    return True
                return self.take(verdict, time.time())
        if self.source.stream:
            return await self.refresh_stream(got, ctx, opts)
        self.argvs = got
        max_age = 0.0 if force else (self.every or 0.0) * 0.9

        async def read(argv: list) -> tuple:
            if self.source.pages:
                return await self.runner.run_paged(argv, max_age, self.source.pages)
            return await self.runner.run(argv, max_age), False

        pairs = await asyncio.gather(*(read(a) for a in got))
        results = [r for r, _ in pairs]
        self.capped = any(c for _, c in pairs)
        failed = next((r for r in results if r.code not in self.source.ok_codes), None)
        if failed and self.source.on_fail:
            rows = self.source.on_fail(failed.stderr, failed.code, ctx, opts)
            if rows is not None:
                return self.take(rows, failed.at)
        if failed:
            self.error = first_line(failed.stderr) or f"exit {failed.code}"
            return True
        return self.parse([r.stdout for r in results], ctx, opts, min((r.at for r in results), default=time.time()))

    async def refresh_stream(self, got: list, ctx: Context, opts: dict) -> bool:
        if got != self.argvs:
            await self.drop_streams()
            self.argvs = got
            self.streams = [self.runner.acquire(a) for a in got]
            self.seen = -1
        version = sum(s.version for s in self.streams)
        errors = [s.error for s in self.streams if s.error]
        self.error = errors[0] if errors else None
        if version == self.seen:
            return bool(errors)
        self.seen = version
        return self.parse(["\n".join(s.lines) for s in self.streams], ctx, opts, time.time())

    def parse(self, outputs: list, ctx: Context, opts: dict, at: float) -> bool:
        try:
            rows = self.source.parse(outputs, ctx, opts, self.config)
        except Exception as e:  # pylint: disable=broad-exception-caught
            self.error = f"parse: {e}"
            return True
        return self.take(rows, at)

    def take(self, rows: list, at: float) -> bool:
        self.rows, self.error, self.good_at = rows, None, at
        return True

    async def drop_streams(self) -> None:
        for stream in self.streams:
            await self.runner.release(stream)
        self.streams = []

    def stale(self, now: float | None = None) -> str | None:
        if not self.error:
            return None
        if self.good_at is None:
            return f"failed: {self.error}"
        return f"stale {age((now or time.time()) - self.good_at)}: {self.error}"
