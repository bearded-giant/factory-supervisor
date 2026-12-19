from conftest import FACTORY

from fsup.model import Context
from fsup.sources.base import argvs
from fsup.sources.cmd import SOURCES

CMD = SOURCES["cmd"]


def test_run_is_split_and_filled_once():
    got = argvs(CMD, {"run": "vercel board read {task} --json --name {board} --jq '{{a: 1}}'"}, Context(task="msg_1"), FACTORY)
    assert got == [["vercel", "board", "read", "msg_1", "--json", "--name", "factory", "--jq", "{a: 1}"]]
    assert argvs(CMD, {"run": "vercel board read {task}"}, Context(), FACTORY) == "pick a task"
    assert not argvs(CMD, {}, Context(), FACTORY)


def test_json_pretty_printed_else_raw_lines():
    rows = CMD.parse(['{"a": [1, 2]}'], Context(), {}, None)
    assert [r.cells["line"] for r in rows][:2] == ["{", '  "a": [']
    assert rows[0].raw == {"a": [1, 2]}
    rows = CMD.parse(["one\ntwo\n"], Context(), {}, None)
    assert [r.cells["line"] for r in rows] == ["one", "two"]
    text = CMD.render(rows, {"run": "echo"}, Context(), 80)
    assert text.plain.splitlines() == ["$ echo", "one", "two"]
