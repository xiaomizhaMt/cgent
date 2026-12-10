"""桌面对话存储与用例之间的数据契约。游标表示下一段尚未整理的原文位置。"""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Checkpoint:
    next_id: int
    offset: int
    notes: str
    revision: int
    batches: int


@dataclass(frozen=True)
class Fragment:
    id: int
    kind: str
    text: str
    size: int
    offset: int


class MemoryJournal(Protocol):
    def checkpoint(self) -> Checkpoint: ...
    def pending(
        self, cp: Checkpoint, before: int, keep_turns: int, char_budget: int
    ) -> tuple[int, int, int, int]: ...
    def fragments(self, cp: Checkpoint, until: int, limit: int) -> list[Fragment]: ...
    def advance(self, cp: Checkpoint, next_id: int, offset: int, notes: str) -> bool: ...
    def recent(self, cp: Checkpoint, before: int, char_budget: int, limit: int) -> list[tuple[str, str]]: ...
