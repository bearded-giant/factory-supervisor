import argparse
import asyncio
import json
import os
import shutil
import sys
import time
import tomllib
from pathlib import Path

from fsup import config
from fsup.keys import resolve_keys
from fsup.layout import pane_ids, parse_layout
from fsup.model import CONTEXT_NAMES, Context
from fsup.runner import Feed, Runner
from fsup.sources.base import fill_opts


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="fsup",
        description="Factory supervisor: windows and panes over the factory's own CLIs.",
        epilog="MIT license, copyright (c) 2026 Bearded Giant. https://github.com/bearded-giant/factory-supervisor",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("-w", "--window", help="open on this window")
    ap.add_argument("-p", "--piece", help="open with this piece selected")
    ap.add_argument("--read-only", action="store_true", help="every action off, whatever config.toml says")
    sub = ap.add_subparsers(dest="command", metavar="command")
    sub.add_parser("init", help="write a starter config.toml and windows.toml")
    sub.add_parser("doctor", help="check the CLIs, their logins, the board, the config and the keys")
    sub.add_parser("keys", help="print every action, its keys, and where each came from")
    sub.add_parser("sources", help="list every source with its command and interval")
    pane = sub.add_parser("pane", help="read one source once and print it")
    pane.add_argument("source")
    pane.add_argument("--json", action="store_true", help="print the rows as JSON")
    pane.add_argument("-o", "--opt", action="append", default=[], metavar="KEY=VALUE", help="a pane option: state, label, run, every, process")
    for name in CONTEXT_NAMES:
        pane.add_argument(f"--{name}", help=f"the selected {name}")
    fetch = sub.add_parser("fetch", help="read a JSON URL with a machine token and print the answer")
    fetch.add_argument("url")
    fetch.add_argument("--token-url", required=True, help="where the client credentials grant gets its token")
    fetch.add_argument("--audience", required=True, help="the audience the token is for")
    fetch.add_argument("--client", required=True, help="the client id")
    fetch.add_argument("--keychain", required=True, metavar="SERVICE", help="the macOS Keychain item with the secret, its account the client id")
    # a flow's pane shows the first line of stderr, and argparse starts with its usage
    fetch.error = lambda said: fetch.exit(2, f"fsup fetch: {said}\n")
    shots = sub.add_parser("shots", help="render every default window to SVG on recorded data")
    shots.add_argument("--out", default="shots", help="directory for the SVGs (default: shots)")
    return ap


def main(argv: list | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "init":
        print("\n".join(config.init()))
        return 0
    if args.command is None:
        return run(args)
    if args.command == "shots":
        return shots(args)
    if args.command == "pane":
        return asyncio.run(pane(args))
    if args.command == "fetch":
        return fetch(args)
    if args.command == "sources":
        return sources()
    if args.command == "keys":
        return keys()
    if args.command == "doctor":
        return asyncio.run(doctor())
    sys.exit(f"fsup {args.command}: not built yet")


def keys() -> int:
    path = config.config_dir() / "config.toml"
    try:
        overrides = tomllib.loads(path.read_text()).get("keys", {}) if path.exists() else {}
        bound = resolve_keys(overrides)
    except (tomllib.TOMLDecodeError, ValueError) as e:
        print(f"fsup: {path}: {e}", file=sys.stderr)
        return 1
    print(f"{'ACTION':<20}{'KEYS':<22}FROM")
    for action, keys_of in bound.items():
        print(f"{action:<20}{'  '.join(keys_of) or 'unbound':<22}{'config' if action in overrides else 'default'}")
    return 0


async def doctor() -> int:
    checks = []
    runner = Runner(timeout=30)

    async def cli(name: str, argv: list, ok: str):
        if not shutil.which(argv[0]):
            checks.append((False, name, f"{argv[0]} is not on PATH"))
            return None
        result = await runner.run(argv)
        out = (result.stdout + result.stderr).strip().splitlines()
        checks.append(
            (result.code == 0, name, ok.format(first=out[0].strip() if out else "") if result.code == 0 else (out[-1] if out else f"exit {result.code}"))
        )
        return result if result.code == 0 else None

    path = config.config_dir() / "config.toml"
    try:
        raw = tomllib.loads(path.read_text()) if path.exists() else {}
        resolve_keys(raw.get("keys", {}))
        checks.append((True, "keys", "no key bound twice, every action known"))
    except (tomllib.TOMLDecodeError, ValueError) as e:
        checks.append((False, "keys", str(e)))
    try:
        cfg = config.load()
        checks.append((True, "config", f"{cfg.config_path} and {len(cfg.windows)} windows parse"))
    except config.ConfigError as e:
        cfg = None
        checks.append((False, "config", str(e)))
    await cli("vercel", ["vercel", "whoami"], "logged in as {first}")
    await cli("gh", ["gh", "auth", "status"], "logged in")
    if cfg:
        f = cfg.factory
        got = await cli("board", ["vercel", "board", "channels", "--json", "--name", f["board"], "--scope", f["scope"]], "board answers")
        if got:
            try:
                have = {c.get("path") for c in json.loads(got.stdout).get("channels", [])}
                missing = [c for c in f["channels"] if c not in have]
                checks.append(
                    (
                        not missing,
                        "channels",
                        "every channel in [factory] channels exists" if not missing else f"no channel {missing[0]!r} on board {f['board']}",
                    )
                )
            except (ValueError, AttributeError) as e:
                checks.append((False, "channels", f"cannot read the channel list: {e}"))
        if any(config.pane_opts(w, pid)["source"] == "status" for w in cfg.windows for pid in pane_ids(parse_layout(w["layout"]))):
            checkout = os.path.expanduser(str(cfg.source.get("status", {}).get("checkout") or ""))
            good = bool(checkout) and Path(checkout).is_dir()
            checks.append(
                (good, "status", f"{checkout} holds the plan checkout" if good else f"[source.status] checkout {checkout or '(unset)'} is not a directory")
            )
        from fsup.flows import flow_argv, flow_data  # pylint: disable=import-outside-toplevel
        from fsup.processes import tick_processes  # pylint: disable=import-outside-toplevel
        from fsup.sources.processes import attempt, crons_argv, listed, monitors_argv, owned_by, scope_of  # pylint: disable=import-outside-toplevel

        lists = []
        if cfg.projects:
            reads = await asyncio.gather(*(runner.run(crons_argv(p["vercel"], scope_of(cfg))) for p in cfg.projects))
            lists = [attempt(r, listed, p) for p, r in zip(cfg.projects, reads)]
            bad = [f"{p['name']}: {error}" for p, (_, error) in zip(cfg.projects, lists) if error]
            checks.append((not bad, "projects", "; ".join(bad) or "every [[project]] answers crons list"))
        if cfg.flows:
            ids = {p.id for own in [*owned_by(cfg, lists), tick_processes(cfg.ticks)] for p in own}
            # the projects line says which cron lists failed: a process of one of those may well exist
            unread = tuple(f"{p['name']}/" for p, (_, error) in zip(cfg.projects, lists) if error)
            answers = await asyncio.gather(*(runner.run(flow_argv(flow)) for flow in cfg.flows.values()))
            bad = [
                f"{name}: no cron, agent or tick {flow['process']}"
                for name, flow in cfg.flows.items()
                if flow["process"] not in ids and not flow["process"].startswith(unread)
            ]
            bad += [f"{name}: {error}" for (name, flow), r in zip(cfg.flows.items(), answers) if (error := attempt(r, flow_data, flow)[1])]
            checks.append((not bad, "flows", "; ".join(bad) or "every [flow] names a process and its read answers"))
        if cfg.processes.get("sentry"):
            await cli("sentry", monitors_argv(cfg.processes["sentry"]), "monitor list answers")
        if cfg.actions_on:
            stop = cfg.actions.get("hard_stop") or ""
            usable = bool(stop) and Path(stop).is_file() and os.access(stop, os.X_OK)
            checks.append((usable, "hard_stop", f"{stop} is executable" if usable else f"[actions] hard_stop {stop or '(empty)'} is not an executable file"))
            have = bool(shutil.which("node"))
            checks.append((have, "node", "node is on PATH" if have else "node is not on PATH; the hard stop script needs it"))
        else:
            checks.append((True, "actions", "off; [actions] enabled = true turns them on"))
    await runner.close()
    for good, name, what in checks:
        print(f"{'ok  ' if good else 'FAIL'}  {name:<10}{what}")
    return 0 if all(good for good, _, _ in checks) else 1


def every_text(src) -> str:
    if src.stream:
        return "live"
    if not src.every:
        return "follows" if src.follows else "on change"
    return f"{int(src.every)}s" if src.every < 60 else f"{int(src.every) // 60}m"


def sources() -> int:
    from fsup.sources import registry  # pylint: disable=import-outside-toplevel

    reg = registry()
    print(f"{'SOURCE':<11}{'EVERY':<11}{'WHAT':<56}COMMAND")
    for name in config.SOURCE_NAMES:
        src = reg[name]
        cmds = src.templates({"run": "<run>"}) or [["-"]]
        for n, argv in enumerate(cmds):
            lead = f"{name:<11}{every_text(src):<11}{src.what[:54]:<56}" if n == 0 else " " * 78
            print(lead + " ".join(argv))
    return 0


async def read_once(feed: Feed, ctx: Context, quiet: float = 2.0, limit: float = 15.0) -> Feed:
    await feed.refresh(ctx, force=True)
    if feed.source.stream and feed.streams:
        start = still = time.time()
        last = -1
        while time.time() - start < limit:
            await asyncio.sleep(0.1)
            version = sum(s.version for s in feed.streams)
            if version != last:
                last, still = version, time.time()
            elif time.time() - still >= (quiet if version else quiet * 3):
                break
        await feed.refresh(ctx)
    return feed


async def pane(args) -> int:
    from fsup.sources import registry  # pylint: disable=import-outside-toplevel

    try:
        cfg = config.load()
    except config.ConfigError as e:
        print(f"fsup: {e}", file=sys.stderr)
        return 1
    reg = registry()
    if args.source not in reg:
        print(f"fsup: no source named {args.source!r}; fsup sources lists them", file=sys.stderr)
        return 1
    opts = dict(kv.split("=", 1) for kv in args.opt if "=" in kv)
    ctx = Context(**{n: getattr(args, n) for n in CONTEXT_NAMES})
    runner = Runner()
    feed = await read_once(Feed(reg[args.source], opts, runner, cfg), ctx)
    await runner.close()
    if args.json:
        print(json.dumps([r.to_json() for r in feed.rows], indent=2, default=str))
    else:
        text = feed.source.render(feed.rows, {**fill_opts(feed.options, ctx, cfg.factory), "_prev": feed.rows}, ctx, shutil.get_terminal_size().columns)
        if sys.stdout.isatty():
            from rich.console import Console  # pylint: disable=import-outside-toplevel

            Console().print(text, soft_wrap=True)
        else:
            print(text.plain)
    if feed.waiting:
        print(f"fsup: {feed.waiting} (--{feed.waiting.split()[-1]} NAME)", file=sys.stderr)
    if feed.error:
        print(f"fsup: {args.source}: {feed.error}", file=sys.stderr)
        return 1
    return 0


def fetch(args) -> int:
    from fsup.fetch import FetchError, get  # pylint: disable=import-outside-toplevel

    try:
        body = get(args.url, args.token_url, args.audience, args.client, args.keychain)
    except FetchError as e:
        print(e, file=sys.stderr)
        return 1
    sys.stdout.buffer.write(body)
    return 0


def shots(args) -> int:
    from fsup.shots import shoot  # pylint: disable=import-outside-toplevel

    for path in asyncio.run(shoot(Path(args.out))):
        print(path)
    return 0


def run(args) -> int:
    from fsup.app import FsupApp  # pylint: disable=import-outside-toplevel

    try:
        cfg = config.load()
        app = FsupApp(cfg, read_only=args.read_only, window=args.window, piece=args.piece)
    except (config.ConfigError, ValueError) as e:
        print(f"fsup: {e}", file=sys.stderr)
        return 1
    app.run(mouse=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
