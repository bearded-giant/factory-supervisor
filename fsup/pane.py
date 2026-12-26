import json
import re
import shlex
import webbrowser

from rich.text import Text
from textual import events
from textual.containers import VerticalScroll
from textual.message import Message
from textual.widgets import Input, Static

from fsup import clipboard
from fsup.theme import FLAG_COLOR, P


class Pane(VerticalScroll, can_focus=False):
    class Picked(Message):
        def __init__(self, pane: "Pane", row) -> None:
            super().__init__()
            self.pane, self.row = pane, row

    class Touched(Message):
        def __init__(self, pane: "Pane") -> None:
            super().__init__()
            self.pane = pane

    def __init__(self, pid: str, title: str = "", subtitle: str = "", follow: bool = False, wrap: bool = False):
        super().__init__(classes="pane")
        self.pid = pid
        self.pane_title = title or pid
        self.subtitle = subtitle
        self.text = Text("")
        self.rows: list = []
        self.argvs: list = []
        self.header = 0
        self.shown: list = []
        self.cursor = 0
        self.col: str | None = None
        self.term = ""
        self.find_open = False
        self.find_at = 0
        self.match_lines: list = []
        self.filtering = False
        self.held = False
        self.pending = None
        self.follow = follow
        self.note = ""
        self.flags = 0
        self.worst = "bad"
        self.zoomed = False
        self.body = Static(Text(""), classes="body")
        self.findbar = Static(Text(""), classes="findbar")
        self.set_class(wrap, "-wrap")

    def compose(self):
        yield self.body

    def on_mount(self) -> None:
        self.paint()

    @property
    def wrapped(self) -> bool:
        return self.has_class("-wrap")

    def has_selection(self) -> bool:
        try:
            return self.body in self.screen.selections
        except Exception:  # pylint: disable=broad-exception-caught
            return False

    def holding(self) -> bool:
        return self.held or self.find_open or self.has_selection()

    def set_content(self, text: Text, rows: list, argvs: list | None = None, note: str = "", force: bool = False) -> None:
        if self.holding() and not force:
            self.pending = (text, rows, argvs, note)
            self.paint_title()
            return
        self.pending = None
        key, at = self.current_row().key if self.current_row() else None, self.cursor
        self.text, self.rows, self.note = text, rows, note
        self.argvs = argvs if argvs is not None else self.argvs
        self.header = max(0, (len(text.split("\n")) if text.plain else 0) - len(rows))
        self.rebuild()
        if self.follow and self.shown:
            self.cursor = len(self.shown) - 1
        elif key is not None:
            same = [n for n, i in enumerate(self.shown) if self.rows[i].key == key]
            if same:
                self.cursor = min(same, key=lambda n: abs(n - at))
        self.paint()
        if self.follow:
            self.call_after_refresh(self.scroll_end, animate=False)

    def rebuild(self) -> None:
        term = self.term.lower() if self.filtering else ""
        lines = self.text.split("\n") if self.text.plain else []
        rows = lines[self.header :]
        self.shown = [i for i, line in enumerate(rows) if i < len(self.rows) and term in line.plain.lower()]
        self.cursor = max(0, min(self.cursor, len(self.shown) - 1))

    def lines(self) -> list:
        all_lines = self.text.split("\n") if self.text.plain else []
        return all_lines[: self.header] + [all_lines[self.header + i] for i in self.shown]

    def paint(self) -> None:
        if not self.is_mounted:
            return
        lines = [line.copy() for line in self.lines()]
        if self.note and not self.rows:
            lines.append(Text(self.note, style=P["dim"]))
        self.match_lines = []
        if self.term:
            pat = re.compile(re.escape(self.term), re.I)
            n = 0
            for y, line in enumerate(lines):
                for m in pat.finditer(line.plain):
                    current = n == self.find_at
                    line.stylize(f"black on {P['peach'] if current else P['yellow']}", m.start(), m.end())
                    self.match_lines.append(y)
                    n += 1
            self.find_at = min(self.find_at, max(0, n - 1))
        if self.shown:
            y = self.header + self.cursor
            wide = max([line.cell_len for line in lines] + [self.scrollable_content_region.width])
            lines[y].pad_right(max(0, wide - lines[y].cell_len))
            lines[y].stylize(f"on {P['s0']}")
            start, end = self.cell_span(lines[y])
            if end:
                lines[y].stylize(f"bold {P['crust']} on {P['blue']}", start, end)
        self.body.update(Text("\n").join(lines))
        self.paint_bar()
        self.paint_title()

    def paint_title(self) -> None:
        bits = [f" [b]{self.pane_title}[/b]"]
        if self.flags:
            bits.append(f"[{FLAG_COLOR[self.worst]}]{self.flags} flagged[/]")
        if self.zoomed:
            bits.append(f"[{P['yellow']}]zoomed[/]")
        if self.holding():
            bits.append(f"[{P['peach']}]held{' +new' if self.pending else ''}[/]")
        if self.follow:
            bits.append(f"[{P['teal']}]follow[/]")
        if self.filtering and self.term:
            bits.append(f"[{P['teal']}]rows matching {self.term!r}[/]")
        if self.note and self.rows:
            bits.append(f"[{P['red']}]{self.note}[/]")
        self.border_title = " ".join(bits) + " "
        self.border_subtitle = f" {self.subtitle} " if self.subtitle else ""

    def paint_bar(self) -> None:
        if not self.term and not self.find_open:
            if self.findbar.is_mounted:
                self.findbar.remove()
            return
        total = len(self.match_lines)
        at = f"{self.find_at + 1} of {total}" if total else "no match"
        self.findbar.update(Text.assemble((f" /{self.term}", f"bold {P['yellow']}"), (f"   {at}   n next   N previous   f rows only   esc clear ", P["sub"])))
        if not self.findbar.is_mounted and not self.find_open:
            self.mount(self.findbar)

    def current_row(self):
        if not self.shown or not self.rows:
            return None
        return self.rows[self.shown[self.cursor]]

    def pick(self):
        row = self.current_row()
        if not row or not row.picks:
            return None
        return next((p for p in row.picks if p[0] == self.col), None) or next((p for p in row.picks if p[2] == row.key), row.picks[0])

    def current_key(self):
        row, cell = self.current_row(), self.pick()
        return cell[2] if cell else row.key if row else None

    def current_links(self):
        row, cell = self.current_row(), self.pick()
        links = row.links if row else None
        # a row that holds several units has the links of each under its cell's name
        return links.get(cell[0]) if links and cell else links

    def cell_span(self, line, x: int | None = None) -> tuple:
        cell = self.pick()
        for span in line.spans if cell else []:
            name = (getattr(span.style, "meta", None) or {}).get("pick")
            if name and (name == cell[0] if x is None else span.start <= x < span.end):
                return (span.start, span.end) if x is None else (name, span.end)
        return (0, 0) if x is None else (None, 0)

    def seek(self, keys: set) -> bool:
        for n, i in enumerate(self.shown):
            row = self.rows[i]
            cell = next((p for p in row.picks or [] if p[2] in keys), None)
            if cell or row.key in keys:
                self.cursor, self.col = n, cell[0] if cell else self.col
                self.paint()
                self.show_line(self.header + n)
                return True
        return False

    def side(self, step: int) -> bool:
        row, cell = self.current_row(), self.pick()
        if not cell:
            return False
        at = row.picks.index(cell)
        self.col = row.picks[max(0, min(len(row.picks) - 1, at + step))][0]
        self.paint()
        return True

    def move(self, step: int) -> None:
        self.cursor = max(0, min(len(self.shown) - 1, self.cursor + step))
        self.paint()
        self.show_line(self.header + self.cursor)

    def to(self, where: str) -> None:
        self.move(-len(self.shown) if where == "top" else len(self.shown))

    def page(self, direction: int) -> None:
        self.move(direction * max(1, self.scrollable_content_region.height // 2))

    def show_line(self, y: int) -> None:
        h = self.scrollable_content_region.height
        if y < self.scroll_y:
            self.scroll_to(y=y, animate=False)
        elif h and y >= self.scroll_y + h:
            self.scroll_to(y=y - h + 1, animate=False)

    def open_find(self) -> Input:
        self.find_open = True
        box = Input(value=self.term, placeholder="find", classes="findbar")
        if self.findbar.is_mounted:
            self.findbar.remove()
        self.mount(box)
        box.focus()
        self.paint_title()
        return box

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        self.term, self.find_at = event.value, 0
        self.rebuild()
        self.paint()
        self.jump()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.close_find()

    def close_find(self) -> None:
        for box in self.query(Input):
            box.remove()
        self.find_open = False
        self.release_if_free()
        self.paint()

    def find_step(self, step: int) -> str:
        if not self.match_lines:
            return f"no match for {self.term!r}" if self.term else "nothing to find: / first"
        self.find_at = (self.find_at + step) % len(self.match_lines)
        self.paint()
        self.jump()
        return f"{self.find_at + 1} of {len(self.match_lines)}"

    def jump(self) -> None:
        if not self.match_lines:
            return
        y = self.match_lines[self.find_at]
        if y >= self.header:
            self.cursor = y - self.header
            self.paint()
        self.show_line(y)

    def toggle_filter(self) -> str:
        if not self.term:
            self.filtering = True
            self.open_find()
            return "type to keep matching rows"
        self.filtering = not self.filtering
        self.rebuild()
        self.paint()
        return f"rows matching {self.term!r}" if self.filtering else "every row"

    def toggle_hold(self) -> str:
        self.held = not self.held
        if not self.held:
            self.release_if_free()
        self.paint_title()
        return "held: new rows wait" if self.held else "taking new rows"

    def release_if_free(self) -> None:
        if self.pending and not self.holding():
            text, rows, argvs, note = self.pending
            self.set_content(text, rows, argvs, note)

    def toggle_follow(self) -> str:
        self.follow = not self.follow
        if self.follow:
            self.to("bottom")
            self.scroll_end(animate=False)
        self.paint_title()
        return "following the newest line" if self.follow else "not following"

    def toggle_wrap(self) -> str:
        self.set_class(not self.wrapped, "-wrap")
        return "wrapping long lines" if self.wrapped else "not wrapping"

    def clear(self) -> bool:
        if self.find_open or self.term:
            for box in self.query(Input):
                box.remove()
            self.find_open, self.term, self.filtering, self.find_at = False, "", False, 0
            self.rebuild()
            self.release_if_free()
            self.paint()
            return True
        return False

    def row_text(self) -> str:
        if not self.shown:
            return ""
        return self.lines()[self.header + self.cursor].plain.rstrip()

    def copy(self) -> str:
        picked = self.screen.get_selected_text() if self.has_selection() else None
        if picked:
            picked = "\n".join(line.rstrip() for line in picked.splitlines())
            how = clipboard.copy(picked, self.app)
            return f"copied {len(picked.splitlines())} lines, {len(picked)} chars ({how})"
        text = self.row_text()
        if not text:
            return "nothing to copy"
        return f"copied the row ({clipboard.copy(text, self.app)})"

    def copy_all(self) -> str:
        text = "\n".join(line.plain.rstrip() for line in self.text.split("\n"))
        how = clipboard.copy(text, self.app)
        return f"copied {len(self.rows)} rows ({how})"

    def command(self) -> str:
        return "\n".join(shlex.join(a) for a in self.argvs)

    def copy_command(self) -> str:
        row = self.current_row()
        text = (row.command if row else None) or self.command()
        if not text:
            return "no command behind this pane"
        return f"copied the command ({clipboard.copy(text, self.app)})"

    def copy_id(self) -> str:
        row = self.current_row()
        if not row or not row.key:
            return "no id on this row"
        return f"copied {row.key[0]} {row.key[1]} ({clipboard.copy(str(row.key[1]), self.app)})"

    def raw_json(self) -> str:
        row = self.current_row()
        if row is None:
            return ""
        return json.dumps(row.raw if row.raw is not None else row.cells, indent=2, default=str)

    def open_url(self) -> str:
        row = self.current_row()
        if not row or not row.url:
            return "no link on this row"
        webbrowser.open(row.url)
        return f"opened {row.url}"

    def on_click(self, event: events.Click) -> None:
        self.post_message(self.Touched(self))
        y = event.screen_y - self.content_region.y + int(self.scroll_y) - self.header
        if 0 <= y < len(self.shown):
            self.cursor = y
            x = event.screen_x - self.content_region.x + int(self.scroll_x)
            self.col = self.cell_span(self.lines()[self.header + y], x)[0] or self.col
            self.paint()
            if event.chain >= 2:
                self.post_message(self.Picked(self, self.current_row()))

    def on_mouse_scroll_up(self, _event) -> None:
        if self.follow:
            self.follow = False
            self.paint_title()
