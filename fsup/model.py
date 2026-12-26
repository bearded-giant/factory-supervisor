from dataclasses import asdict, dataclass, field
from typing import Any

FACTORY_NAMES = ("piece", "task", "sandbox", "pr", "branch")
CONTEXT_NAMES = (*FACTORY_NAMES, "process", "run", "unit")


@dataclass
class Row:
    cells: dict = field(default_factory=dict)
    key: tuple | None = None
    flag: str | None = None
    flag_key: str | None = None
    raw: Any = None
    url: str | None = None
    command: str | None = None
    picks: list | None = None
    links: dict | None = None

    def to_json(self) -> dict:
        return {"cells": self.cells, "key": list(self.key) if self.key else None, "flag": self.flag, "flag_key": self.flag_key, "url": self.url}


@dataclass
class Context:
    piece: str | None = None
    task: str | None = None
    sandbox: str | None = None
    pr: str | None = None
    branch: str | None = None
    process: str | None = None
    run: str | None = None
    unit: str | None = None

    def values(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}
