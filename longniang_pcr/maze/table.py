"""把各子流程登记的页面合成一张表。一个页面只能归一个子流程管，重复登记直接报错。"""
from __future__ import annotations

from types import ModuleType

from longniang_pcr.maze.loop import Page


def build(*flows: ModuleType) -> dict[str, Page]:
    table: dict[str, Page] = {}
    owner: dict[str, str] = {}
    for mod in flows:
        for page, entry in mod.PAGES.items():
            if page in table:
                raise ValueError(f"页面 {page} 被 {owner[page]} 和 {mod.__name__} 两个子流程登记了")
            table[page], owner[page] = entry, mod.__name__
    return table
