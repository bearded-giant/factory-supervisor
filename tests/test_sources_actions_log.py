import json

from fsup.config import SOURCE_NAMES, Config
from fsup.model import Context
from fsup.sources import registry
from fsup.sources.actions_log import SOURCES

ACTIONS = SOURCES["actions"]


def test_reads_log_newest_first_and_flags_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    log = tmp_path / "factory-supervisor" / "actions.log"
    log.parent.mkdir()
    entries = [
        {"time": "2026-12-18T13:31:40+00:00", "action": "pause", "target": "storefront.proof.live", "before": True, "after": False, "exit": 0},
        "not json",
        {"time": "2026-12-18T13:40:00+00:00", "action": "unblock", "target": "gorgias-plan", "exit": 1, "error": "not the owner"},
    ]
    log.write_text("\n".join(e if isinstance(e, str) else json.dumps(e) for e in entries) + "\n")
    rows = ACTIONS.parse([], Context(), {}, Config(factory={}))
    assert [r.cells["action"] for r in rows] == ["unblock", "pause"]
    assert rows[0].flag == "bad" and rows[0].cells["result"] == "not the owner"
    assert rows[1].cells["change"] == "True → False" and rows[1].flag is None
    assert len(ACTIONS.render(rows, {}, Context(), 100).plain.splitlines()) == 1 + len(rows)


def test_no_log_yet(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert ACTIONS.parse([], Context(), {}, Config(factory={})) == []


def test_registry_covers_every_source():
    assert set(registry()) == set(SOURCE_NAMES)
