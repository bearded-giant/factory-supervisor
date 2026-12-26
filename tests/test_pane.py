import pytest
from rich.text import Text
from textual.app import App
from textual.geometry import Offset
from textual.selection import Selection

from fsup import clipboard
from fsup.model import Row
from fsup.pane import Pane
from fsup.theme import CSS


class Host(App):
    CSS = CSS

    def __init__(self):
        super().__init__()
        self.pane = Pane("p", "test")
        self.picked = []

    def compose(self):
        yield self.pane

    def on_pane_picked(self, event):
        self.picked.append(event.row)


def content(n=5, tag=""):
    rows = [Row(cells={"i": i}, key=("task", f"t{i}"), url=f"https://x/{i}") for i in range(n)]
    lines = [Text("HEAD")] + [Text(f"row {i}{tag} {'alpha' if i % 2 else 'beta'}") for i in range(n)]
    return Text("\n").join(lines), rows


@pytest.fixture
def copied(monkeypatch):
    got = []
    monkeypatch.setattr(clipboard, "copy", lambda text, app=None: got.append(text) or "test")
    return got


async def test_find_counts_and_steps():
    app = Host()
    async with app.run_test(size=(80, 20)) as pilot:
        app.pane.set_content(*content())
        app.pane.open_find()
        await pilot.press(*"alpha")
        assert app.pane.term == "alpha" and len(app.pane.match_lines) == 2
        assert app.pane.current_row().cells["i"] == 1
        assert app.pane.find_step(1) == "2 of 2" and app.pane.current_row().cells["i"] == 3
        assert app.pane.find_step(1) == "1 of 2"
        await pilot.press("enter")
        assert not app.pane.find_open and app.pane.term == "alpha"
        assert "1 of 2" in app.pane.findbar.render().plain
        assert app.pane.clear() and app.pane.term == ""


async def test_filter_keeps_matching_rows():
    app = Host()
    async with app.run_test(size=(80, 20)):
        app.pane.set_content(*content())
        app.pane.term = "beta"
        app.pane.toggle_filter()
        assert [app.pane.rows[i].cells["i"] for i in app.pane.shown] == [0, 2, 4]
        app.pane.move(1)
        assert app.pane.current_row().cells["i"] == 2
        app.pane.toggle_filter()
        assert len(app.pane.shown) == 5


async def test_hold_buffers_new_rows_until_released():
    app = Host()
    async with app.run_test(size=(80, 20)):
        app.pane.set_content(*content())
        app.pane.toggle_hold()
        app.pane.set_content(*content(7, tag="new"))
        assert len(app.pane.rows) == 5 and app.pane.pending
        assert "held +new" in str(app.pane.border_title)
        app.pane.toggle_hold()
        assert len(app.pane.rows) == 7 and app.pane.pending is None


async def test_open_find_holds_on_its_own():
    app = Host()
    async with app.run_test(size=(80, 20)):
        app.pane.set_content(*content())
        app.pane.open_find()
        app.pane.set_content(*content(7))
        assert len(app.pane.rows) == 5
        app.pane.close_find()
        assert len(app.pane.rows) == 7


async def test_cursor_keeps_its_row_across_refresh():
    app = Host()
    async with app.run_test(size=(80, 20)):
        app.pane.set_content(*content())
        app.pane.move(3)
        text, rows = content(6)
        app.pane.set_content(text, rows[1:] + rows[:1])
        assert app.pane.current_row().key == ("task", "t3")


@pytest.mark.parametrize(
    "keys, at, after, want",
    [
        ("aaaaa", 3, "aaaaa", 3),
        ("aaaaa", 4, "aaa", 2),
        ("aabbb", 3, "aaabbb", 3),
        ("abbbc", 1, "aaabbbc", 3),
        ("abbab", 4, "babba", 3),
        ("abcde", 1, "bacde", 0),
        ("abcde", 4, "abcd", 3),
    ],
)
async def test_a_shared_key_keeps_the_nearest_row(keys, at, after, want):
    def fields(names):
        return Text("\n".join(["HEAD", *names])), [Row(cells={"i": i}, key=("pr", k)) for i, k in enumerate(names)]

    app = Host()
    async with app.run_test(size=(80, 20)):
        app.pane.set_content(*fields(keys))
        app.pane.move(at)
        app.pane.set_content(*fields(after))
        assert app.pane.cursor == want


async def test_copy_row_without_selection(copied):
    app = Host()
    async with app.run_test(size=(80, 20)):
        app.pane.set_content(*content())
        app.pane.move(2)
        assert app.pane.copy().startswith("copied the row")
        assert copied == ["row 2 beta"]


async def test_copy_selection_wins(copied):
    app = Host()
    async with app.run_test(size=(80, 20)) as pilot:
        app.pane.set_content(*content())
        await pilot.pause()
        app.screen.selections = {app.pane.body: Selection(Offset(0, 1), Offset(5, 2))}
        await pilot.pause()
        assert app.pane.holding()
        said = app.pane.copy()
        assert said.startswith("copied 2 lines") and copied[0].startswith("row 0 beta\nrow 1")


async def test_copy_all_and_command(copied):
    app = Host()
    async with app.run_test(size=(80, 20)):
        app.pane.set_content(*content(), argvs=[["vercel", "board", "tasks", "storefront/work", "--label", "piece=a b"]])
        app.pane.copy_all()
        assert copied[0].splitlines()[0] == "HEAD" and len(copied[0].splitlines()) == 6
        app.pane.copy_command()
        assert copied[1] == "vercel board tasks storefront/work --label 'piece=a b'"


async def test_click_moves_cursor_and_double_click_picks():
    app = Host()
    async with app.run_test(size=(80, 20)) as pilot:
        app.pane.set_content(*content())
        await pilot.pause()
        await pilot.click(Pane, offset=(4, 3))
        assert app.pane.current_row().cells["i"] == 1 and not app.picked
        await pilot.click(Pane, offset=(4, 4), times=2)
        assert app.picked and app.picked[-1].cells["i"] == 2


async def test_raw_follow_wrap():
    app = Host()
    async with app.run_test(size=(80, 20)):
        app.pane.set_content(*content())
        assert '"i": 0' in app.pane.raw_json()
        app.pane.toggle_follow()
        assert app.pane.current_row().cells["i"] == 4
        app.pane.set_content(*content(9))
        assert app.pane.current_row().cells["i"] == 8
        assert app.pane.toggle_wrap() == "wrapping long lines" and app.pane.wrapped


async def test_empty_pane_shows_note():
    app = Host()
    async with app.run_test(size=(80, 20)):
        app.pane.set_content(Text(""), [], note="pick a piece")
        assert app.pane.current_row() is None and app.pane.copy() == "nothing to copy"
        assert "pick a piece" in app.pane.body.render().plain


async def test_copy_command_takes_the_rows_own_command_first(copied):
    app = Host()
    async with app.run_test(size=(80, 20)):
        text, rows = content()
        rows[0].command = "vercel board tail storefront/work --label piece=a"
        app.pane.set_content(text, rows, argvs=[["pnpm", "factory:status"]])
        app.pane.copy_command()
        assert copied[0] == "vercel board tail storefront/work --label piece=a"
        app.pane.cursor = 1
        app.pane.copy_command()
        assert copied[1] == "pnpm factory:status"


async def test_copy_id_takes_the_rows_key(copied):
    app = Host()
    async with app.run_test(size=(80, 20)):
        text, rows = content()
        rows[1].key = None
        app.pane.set_content(text, rows)
        assert app.pane.copy_id() == "copied task t0 (test)" and copied == ["t0"]
        app.pane.cursor = 1
        assert app.pane.copy_id() == "no id on this row" and copied == ["t0"]


def grid():
    from rich.style import Style

    rows = [
        Row(key=("piece", "b"), picks=[("landed", "a", ("piece", "a")), ("blocked", "b", ("piece", "b"))]),
        Row(key=("piece", "attentive"), picks=[("landed", "attentive", ("piece", "attentive"))]),
    ]
    lines = [Text("LANDED     NEEDS YOU"), Text("a          b"), Text("attentive")]
    lines[1].stylize(Style.from_meta({"pick": "landed"}), 0, 1)
    lines[1].stylize(Style.from_meta({"pick": "blocked"}), 11, 12)
    lines[2].stylize(Style.from_meta({"pick": "landed"}), 0, 9)
    return Text("\n").join(lines), rows


async def test_a_row_of_cells_has_a_cell_cursor():
    app = Host()
    async with app.run_test(size=(80, 20)) as pilot:
        app.pane.set_content(*grid())
        assert app.pane.current_key() == ("piece", "b")
        assert app.pane.side(1) and app.pane.current_key() == ("piece", "b")
        assert app.pane.side(-1) and app.pane.current_key() == ("piece", "a")
        lit = [s for s in app.pane.body.render().spans if "on rgb(137,180,250)" in str(s.style)]
        assert [(s.start, s.end) for s in lit] == [(21, 22)]
        app.pane.move(1)
        assert app.pane.current_key() == ("piece", "attentive")
        app.pane.move(-1)
        assert app.pane.current_key() == ("piece", "a")
        await pilot.click(app.pane, offset=(13, 2))
        assert app.pane.current_key() == ("piece", "b")
        app.pane.set_content(*content())
        assert not app.pane.side(1) and app.pane.current_key() == ("task", "t0")
