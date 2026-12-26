import os
from pathlib import Path

from fsup.shots import shoot

NAMES = [
    "01-floor",
    "02-piece",
    "03-runs",
    "04-review",
    "05-tick",
    "06-spend",
    "07-zoom-find-select",
    "08-keys",
    "09-split-pick-source",
    "10-confirm-pause",
    "11-confirm-unblock",
    "12-confirm-hard-stop",
    "13-confirm-reopen",
    "14-plan",
    "15-confirm-reply",
    "16-confirm-cancel",
    "17-history",
    "18-agents",
    "19-process",
]


async def test_shots_render_every_window(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", os.environ["PATH"])
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    written = await shoot(tmp_path / "out")
    assert [p.stem for p in written] == NAMES
    text = {p.stem: p.read_text() for p in written}
    assert all(len(t) > 5000 for t in text.values())
    assert "attentive" in text["01-floor"] and "judge_me" in text["01-floor"]
    assert "syn-running-otter" in text["03-runs"]
    assert "zoomed" in text["07-zoom-find-select"] and "copied" in text["07-zoom-find-select"]
    assert "pause&#160;storefront.adapter.live" in text["10-confirm-pause"] or "storefront.adapter.live" in text["10-confirm-pause"]
    assert "gorgias-plan" in text["11-confirm-unblock"] and "runs=0" in text["11-confirm-unblock"]
    assert "factory/apps/factory/scripts/hard_stop.sh" in text["12-confirm-hard-stop"]
    assert "okendo-plan" in text["13-confirm-reopen"] and "reopen" in text["13-confirm-reopen"]
    assert "running" in text["14-plan"] and "parked" in text["14-plan"] and "postscript" in text["14-plan"]
    assert "reply&#160;on&#160;gorgias-plan" in text["15-confirm-reply"] and "stdin" in text["15-confirm-reply"]
    assert "cancel&#160;okendo-plan" in text["16-confirm-cancel"] and "superseded" in text["16-confirm-cancel"]
    assert "l1-budget" in text["17-history"] and "nothing&#160;waits&#160;on&#160;it" in text["17-history"]
    assert "helpers/judge" in text["18-agents"] and "503" in text["18-agents"] and "!6" in text["18-agents"]
    assert "turn&#160;1" in text["18-agents"] and "read_fault" in text["18-agents"]
    assert "faults:39" in text["19-process"] and "tasks&#160;·&#160;attentive" in text["19-process"] and "attentive-build" in text["19-process"]
    assert str(Path.home()) not in "".join(text.values())
    assert not (tmp_path / "state").exists() or not list((tmp_path / "state").rglob("actions.log"))


async def test_shots_take_a_relative_out(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", os.environ["PATH"])
    monkeypatch.chdir(tmp_path)
    written = await shoot(Path("rel"))
    assert written[0] == tmp_path / "rel" / "01-floor.svg" and written[0].exists()
