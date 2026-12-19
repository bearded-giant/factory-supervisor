import pytest

from fsup.layout import close, pane_ids, parse_layout, resize, shares, split, to_expr

DEFAULTS = [
    "stages:22 / (pieces:62 | (needs-you:38 / feed))",
    "(tasks:36 / feed):34 | runlog | (pr:40 / checks):30",
    "sandboxes:36 / (runlog:62 | raw)",
    "prs:38 / (checks:42 | threads)",
    "(ticks:70 / actions):58 | (switches:26 / app:14 / limits)",
    "budgets:26 / (requests:62 | rollup)",
]


def test_parse_shapes():
    assert parse_layout("a") == {"pane": "a"}
    assert parse_layout("a:30 | b") == {"split": "row", "items": [{"pane": "a", "size": 30}, {"pane": "b"}]}
    tree = parse_layout("top:28 / (left:62 | (x:38 / y))")
    assert tree["split"] == "col" and tree["items"][1]["items"][1]["split"] == "col"
    assert parse_layout("(a | b):40 / c")["items"][0]["size"] == 40


def test_bar_binds_tighter_than_slash():
    tree = parse_layout("a | b / c")
    assert tree["split"] == "col" and tree["items"][0]["split"] == "row"


@pytest.mark.parametrize("bad", ["a |", "a ! b", "(a | b", "a b", ":3", "a:x", ""])
def test_parse_rejects(bad):
    with pytest.raises(ValueError):
        parse_layout(bad)


@pytest.mark.parametrize("expr", DEFAULTS)
def test_default_layouts_round_trip(expr):
    tree = parse_layout(expr)
    assert to_expr(tree) == expr
    assert parse_layout(to_expr(tree)) == tree


@pytest.mark.parametrize("expr", ["a", "a:30 | b", "a | b / c", "(a | b):40 / c", "((a / b) | c):50 / d"])
def test_round_trip_tree(expr):
    tree = parse_layout(expr)
    assert parse_layout(to_expr(tree)) == tree


def test_pane_ids_in_order():
    assert pane_ids(parse_layout(DEFAULTS[0])) == ["stages", "pieces", "needs-you", "feed"]


def test_split_wraps_or_extends():
    assert to_expr(split(parse_layout("a | b"), "b", "c", "row")) == "a | b | c"
    assert to_expr(split(parse_layout("a | b"), "b", "c", "col")) == "a | (b / c)"
    assert to_expr(split(parse_layout("a:30 | b:70"), "b", "c", "col")) == "a:30 | (b / c):70"
    assert to_expr(split(parse_layout("a"), "a", "b", "row")) == "a | b"
    assert to_expr(split(parse_layout("a:40 | b"), "a", "c", "row")) == "(a | c):40 | b"


def test_close_collapses_groups():
    assert to_expr(close(parse_layout("a | (b / c):40"), "c")) == "a | b:40"
    assert to_expr(close(parse_layout("a:30 | b"), "a")) == "b"
    assert to_expr(close(parse_layout(DEFAULTS[0]), "feed")) == "stages:22 / (pieces:62 | needs-you)"
    with pytest.raises(ValueError, match="last pane"):
        close(parse_layout("a"), "a")


def test_resize_sets_a_share_and_clamps():
    assert to_expr(resize(parse_layout("a | b"), "a", 5)) == "a:55 | b"
    assert to_expr(resize(parse_layout("a:93 | b"), "a", 5)) == "a:95 | b"
    assert to_expr(resize(parse_layout("a:6 | b"), "a", -5)) == "a:5 | b"
    assert to_expr(resize(parse_layout("x / (a | b)"), "b", -5)) == "x / (a | b:45)"
    assert resize(parse_layout("a"), "a", 5) == {"pane": "a"}
    assert shares(parse_layout("a:30 | b | c")) == [30, 35.0, 35.0]
