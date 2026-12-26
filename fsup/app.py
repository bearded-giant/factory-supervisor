import shlex
import time
from dataclasses import asdict, replace
from datetime import datetime, timezone

from rich.text import Text
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from fsup import actions
from fsup.config import Config, ConfigError, config_dir, load, pane_opts, save_windows
from fsup.dialog import Confirm
from fsup.keys import ACTIONS, key_map
from fsup.layout import close, pane_ids, parse_layout, resize, shares, split, to_expr
from fsup.model import CONTEXT_NAMES, FACTORY_NAMES, Context
from fsup.pane import Pane
from fsup.processes import lane_processes
from fsup.runner import Feed, Runner
from fsup.selection import created, gather, piece_of, resolve, waiting
from fsup.sources.base import argvs, fill_opts, template_values
from fsup.sources.board import PARKS, held, standing
from fsup.status import counts, strip
from fsup.theme import CSS, FLAG_COLOR, P

ACT = ("switch_toggle", "factory_pause", "task_unblock", "task_reopen", "task_reply", "task_cancel", "hard_stop")
FILLS = ("pieces", "stages", "tasks", "sandboxes", "prs")
BOARD_FED = ("tasks", "pieces", "stages", "replies")
UI_OPTS = ("source", "title", "wrap", "follow")
FOLLOW_BY_DEFAULT = ("runlog",)


class Overlay(ModalScreen):
    def __init__(self, title: str, body: Text, width: int, danger: bool = False):
        super().__init__()
        self.title_text, self.body, self.box_width, self.danger = title, body, width, danger

    def compose(self) -> ComposeResult:
        box = Static(self.body, classes="overlay -danger" if self.danger else "overlay")
        box.border_title = f" [b]{self.title_text}[/b] "
        box.styles.width = self.box_width
        yield box


class Picker(ModalScreen):
    def __init__(self, title: str, items: list, width: int = 110, options: str | None = None):
        super().__init__()
        self.title_text, self.items, self.box_width = title, items, width
        self.matches = list(items)
        self.at = 0
        self.options = options
        self.finder = Input(placeholder="type to narrow", classes="pickinput")
        self.extra = Input(value=options or "", placeholder="options: state=blocked label=piece={piece} every=30 run=...", classes="pickinput")

    def compose(self) -> ComposeResult:
        parts = [self.finder, Static(self.listing(), classes="picklist")]
        if self.options is not None:
            parts.insert(1, self.extra)
        box = Vertical(*parts, classes="overlay picker")
        box.border_title = f" [b]{self.title_text}[/b] "
        box.styles.width = self.box_width
        yield box

    def on_mount(self) -> None:
        self.finder.focus()

    def toggle_options(self) -> None:
        if self.options is not None:
            (self.finder if self.focused is self.extra else self.extra).focus()

    def choice(self):
        if not self.matches:
            return None
        name = self.matches[self.at][0]
        return (name, self.extra.value) if self.options is not None else name

    def listing(self) -> Text:
        lines = []
        for n, (name, what) in enumerate(self.matches[:40]):
            line = Text.assemble((f"  {name:<22}", f"bold {P['text']}"), (what, P["sub"]))
            if n == self.at:
                line.stylize(f"on {P['s1']}")
            lines.append(line)
        lines.append(Text(""))
        more = "    tab: options" if self.options is not None else ""
        lines.append(Text(f"  enter: pick    up down: move{more}    esc: cancel", style=P["dim"]))
        return Text("\n").join(lines) if lines else Text("  nothing matches", style=P["dim"])

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input is not self.finder:
            return
        text = event.value.lower().strip()
        found = [it for it in self.items if all(w in f"{it[0]} {it[1]}".lower() for w in text.split())]
        self.matches = sorted(found, key=lambda it: (it[0].lower() != text, not it[0].lower().startswith(text)))
        self.at = 0
        self.query_one(".picklist", Static).update(self.listing())

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self.dismiss(self.choice())

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)
        elif event.key in ("up", "down") and self.matches:
            event.stop()
            self.at = (self.at + (1 if event.key == "down" else -1)) % len(self.matches)
            self.query_one(".picklist", Static).update(self.listing())


class Prompt(ModalScreen):
    def __init__(self, title: str, value: str = ""):
        super().__init__()
        self.title_text, self.value = title, value

    def compose(self) -> ComposeResult:
        box = Vertical(Input(value=self.value, classes="pickinput"), classes="overlay picker")
        box.border_title = f" [b]{self.title_text}[/b] "
        box.styles.width = 60
        yield box

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip() or None)

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            self.dismiss(None)


PANE_KEYS = {"state": str, "label": str, "run": str, "title": str, "every": float, "wrap": bool, "follow": bool, "past": bool, "process": str}


def parse_options(text: str) -> dict:
    out = {}
    for part in shlex.split(text or ""):
        key, sep, value = part.partition("=")
        if not sep or key not in PANE_KEYS:
            raise ValueError(f"option {part!r}: use key=value with key one of {', '.join(PANE_KEYS)}")
        kind = PANE_KEYS[key]
        out[key] = value.lower() in ("1", "true", "yes", "on") if kind is bool else kind(value)
    return out


def help_text(keys: dict) -> Text:
    groups: dict = {}
    for action, (_, group, what) in ACTIONS.items():
        bound = "1-9  0" if action == "window_1" else "  ".join(keys[action]) or "unbound"
        groups.setdefault(group, []).append((bound, action.replace("window_1", "window_N"), what))
    left, right = ["Windows", "Panes", "Act"], ["Move", "Find", "Copy", "Data", "App"]

    def column(names):
        lines = []
        for name in names:
            lines.append(Text.assemble((name.upper(), f"bold {P['blue']}")))
            for bound, action, what in groups[name]:
                lines.append(Text.assemble((f"  {bound:<17}", f"bold {P['yellow']}"), (f"{action:<18}", P["teal"]), (what, P["text"])))
            lines.append(Text(""))
        return lines

    a, b = column(left), column(right)
    width = max(line.cell_len for line in a) + 2
    out = []
    for i in range(max(len(a), len(b))):
        line = a[i].copy() if i < len(a) else Text("")
        line.pad_right(max(0, width - line.cell_len))
        out.append(line + (b[i] if i < len(b) else Text("")))
    out.append(
        Text.assemble(
            ("  Mouse  ", f"bold {P['blue']}"),
            ("click: focus pane, move row    double-click: select row    drag: select text inside one pane    ", P["sub"]),
            ("wheel: scroll pane under pointer    tab click: go to window", P["sub"]),
        )
    )
    out.append(Text("  Keys come from [keys] in config.toml. This list shows what is bound now.", style=P["dim"]))
    return Text("\n").join(out)


def help_overlay(keys: dict, screen_width: int) -> Overlay:
    body = help_text(keys)
    return Overlay("keys", body, min(max(line.cell_len for line in body.split()) + 6, screen_width - 4))


def size_kids(node: dict, kids: list) -> None:
    for share, widget in zip(shares(node), kids):
        if node["split"] == "row":
            widget.styles.width, widget.styles.height = f"{share}fr", "1fr"
        else:
            widget.styles.height, widget.styles.width = f"{share}fr", "1fr"


def apply_sizes(node: dict, widget) -> None:
    if "pane" in node:
        return
    kids = list(widget.children)
    size_kids(node, kids)
    for item, kid in zip(node["items"], kids):
        apply_sizes(item, kid)


def every_label(feed: Feed) -> str:
    if feed.source.stream:
        return "live"
    if feed.source.follows and not feed.every:
        return "follows"
    if not feed.every:
        return "on change"
    e = int(feed.every)
    return f"{e}s" if e < 60 else f"{e // 60}m"


def safe_title(text: str, values: dict) -> str:
    try:
        return text.format_map({**values, **{k: values.get(k, "-") for k in CONTEXT_NAMES}})
    except (KeyError, ValueError, IndexError):
        return text


class FsupApp(App):
    CSS = CSS + f"""
    .window {{ height: 1fr; }}
    .picker {{ height: auto; max-height: 80%; }}
    .pickinput {{ border: none; height: 1; padding: 0 1; background: {P['s0']}; margin-bottom: 1; }}
    .picklist {{ height: auto; }}
    .replybox {{ border: none; height: 5; padding: 0 1; background: {P['s0']}; margin-bottom: 1; }}
    """
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("tab", "do('pane_next')", priority=True),
        Binding("shift+tab", "do('pane_prev')", priority=True),
        Binding("ctrl+c", "do('copy')", priority=True),
    ]

    def __init__(
        self,
        config: Config,
        sources: dict | None = None,
        runner: Runner | None = None,
        read_only: bool = False,
        window: str | None = None,
        piece: str | None = None,
        poll: bool = True,
    ):
        super().__init__()
        if sources is None:
            from fsup.sources import registry  # pylint: disable=import-outside-toplevel

            sources = registry()
        self.title = "fsup"
        self.config, self.sources = config, sources
        self.runner = runner or Runner()
        self.read_only = read_only
        self.polling = poll
        self.ctx = Context(piece=piece)
        self.picked = ("piece", piece) if piece else None
        self.gathered: tuple = ([], [], [])
        self.lane_counts: dict = {"live": {}, "open": {}}
        self.windows = config.windows
        self.by_key = key_map(config.keys)
        names = [w["name"] for w in self.windows]
        if window and window not in names:
            raise ValueError(f"no window named {window!r}; windows: {', '.join(names)}")
        self.win = window or names[0]
        self.focus_of = {w["name"]: pane_ids(parse_layout(w["layout"]))[0] for w in self.windows}
        self.zoomed = False
        self.said = ""
        self.feeds: dict = {}
        self.panes: dict = {}
        self.polled: dict = {}
        self.busy: set = set()
        self.tab_spans: list = []
        self.aimed: set = set()
        self.tail_seen = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        self.tabs_bar, self.status_bar, self.keys_bar = Static(id="tabs"), Static(id="status"), Static(id="keys")
        for win in self.windows:
            for pid in pane_ids(parse_layout(win["layout"])):
                self.feeds[(win["name"], pid)] = self.make_feed(win, pid)

    @property
    def actions_on(self) -> bool:
        return self.config.actions_on and not self.read_only

    def make_feed(self, win: dict, pid: str) -> Feed:
        opts = pane_opts(win, pid)
        return Feed(self.sources[opts["source"]], {k: v for k, v in opts.items() if k not in UI_OPTS}, self.runner, self.config)

    def window(self, name: str | None = None) -> dict:
        return next(w for w in self.windows if w["name"] == (name or self.win))

    def pane_order(self, name: str | None = None) -> list:
        return pane_ids(parse_layout(self.window(name)["layout"]))

    def compose(self) -> ComposeResult:
        yield self.tabs_bar
        yield self.status_bar
        with Container(id="stage"):
            for win in self.windows:
                yield self.build_window(win)
        yield self.keys_bar

    def build_window(self, win: dict) -> Container:
        box = Container(self.build(parse_layout(win["layout"]), win), classes="window")
        box.display = win["name"] == self.win
        box.win_name = win["name"]
        return box

    def build(self, node: dict, win: dict):
        if "pane" in node:
            return self.make_pane(win, node["pane"])
        kids = [self.build(item, win) for item in node["items"]]
        size_kids(node, kids)
        return (Horizontal if node["split"] == "row" else Vertical)(*kids)

    def make_pane(self, win: dict, pid: str) -> Pane:
        opts = pane_opts(win, pid)
        feed = self.feeds[(win["name"], pid)]
        pane = Pane(
            pid,
            title=opts.get("title", pid),
            subtitle=every_label(feed),
            follow=opts.get("follow", opts["source"] in FOLLOW_BY_DEFAULT),
            wrap=opts.get("wrap", False),
        )
        pane.win_name = win["name"]
        pane.set_class(pid == self.focus_of[win["name"]], "-active")
        self.panes[(win["name"], pid)] = pane
        return pane

    def on_mount(self) -> None:
        self.paint_frame()
        for key in self.feeds:
            self.paint(key)
        if self.polling:
            self.set_interval(1.0, self.tick)
            self.call_after_refresh(self.tick)

    def pane(self) -> Pane:
        return self.panes[(self.win, self.focus_of[self.win])]

    def feed(self) -> Feed:
        return self.feeds[(self.win, self.focus_of[self.win])]

    def tick(self) -> None:
        now = time.time()
        for key, feed in self.feeds.items():
            if key in self.busy:
                continue
            on_screen = key[0] == self.win
            if feed.source.follows and not on_screen:
                continue
            due = key not in self.polled or feed.source.stream or (feed.every and now - self.polled[key] >= feed.every)
            if due:
                self.busy.add(key)
                self.run_worker(self.poll(key), group="poll")

    async def poll(self, key: tuple, force: bool = False) -> None:
        feed, ctx = self.feeds[key], self.ctx
        try:
            changed = await feed.refresh(ctx, force)
        finally:
            self.busy.discard(key)
            # the pane can be closed, or its window renamed, while it reads
            key = next((k for k, f in self.feeds.items() if f is feed), None)
            self.busy.discard(key)
            if key:
                self.polled[key] = time.time()
        if not key:
            return
        if changed or force:
            self.paint(key)
            self.paint_frame()
        if changed and feed.source.name in FILLS:
            await self.data_landed()
        if changed and feed.source.name == "feed" and self.tail_moved(feed):
            self.board_moved()
        if self.moved(feed, ctx):
            self.reread(key)

    def reread(self, key: tuple) -> None:
        if key in self.busy:
            return
        if key[0] == self.win or not self.feeds[key].source.follows:
            self.busy.add(key)
            self.run_worker(self.poll(key), group="poll")
        else:
            self.polled.pop(key, None)

    def tail_moved(self, feed: Feed) -> bool:
        newest = max((str(r.cells.get("time") or "") for r in feed.rows), default="")
        moved = newest > self.tail_seen
        self.tail_seen = max(self.tail_seen, newest)
        return moved

    def board_moved(self) -> None:
        # an event just landed, so the cached board reads are behind: age them out and the next tick reads them again
        for argv, result in self.runner.cache.items():
            if argv[:2] == ("vercel", "board") and argv[2] in ("tasks", "read"):
                result.at = 0.0
        for key, feed in self.feeds.items():
            if feed.source.name in BOARD_FED:
                self.polled.pop(key, None)

    async def data_landed(self) -> None:
        self.gathered = gather(self.runner.cache, self.config)
        waits = held(self.gathered[0])
        read = any(argv[:3] == ("gh", "pr", "list") and not result.code for argv, result in self.runner.cache.items())
        still = {str(p.get("number")) for p in self.gathered[2] if p.get("state") == "OPEN"} if read else None
        for key, feed in self.feeds.items():
            # the feed flags an event only while what it is about is still open, and only the task and pull request lists know that
            if feed.source.name == "feed" and (feed.opts.get("_held"), feed.opts.get("_open")) != (waits, still):
                feed.opts["_held"], feed.opts["_open"], feed.seen = waits, still, -1
                if key not in self.busy:
                    self.busy.add(key)
                    self.run_worker(self.poll(key), group="poll")
        lane_counts = counts(self.gathered[1], self.gathered[2], self.config.limits)
        if lane_counts != self.lane_counts:
            self.lane_counts = lane_counts
            for key, feed in self.feeds.items():
                if feed.source.name == "limits":
                    feed.opts["_counts"] = lane_counts
                    self.run_worker(self.poll(key, force=True), group="poll")
        self.paint_frame()
        if self.picked and None in (getattr(self.ctx, k) for k in FACTORY_NAMES):
            fresh = resolve(*self.picked, *self.gathered)
            gaps = {k: v for k, v in asdict(fresh).items() if v and getattr(self.ctx, k) is None}
            if gaps:
                self.ctx = replace(self.ctx, **gaps)
                await self.context_changed()

    def render_opts(self, feed: Feed) -> dict:
        return {**fill_opts(feed.options, self.ctx, self.config.factory), "_prev": feed.rows}

    def paint(self, key: tuple) -> None:
        pane, feed = self.panes.get(key), self.feeds[key]
        if pane is None:
            return
        try:
            text = feed.source.render(feed.rows, self.render_opts(feed), self.ctx, max(40, pane.size.width - 4))
        except Exception as e:  # pylint: disable=broad-exception-caught
            text, feed.error = Text(""), f"render: {e}"
        rows = feed.rows if text.plain else []
        pane.flags = len({r.flag_key or f"{key}:{i}" for i, r in enumerate(feed.rows) if r.flag})
        pane.worst = "bad" if any(r.flag == "bad" for r in feed.rows) else "warn"
        pane.subtitle = every_label(feed)
        values = template_values(self.ctx, self.config.factory)
        pane.pane_title = safe_title(pane_opts(self.window(key[0]), key[1]).get("title", key[1]), values) + (
            f" · {feed.source.cap_note}" if feed.capped else ""
        )
        pane.set_content(text, rows, feed.argvs, note=feed.waiting or feed.stale() or "")
        if key not in self.aimed and not pane.holding() and pane.seek({("task", self.ctx.task), ("piece", self.ctx.piece)} - {("task", None), ("piece", None)}):
            self.aimed.add(key)

    def flagged(self, name: str) -> list:
        feeds = [(pid, self.feeds[(name, pid)]) for pid in self.pane_order(name)]
        # a pane that follows a process is not read off screen, so its flag can outlive the one in the list
        rows = [(f"{pid}:{i}", row) for pid, feed in feeds if "process" not in feed.source.follows for i, row in enumerate(feed.rows)]
        return [(row.flag_key or at, row.flag) for at, row in rows if row.flag]

    def flag_count(self, name: str) -> int:
        return len({key for key, _ in self.flagged(name)})

    def flag_level(self, name: str) -> str:
        return "bad" if any(flag == "bad" for _, flag in self.flagged(name)) else "warn"

    def paint_frame(self) -> None:
        if not self.tabs_bar.is_mounted:
            return
        width = self.size.width or 184
        self.tabs_bar.update(self.tabs_line(width))
        self.status_bar.update(self.status_line())
        self.keys_bar.update(self.keys_line(width))

    def tabs_line(self, width: int) -> Text:
        t = Text.assemble((" fsup ", f"bold {P['crust']} on {P['mauve']}"), (" ", None))
        self.tab_spans = []
        for i, win in enumerate(self.windows, 1):
            on = win["name"] == self.win
            start = t.cell_len
            t.append(f" {i} {win['name']} ", style=f"bold {P['crust']} on {P['blue']}" if on else P["sub"])
            flags = self.flag_count(win["name"])
            if flags:
                t.append(f"!{flags} ", style=f"bold {FLAG_COLOR[self.flag_level(win['name'])]}")
            self.tab_spans.append((start, t.cell_len, win["name"]))
        c = self.ctx
        picks = [
            ("piece", c.piece, f"bold {P['mauve']}"),
            ("run", c.sandbox, P["text"]),
            ("pull", f"#{c.pr}" if c.pr else None, P["blue"]),
            ("proc", c.process, P["teal"]),
        ]

        def picked() -> Text:
            return Text("   ").join(Text.assemble((f"{name} ", P["dim"]), (value or "-", style)) for name, value, style in picks) + Text(" ")

        # beside ten tabs four long names do not fit: what is not selected goes first, then the run, the longest
        for drop in [p for p in reversed(picks) if not p[1]] + [p for p in picks if p[0] == "run" and p[1]]:
            if t.cell_len + picked().cell_len < width:
                break
            picks.remove(drop)
        right = picked()
        t.pad_right(max(1, width - t.cell_len - right.cell_len))
        return t + right

    def status_line(self) -> Text:
        rows: dict = {}
        for feed in self.feeds.values():
            if feed.rows and feed.source.name not in rows:
                rows[feed.source.name] = feed.rows
        mode = "read-only" if self.read_only else "actions on" if self.actions_on else "actions off"
        return strip(rows, self.gathered[0], self.lane_counts, self.config.limits) + Text.assemble(
            (" │ ", P["s1"]), (mode, P["peach"] if self.actions_on else P["dim"])
        )

    def keys_line(self, width: int) -> Text:
        keys = self.config.keys

        def k(action):
            return keys[action][0] if keys[action] else "-"

        pairs = [
            (k("pane_next"), "pane"),
            ("1-9 0", "window"),
            (k("select"), "select"),
            (k("find"), "find"),
            (k("copy"), "copy"),
            (k("copy_command"), "command"),
            (k("pane_zoom"), "unzoom" if self.zoomed else "zoom"),
            (k("pane_source"), "source"),
            (f"{k('pane_split_right')} {k('pane_split_down')}", "split"),
            (k("pause"), "hold"),
            (k("help"), "keys"),
            (k("quit"), "quit"),
        ]
        said = self.said or self.what_now()
        # what was just said, or what the selection waits for, outranks the key legend
        while len(pairs) > 2 and 1 + sum(len(key) + len(what) + 4 for key, what in pairs) + len(said) + 2 > width:
            del pairs[-3]
        t = Text(" ")
        for key, what in pairs:
            t.append(key, style=f"bold {P['yellow']}")
            t.append(f" {what}   ", style=P["sub"])
        said = said[: max(0, width - t.cell_len - 2)]
        t.pad_right(max(1, width - t.cell_len - len(said) - 1))
        t.append(said, style=f"bold {P['green']}")
        return t

    def show(self) -> None:
        for box in self.screen_stack[0].query(".window"):
            box.display = box.win_name == self.win
        for (name, pid), pane in self.panes.items():
            pane.set_class(name == self.win and pid == self.focus_of[name], "-active")
        self.apply_zoom()
        self.paint_frame()

    def apply_zoom(self) -> None:
        for (name, _), pane in self.panes.items():
            if name != self.win:
                continue
            node = pane
            while node.parent is not None and not node.has_class("window"):
                node.display = True
                node = node.parent
            pane.zoomed = False
        if self.zoomed:
            pane = self.pane()
            pane.zoomed = True
            node = pane
            while node.parent is not None and not node.has_class("window"):
                for sib in node.parent.children:
                    sib.display = sib is node
                node = node.parent
        for (name, _), pane in self.panes.items():
            if name == self.win:
                pane.paint_title()

    def go_window(self, name: str) -> None:
        self.win, self.zoomed = name, False
        self.show()
        self.tick()

    def focus_pane(self, pid: str) -> None:
        self.focus_of[self.win] = pid
        self.show()

    def neighbor(self, direction: str) -> str | None:
        cur = self.pane().region
        best = None
        for pid in self.pane_order():
            if pid == self.focus_of[self.win]:
                continue
            r = self.panes[(self.win, pid)].region
            if not r.width:
                continue
            if direction in ("left", "right"):
                gap = cur.x - r.right if direction == "left" else r.x - cur.right
                lined = r.y < cur.bottom and r.bottom > cur.y
                off = abs((r.y + r.height / 2) - (cur.y + cur.height / 2))
            else:
                gap = cur.y - r.bottom if direction == "up" else r.y - cur.bottom
                lined = r.x < cur.right and r.right > cur.x
                off = abs((r.x + r.width / 2) - (cur.x + cur.width / 2))
            if gap >= -1 and lined and (best is None or (gap, off) < best[0]):
                best = ((gap, off), pid)
        return best[1] if best else None

    async def on_key(self, event: events.Key) -> None:
        if isinstance(self.screen, (Picker, Prompt, Confirm)):
            return
        if isinstance(self.focused, Input) and event.key != "escape":
            return
        if isinstance(self.screen, Overlay):
            event.stop()
            self.pop_screen()
            return
        action = self.by_key.get(event.key) or self.by_key.get(event.character or "")
        if action:
            event.stop()
            event.prevent_default()
            await self.action_do(action)

    def on_click(self, event: events.Click) -> None:
        if getattr(event.widget, "id", None) != "tabs":
            return
        for start, end, name in self.tab_spans:
            if start <= event.screen_x < end:
                self.go_window(name)

    def on_pane_touched(self, event: Pane.Touched) -> None:
        if event.pane.pid != self.focus_of[self.win]:
            self.focus_pane(event.pane.pid)
        self.cursor_moved()

    def cursor_moved(self) -> None:
        if self.feed().source.name == "raw":
            return
        row = self.pane().current_row()
        for pid in self.pane_order():
            feed = self.feeds[(self.win, pid)]
            if feed.source.name == "raw":
                feed.opts["_raw"] = (row.raw if row.raw is not None else row.cells) if row else None
                self.run_worker(self.poll((self.win, pid), force=True), group="poll")

    async def on_pane_picked(self, event: Pane.Picked) -> None:
        self.focus_of[self.win] = event.pane.pid
        await self.select(event.pane.current_key(), event.pane.current_links())

    async def select(self, key, links: dict | None = None) -> None:
        if not key:
            self.say("nothing to select on this row")
            return
        kind, value = key
        if kind in ("process", "run", "unit"):
            was, process = self.ctx, value if kind == "process" else (links or {}).get("process") or self.ctx.process
            # a run and a unit are of one process: another one drops both before it takes what was picked
            kept = was if process == was.process else replace(was, process=process, run=None, unit=None)
            self.ctx = replace(kept, **{kind: value})
            to, lost = self.follow_link(links or {})
            self.say((self.what_now() if to and not lost else "") or f"selected {kind} {value}{lost}")
            self.go_into(kind, value)
            await self.context_changed(None if to else was)
            return
        self.take_pick(kind, value)
        self.say(self.what_now() or f"selected {kind} {value}")
        self.go_into(kind, value)
        await self.context_changed()

    def go_into(self, kind: str, value: str) -> None:
        # Enter on a piece, a lane or a process with a flow goes to the window that holds what it is made of
        name = "piece" if kind == "piece" else None
        if kind == "process" and value in {p.id for p in lane_processes(self.config.limits)}:
            name = "floor"
        elif kind == "process" and any(flow["process"] == value for flow in self.config.flows.values()):
            name = "process"
        if name and name != self.win and any(w["name"] == name for w in self.windows):
            self.go_window(name)

    def follow_link(self, links: dict) -> tuple:
        task, pr, lost = links.get("task"), links.get("pr"), ""
        if task and task not in {t["id"] for t in gather(self.runner.cache, self.config)[0]}:
            lost = f", but its task {task} is not in the board read" + (f": following pull #{pr}" if pr else "")
            task = None
        to = "task" if task else "pr" if pr else None
        if to:
            self.take_pick(to, links[to])
        return to, lost

    def take_pick(self, kind: str, value: str) -> None:
        self.gathered = gather(self.runner.cache, self.config)
        found = resolve(kind, value, *self.gathered)
        self.ctx = replace(self.ctx, **{name: getattr(found, name) for name in FACTORY_NAMES})
        self.picked = (kind, value)
        self.aimed = set()

    def what_now(self) -> str:
        c, (tasks, _, prs) = self.ctx, self.gathered
        t = next((t for t in tasks if t["id"] == c.task), None) if c.task else None
        why = standing(tasks).get(t["id"]) if t else None
        if why is None or why == PARKS:
            return ""

        def k(action):
            return (self.config.keys.get(action) or ["-"])[0]

        lead = f"{c.piece or t['name']}: {t['name']}"
        if why:
            return f"{lead} is {t['state']} but past, {why}: {k('task_cancel')} cancels it"
        if t["state"] != "blocked":
            return f"{lead} failed: {k('task_reopen')} reopen, {k('task_reply')} reply, {k('task_cancel')} cancel"
        if t["step"] == "fix" and any(str(p.get("number")) == str(c.pr) and p.get("state") == "MERGED" for p in prs):
            return f"{lead} is blocked, but #{c.pr} merged: {k('task_cancel')} cancels the leftover"
        return f"{lead} is blocked: {k('task_unblock')} unblock, {k('task_reply')} reply, {k('task_cancel')} cancel"

    def moved(self, feed: Feed, was: Context) -> bool:
        # a source that reads through a gate can follow a value its commands never name
        if any(getattr(was, k) != getattr(self.ctx, k) for k in feed.source.follows):
            return True
        then, now = (argvs(feed.source, feed.options, ctx, self.config.factory) for ctx in (was, self.ctx))
        return then != now

    async def context_changed(self, was: Context | None = None) -> None:
        self.paint_frame()
        for key, feed in self.feeds.items():
            if was and not self.moved(feed, was):
                if feed.source.name in ("processes", "activity", "flow", "units"):
                    self.paint(key)
                continue
            self.reread(key)

    def say(self, text: str) -> None:
        self.said = text
        self.paint_frame()

    async def action_do(self, action: str) -> None:  # pylint: disable=too-many-statements
        if isinstance(self.screen, Picker):
            if action in ("pane_next", "pane_prev"):
                self.screen.toggle_options()
            return
        if isinstance(self.screen, Confirm):
            if action in ("pane_next", "pane_prev"):
                self.screen.toggle()
            return
        if isinstance(self.screen, (Prompt, Overlay)):
            return
        pane = self.pane()
        said = ""
        order = self.pane_order()
        names = [w["name"] for w in self.windows]
        if action.startswith("window_") and action[-1].isdigit():
            i = int(action.removeprefix("window_")) - 1
            if i < len(names):
                self.go_window(names[i])
        elif action in ("window_next", "window_prev"):
            self.go_window(names[(names.index(self.win) + (1 if action == "window_next" else -1)) % len(names)])
        elif action in ("pane_next", "pane_prev"):
            self.zoomed = False
            self.focus_pane(order[(order.index(self.focus_of[self.win]) + (1 if action == "pane_next" else -1)) % len(order)])
            self.cursor_moved()
        elif action in ("pane_left", "pane_right", "pane_up", "pane_down"):
            pid = self.neighbor(action[5:])
            if pid:
                self.focus_pane(pid)
                self.cursor_moved()
        elif action == "pane_zoom":
            self.zoomed = not self.zoomed
            self.show()
        elif action in ("cursor_left", "cursor_right"):
            pane.side(1 if action == "cursor_right" else -1)
        elif action in ("cursor_down", "cursor_up"):
            pane.move(1 if action == "cursor_down" else -1)
            self.cursor_moved()
        elif action in ("top", "bottom"):
            pane.to(action)
            self.cursor_moved()
        elif action in ("page_down", "page_up"):
            pane.page(1 if action == "page_down" else -1)
            self.cursor_moved()
        elif action == "select":
            await self.select(pane.current_key(), pane.current_links())
            return
        elif action == "pick_piece":
            self.pick_piece()
            return
        elif action == "clear":
            if not pane.clear():
                if self.screen.selections:
                    self.screen.clear_selection()
                    pane.release_if_free()
                elif self.zoomed:
                    self.zoomed = False
                    self.show()
        elif action == "find":
            pane.open_find()
        elif action in ("find_next", "find_prev"):
            said = pane.find_step(1 if action == "find_next" else -1)
            self.cursor_moved()
        elif action == "filter":
            said = pane.toggle_filter()
        elif action == "copy":
            said = pane.copy()
        elif action == "copy_pane":
            said = pane.copy_all()
        elif action == "copy_command":
            said = pane.copy_command()
        elif action == "copy_id":
            said = pane.copy_id()
        elif action == "raw":
            body = pane.raw_json()
            if body:
                await self.push_screen(Overlay(f"raw · {pane.pane_title}", Text(body, style=P["text"]), min(140, self.size.width - 4)))
                return
            said = "no row under the cursor"
        elif action == "open":
            said = pane.open_url()
        elif action == "refresh":
            await self.poll((self.win, self.focus_of[self.win]), force=True)
            said = "refreshed"
        elif action == "refresh_all":
            for key, feed in self.feeds.items():
                if key[0] == self.win or not feed.source.follows:
                    self.run_worker(self.poll(key, force=True), group="poll")
            said = "refreshing every pane"
        elif action == "pause":
            said = pane.toggle_hold()
        elif action == "follow":
            said = pane.toggle_follow()
        elif action == "wrap":
            said = pane.toggle_wrap()
        elif action == "help":
            await self.push_screen(help_overlay(self.config.keys, self.size.width))
            return
        elif action == "palette":
            self.palette()
            return
        elif action == "quit":
            await self.runner.close()
            self.exit()
            return
        elif action in ("pane_split_right", "pane_split_down"):
            self.split_pane("row" if action == "pane_split_right" else "col")
            return
        elif action == "pane_source":
            self.change_source()
            return
        elif action == "pane_close":
            said = await self.close_pane()
        elif action in ("pane_grow", "pane_shrink"):
            said = self.grow(5 if action == "pane_grow" else -5)
        elif action == "window_new":
            self.new_window()
            return
        elif action == "window_rename":
            self.rename_window()
            return
        elif action == "window_close":
            said = await self.close_window()
        elif action == "layout_save":
            said = self.save()
        elif action == "reload":
            said = await self.reload()
        elif action in ACT and not self.actions_on:
            said = "actions are off: [actions] enabled = true in config.toml" if not self.read_only else "actions are off: fsup runs --read-only"
        elif action in ACT:
            said = await self.act(action)
        else:
            said = f"{action}: not wired yet"
        self.say(said)

    def palette(self) -> None:
        items = [(name, what) for name, (_, _, what) in ACTIONS.items()] + [(f"window_{n}", f"go to window {n}") for n in range(2, 11)]

        async def chosen(name):
            if name:
                await self.action_do(name)

        self.push_screen(Picker("run an action", items), chosen)

    def pieces(self) -> list:
        seen: dict = {}
        for feed in self.feeds.values():
            for row in feed.rows:
                if row.key and row.key[0] == "piece" and row.key[1] not in seen:
                    seen[row.key[1]] = str(row.cells.get("stage", ""))
        return sorted(seen.items())

    def pick_piece(self) -> None:
        items = self.pieces()
        if not items:
            self.say("no pieces read yet")
            return

        async def chosen(name):
            if name:
                self.take_pick("piece", name)
                self.say(f"selected piece {name}")
                await self.context_changed()

        self.push_screen(Picker("pick a piece", items, width=70), chosen)

    def window_box(self, name: str):
        return next(b for b in self.screen_stack[0].query(".window") if b.win_name == name)

    def source_items(self) -> list:
        return [
            (name, f"{src.what:<52}{' '.join(src.templates({'run': '<run>'})[0]) if src.templates({'run': '<run>'}) else ''}")
            for name, src in sorted(self.sources.items())
        ]

    def ask_source(self, title: str, done, options: str = "") -> None:
        async def chosen(choice):
            if not choice:
                return
            name, text = choice
            try:
                opts = parse_options(text)
            except ValueError as e:
                self.say(str(e))
                return
            await done(name, opts)

        self.push_screen(Picker(title, self.source_items(), width=min(170, self.size.width - 4), options=options), chosen)

    def new_pid(self, source: str, taken: list) -> str:
        pid, n = source, 2
        while pid in taken:
            pid, n = f"{source}-{n}", n + 1
        return pid

    def set_pane(self, win: dict, pid: str, source: str, opts: dict) -> None:
        panes = win.setdefault("pane", {})
        panes.pop(pid, None)
        if source != pid or opts:
            panes[pid] = {**({"source": source} if source != pid else {}), **opts}
        self.feeds[(win["name"], pid)] = self.make_feed(win, pid)

    async def drop_feed(self, key: tuple) -> None:
        feed = self.feeds.pop(key, None)
        if feed:
            await feed.drop_streams()
        self.panes.pop(key, None)
        self.polled.pop(key, None)

    async def rebuild_window(self, name: str) -> None:
        win = self.window(name)
        for key in [k for k in self.panes if k[0] == name]:
            self.panes.pop(key)
        box = self.window_box(name)
        await box.remove_children()
        await box.mount(self.build(parse_layout(win["layout"]), win))
        for key in [k for k in self.feeds if k[0] == name]:
            self.paint(key)
        self.show()
        self.tick()

    def split_pane(self, kind: str) -> None:
        async def done(source, opts):
            win = self.window()
            pid = self.new_pid(source, self.pane_order())
            win["layout"] = to_expr(split(parse_layout(win["layout"]), self.focus_of[self.win], pid, kind))
            self.set_pane(win, pid, source, opts)
            self.focus_of[self.win] = pid
            self.zoomed = False
            await self.rebuild_window(self.win)
            self.say(f"new pane {pid}")

        self.ask_source("what should the new pane show?", done)

    def change_source(self) -> None:
        pid = self.focus_of[self.win]
        current = {k: v for k, v in self.window().get("pane", {}).get(pid, {}).items() if k != "source"}

        async def done(source, opts):
            await self.drop_feed((self.win, pid))
            self.set_pane(self.window(), pid, source, opts)
            await self.rebuild_window(self.win)
            self.say(f"{pid} shows {source}")

        self.ask_source(f"what should {pid} show?", done, " ".join(shlex.quote(f"{k}={v}") for k, v in current.items()))

    async def close_pane(self) -> str:
        win, pid = self.window(), self.focus_of[self.win]
        try:
            tree = close(parse_layout(win["layout"]), pid)
        except ValueError as e:
            return str(e)
        win["layout"] = to_expr(tree)
        win.get("pane", {}).pop(pid, None)
        await self.drop_feed((self.win, pid))
        self.focus_of[self.win] = self.pane_order()[0]
        self.zoomed = False
        await self.rebuild_window(self.win)
        return f"closed {pid}"

    def grow(self, delta: int) -> str:
        win, pid = self.window(), self.focus_of[self.win]
        tree = resize(parse_layout(win["layout"]), pid, delta)
        win["layout"] = to_expr(tree)
        apply_sizes(tree, self.window_box(self.win).children[0])
        return f"{pid}: {win['layout']}"

    def new_window(self) -> None:
        async def done(source, opts):
            names = [w["name"] for w in self.windows]
            name = self.new_pid("win", names)
            win = {"name": name, "layout": source}
            self.windows.append(win)
            self.focus_of[name] = source
            self.set_pane(win, source, source, opts)
            await self.screen_stack[0].query_one("#stage").mount(self.build_window(win))
            self.go_window(name)
            self.say(f"new window {name}: , renames it")

        self.ask_source("what should the new window show first?", done)

    def rename_window(self) -> None:
        old = self.win

        async def done(name):
            if not name or name == old:
                return
            if any(w["name"] == name for w in self.windows) or not name.replace("-", "").replace("_", "").isalnum():
                self.say(f"cannot rename to {name!r}: taken or not a plain name")
                return
            self.window(old)["name"] = name
            for table in (self.feeds, self.panes, self.polled):
                for key in [k for k in table if k[0] == old]:
                    table[(name, key[1])] = table.pop(key)
            self.busy = {(name, k[1]) if k[0] == old else k for k in self.busy}
            self.focus_of[name] = self.focus_of.pop(old)
            self.window_box(old).win_name = name
            self.win = name
            self.show()
            self.say(f"window {old} is now {name}")

        self.push_screen(Prompt(f"rename window {old}", old), done)

    async def close_window(self) -> str:
        if len(self.windows) == 1:
            return "the last window cannot close"
        name = self.win
        names = [w["name"] for w in self.windows]
        nxt = names[names.index(name) - 1] if names.index(name) else names[1]
        for key in [k for k in self.feeds if k[0] == name]:
            await self.drop_feed(key)
        await self.window_box(name).remove()
        self.windows.remove(self.window(name))
        self.focus_of.pop(name, None)
        self.go_window(nxt)
        return f"closed window {name}"

    def save(self) -> str:
        path = self.config.windows_path or config_dir() / "windows.toml"
        try:
            save_windows(self.windows, path)
        except (OSError, ValueError) as e:
            return f"could not save: {e}"
        self.config.windows_path = path
        return f"saved {len(self.windows)} windows to {path}"

    async def reload(self) -> str:
        if not self.config.config_path:
            return "no config file to reload"
        try:
            cfg = load(self.config.config_path, self.config.windows_path)
        except ConfigError as e:
            return f"kept the old config: {e}"
        for key in list(self.feeds):
            await self.drop_feed(key)
        stage = self.screen_stack[0].query_one("#stage")
        await stage.remove_children()
        self.config, self.windows, self.by_key = cfg, cfg.windows, key_map(cfg.keys)
        names = [w["name"] for w in self.windows]
        self.win = self.win if self.win in names else names[0]
        self.focus_of = {w["name"]: self.focus_of.get(w["name"]) or pane_ids(parse_layout(w["layout"]))[0] for w in self.windows}
        for w in self.windows:
            order = pane_ids(parse_layout(w["layout"]))
            if self.focus_of[w["name"]] not in order:
                self.focus_of[w["name"]] = order[0]
            for pid in order:
                self.feeds[(w["name"], pid)] = self.make_feed(w, pid)
        await stage.mount_all([self.build_window(w) for w in self.windows])
        for key in self.feeds:
            self.paint(key)
        self.zoomed = False
        self.show()
        self.tick()
        return f"reloaded {cfg.config_path.name} and {len(self.windows)} windows"

    def task_at(self, key, state: str) -> dict | None:
        tasks = self.gathered[0]
        if not key:
            return None
        kind, value = key
        if kind == "task":
            return next((t for t in tasks if t["id"] == value), None)
        if kind == "piece":
            mine = sorted((t for t in tasks if piece_of(t, tasks) == value), key=created, reverse=True)
            return next((t for t in mine if t.get("state") == state), mine[0] if mine else None)
        return None

    async def act(self, action: str) -> str:
        self.gathered = gather(self.runner.cache, self.config)
        feed, row, key = self.feed(), self.pane().current_row(), self.pane().current_key()
        if action == "switch_toggle":
            path = (row.raw or {}).get("path") if row and feed.source.name == "switches" and isinstance(row.raw, dict) else None
            if not path:
                return "t works on a row in the switches pane"
            preview = await actions.plan_switch(self.config, list(path))
        elif action == "factory_pause":
            preview = await actions.plan_switch(self.config, ["live"])
        elif action in ("task_unblock", "task_reopen", "task_reply", "task_cancel"):
            letter = (self.config.keys.get(action) or [action])[0]
            if not key or key[0] not in ("task", "piece"):
                return f"{letter} works on a task, or on a piece with a task that waits on you"
            if action == "task_unblock":
                preview = await actions.plan_unblock(self.config, self.task_at(key, "blocked"))
            elif action == "task_reopen":
                preview = await actions.plan_reopen(self.config, self.task_at(key, "failed"))
            else:
                task = self.task_at(key, "") if key[0] == "task" else waiting(key[1], self.gathered[0])
                if key[0] == "piece" and not task:
                    return f"no task in {key[1]} waits on you: {letter} works on a task row"
                plan = actions.plan_reply if action == "task_reply" else actions.plan_cancel
                preview = await plan(self.config, task)
        else:
            live = [b for b in self.gathered[1] if b.get("status") in ("running", "pending")]
            switches = {r.cells.get("path"): r.cells.get("on") for f in self.feeds.values() if f.source.name == "switches" for r in f.rows}
            preview = actions.plan_hard_stop(self.config, live, switches.get("factory.live"))
        await self.push_screen(Confirm(preview, self.config, min(140, self.size.width - 4), done=self.acted))
        return ""

    async def acted(self, preview, outcome) -> None:
        self.say(f"{preview.title}: {'ok' if outcome.ok else 'failed'}")
        for key, feed in self.feeds.items():
            if feed.source.name in ("switches", "tasks", "pieces", "stages", "replies", "actions", "sandboxes"):
                self.run_worker(self.poll(key, force=True), group="poll")
