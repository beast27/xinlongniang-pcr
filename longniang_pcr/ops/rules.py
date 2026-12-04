"""工具不许越过的线（交接文档第 3 节），集中在这一个模块：护栏用的词、每条规矩怎么核对。

别的模块只从这里取，不各自再写一份。改这里的任何一条之前都要先问用户。

- 只看屏幕、只模拟触摸；只连 MuMu，没有 MuMu 自带的触控接口就不发触摸（device/device.py）。
- 战斗中除了打开全 SET 和四倍速，不点别的。
- 认不出的画面不动手；读字组件不可用、看不出画面上写了什么时不点。
"""
from __future__ import annotations

# 画面上出现这些字：马上停，交给人（不替玩家登录、不过验证、不碰付费）
BLOCK = ("密码", "验证码", "实名", "支付", "充值", "付款")
# 对话框里有这些字：像是要花东西的确认，「确认」绝不点
PAY_WORDS = ("宝石", "钻石", "购买", "扭蛋", "付费", "月卡", "礼包", "消耗")
# 换日、掉线后走回迷宫的路上，工具只点这几样（外加画面上一块没有按钮的安全位置）
RECOVER_TAPS = ("确认", "重试", "跳过", "关闭", "取消", "冒险", "黎明界迷宫")
# 撤退只走「撤退（无报酬）」；「结束确认」里要看到这句话才点确认
REFUND_LINE = "将返还迷宫通行证"
# 商店只用这种货币买
SHOP_COIN = "阿尔法金币"
# 战斗画面上允许点的两个按钮
BATTLE_TAPS = ("全 SET", "四倍速")


def _clean(text: str) -> str:
    return "".join(str(text or "").split())


def blocked_word(text: str) -> str | None:
    """画面上的字里有没有必须停下的词；有就返回那个词。"""
    t = _clean(text)
    return next((w for w in BLOCK if w in t), None)


def pay_word(text: str) -> str | None:
    """对话框上的字里有没有「要花东西」的词；有就返回那个词（这种对话框不点确认）。"""
    t = _clean(text)
    return next((w for w in PAY_WORDS if w in t), None)


def purchase_ok(price: int | None, have: int | None, left: int | None) -> bool:
    """商店的购买确认能不能点「确认」：持有数、买完剩的数都读得出来，差额正好等于商品价格。"""
    if price is None or have is None or left is None:
        return False
    return price > 0 and have - left == price and left >= 0


def passes_ok(before: int | None, after: int | None, cleared: bool) -> tuple[bool, str]:
    """一局结束回到迷宫首页时核对通行证张数。撤退回来不该变少；打通结算用掉 1 张。
    读不出来不算错（返回 True 和一句说明）；游戏按时间发的会让张数变多，也不算错。"""
    if before is None or after is None:
        return True, "通行证张数没读出来，没法核对"
    used = 1 if cleared else 0
    if after >= before - used:
        return True, f"出发前 {before} 张，现在 {after} 张"
    return False, f"出发前 {before} 张，现在只有 {after} 张，比应该的少"
