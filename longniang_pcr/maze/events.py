"""固定结构的记录：战斗、选择、重开这三类事件各有一张固定的字段表，写的时候缺一个、多一个都算错。

战斗记录的字段名和判断模块的问答协议一致（名单、遗物、金币、加入人数……），拿一条记录就能原样重放成一个问题。
其他零散的事件（看到了哪个页面、点了哪里）还是随手记，不在这里。
"""
from __future__ import annotations

from typing import Any

BATTLE_FIELDS = (
    "时间", "局", "公会", "层", "种类", "敌人", "关卡", "第几次",
    "名单", "认不出的人数", "遗物", "金币", "加入人数", "首领",
    "队伍", "输过的队", "预计", "模拟", "理由",
    "结果", "游戏秒", "现实秒",
    "敌人剩余", "敌人总血量",          # 输的时候战斗里最后读到敌人还剩多少血、总血量（只有一只大敌人的战斗才读得到；没读到 None）
)
CHOICE_FIELDS = ("种类", "层", "候选", "选", "谁定的", "模拟", "理由", "耗时")
RESTART_FIELDS = ("层", "列", "原因", "选项", "第几次重开")
CHOICE_KINDS = ("开局", "选遗物", "选人", "印记", "事件", "商店")
DECIDERS = ("判断模块", "默认", "规则")          # 谁定的：判断模块答的 / 判断模块答不出时的默认项 / 固定的规则（事件表、商店按分值）


def _fixed(fields: tuple[str, ...], data: dict[str, Any]) -> dict[str, Any]:
    missing = [k for k in fields if k not in data]
    extra = [k for k in data if k not in fields]
    if missing or extra:
        raise ValueError(f"记录的字段不对：缺 {missing}，多 {extra}")
    return {k: data[k] for k in fields}


def battle(**data: Any) -> dict[str, Any]:
    """一场战斗打完后的记录（每次重打各记一条）。结果：True 赢 / False 输。"""
    return _fixed(BATTLE_FIELDS, data)


def choice(**data: Any) -> dict[str, Any]:
    if data.get("种类") not in CHOICE_KINDS or data.get("谁定的") not in DECIDERS:
        raise ValueError(f"选择记录的种类或「谁定的」不认识：{data.get('种类')} / {data.get('谁定的')}")
    return _fixed(CHOICE_FIELDS, data)


def restart(**data: Any) -> dict[str, Any]:
    return _fixed(RESTART_FIELDS, data)
