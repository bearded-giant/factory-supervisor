import json
from pathlib import Path

import pytest

from fsup.config import Config
from fsup.shots import FACTORY

HERE = Path(__file__).resolve().parent
RECORDED = HERE / "recorded"


def recorded(name: str) -> str:
    return (RECORDED / name).read_text()


@pytest.fixture
def cfg():
    return Config(factory=dict(FACTORY))


class FakeLog:
    def __init__(self, path: Path):
        self.path = path

    def entries(self) -> list:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]

    def argvs(self) -> list:
        return [[e["prog"], *e["argv"]] for e in self.entries()]


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", f"{HERE / 'fake_bin'}:{__import__('os').environ['PATH']}")
    monkeypatch.setenv("FSUP_FAKE_LOG", str(tmp_path / "fake.log"))
    monkeypatch.delenv("FSUP_FAKE_FAIL", raising=False)
    monkeypatch.delenv("FSUP_FAKE_OVERRIDE", raising=False)
    monkeypatch.delenv("FSUP_FAKE_MAP", raising=False)
    monkeypatch.delenv("FSUP_FAKE_HINT", raising=False)
    return FakeLog(tmp_path / "fake.log")
