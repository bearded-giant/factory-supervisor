import shlex

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static, TextArea

from fsup import actions
from fsup.theme import P


def mark(value) -> tuple:
    if value is True:
        return ("● on", P["green"])
    if value is False:
        return ("○ off", P["red"])
    return (str(value), P["text"])


def body(preview: actions.Preview) -> Text:
    lines = [Text("")]
    if preview.before is not None or preview.after is not None:
        lines.append(Text.assemble((f"  {preview.target}     ", f"bold {P['text']}"), mark(preview.before), ("  →  ", P["sub"]), mark(preview.after)))
        lines.append(Text(""))
    lines += [Text(f"  {row}", style=P["text"]) for row in preview.rows]
    lines.append(Text(""))
    for i, cmd in enumerate(preview.argvs):
        lines.append(Text.assemble(("  runs   " if i == 0 else "         ", P["dim"]), (shlex.join(cmd), P["teal"])))
    if preview.argvs and preview.argvs[0][:2] == ["vercel", "api"]:
        lines.append(Text("         the whole item is sent back with this one value changed", style=P["dim"]))
    if any(cmd[:3] == ["vercel", "board", "reply"] for cmd in preview.argvs):
        lines.append(Text("         the reply goes in on stdin", style=P["dim"]))
    return Text("\n").join(lines)


class Confirm(ModalScreen):
    def __init__(self, preview: actions.Preview, config, width: int, done=None):
        super().__init__()
        self.preview, self.config, self.box_width, self.done = preview, config, width, done
        self.state = "error" if preview.error else "ask"
        self.outcome = None
        self.reply = (
            TextArea(
                placeholder=preview.text_hint or "reply, posted on the thread first (leave empty for none); enter is a new line, tab moves on",
                classes="replybox",
            )
            if preview.reply
            else None
        )
        self.word = Input(placeholder=f"type {preview.word} to confirm", classes="pickinput")
        self.note = Static(self.hint(), classes="picklist")
        self.out = Static(Text(""), classes="picklist")
        self.lines: list = []

    def hint(self) -> Text:
        if self.state == "error":
            return Text.assemble(("  cannot run: ", f"bold {P['red']}"), (self.preview.error or "", P["text"]), ("        esc closes", P["dim"]))
        if self.state == "running":
            return Text("  running once; it is never retried", style=P["yellow"])
        if self.state == "done":
            ok = self.outcome and self.outcome.ok
            return Text.assemble(("  ok" if ok else "  failed", f"bold {P['green'] if ok else P['red']}"), ("        esc closes", P["dim"]))
        return Text.assemble(
            ("  type ", P["sub"]), (self.preview.word, f"bold {P['yellow']}"), (" to confirm        enter runs it once    esc cancels", P["dim"])
        )

    def compose(self) -> ComposeResult:
        parts = [Static(body(self.preview) if not self.preview.error else Text(""))]
        if self.state == "ask":
            parts += ([self.reply] if self.reply else []) + [self.word]
        parts += [self.note, self.out]
        box = Vertical(*parts, classes="overlay -danger picker")
        box.border_title = f" [b]{self.preview.title}[/b] "
        box.styles.width = self.box_width
        yield box

    def on_mount(self) -> None:
        if self.state == "ask":
            (self.reply or self.word).focus()

    def toggle(self) -> None:
        if self.reply and self.state == "ask":
            (self.word if self.focused is self.reply else self.reply).focus()

    def show_line(self, line: str) -> None:
        self.lines.append(line)
        self.out.update(Text("\n".join(f"  {x}" for x in self.lines[-30:]), style=P["sub"]))

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if self.state != "ask":
            return
        if self.word.value.strip() != self.preview.word:
            self.note.update(
                Text.assemble(("  type ", P["sub"]), (self.preview.word, f"bold {P['yellow']}"), (" in full; enter does nothing until then", P["red"]))
            )
            return
        text = self.reply.text.strip() if self.reply else ""
        problem = self.preview.text_error(text) if self.reply and self.preview.text_error else None
        if problem:
            self.note.update(Text(f"  {problem}", style=P["red"]))
            self.reply.focus()
            return
        self.preview.data["text"] = text
        self.state = "running"
        for box in [self.reply, self.word]:
            if box:
                box.disabled = True
        self.note.update(self.hint())
        self.run_worker(self.go())

    async def go(self) -> None:
        self.outcome = await actions.perform(self.config, self.preview, self.show_line)
        if not self.lines:
            for line in self.outcome.lines:
                self.show_line(line)
        self.state = "done"
        self.note.update(self.hint())
        if self.done:
            await self.done(self.preview, self.outcome)

    def on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            if self.state != "running":
                self.dismiss(self.outcome)
