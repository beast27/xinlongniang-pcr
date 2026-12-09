"""判断模块交给迷宫流程的答案：派哪几队、选第几项。流程只认这两种答案，不管它们是怎么算出来的。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

BATTLE_CN = {"normal": "普通战斗", "extreme": "极难战斗", "boss": "首领战"}
GENERIC_CN = {"normal": "普通", "extreme": "极难"}


@dataclass
class TeamAnswer:
    teams: list[list[int]]                       # 1～3 队，按出场顺序；空 = 名单里凑不出没输过的队
    names: list[list[str]] = field(default_factory=list)
    predicted: dict[str, Any] = field(default_factory=dict)    # 预计的输赢、用时秒、打掉比例
    sims: int | None = None                      # 模拟了多少场
    reason: str = ""
    generic: bool = False                        # 认不出关卡时给的通用队
    seconds: float = 0.0                         # 这一问花了多久
    notes: list[str] = field(default_factory=list)
    spare: int = 0                               # teams 里最后这么多队是保险队（方案本身没用到，真打没打死时接着上）
    method: str = "快速判断"                      # 快速判断 / 正常判断（战斗时在后台算完的）/ 正常判断（还没算完，目前最好的）
    defer_third: bool = False                    # 五个种子都支持两队内击杀，第三队可留到重打
    reserve: list[list[int]] = field(default_factory=list)  # 最终首领重打的候选，须按当时局面复核


@dataclass
class Choice:
    index: int                                   # 选第几项（从 0 数）
    by: str = "判断模块"                         # 谁定的：判断模块 / 默认
    sims: int | None = None
    reason: str = ""
    seconds: float = 0.0
    ranking: list[Any] = field(default_factory=list)
