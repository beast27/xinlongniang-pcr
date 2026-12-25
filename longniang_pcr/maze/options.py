"""「黎明界迷宫」的选项：只在这里定义一次。界面、命令行、程序内部用同一个名字，默认值也只有这一份。

加一个选项 = 在 RunOptions 里加一个字段；界面的表单、命令行参数、存上次的选择都从字段的说明里生成。
重开选项默认都不勾（用户定的：「不合意就重开」一律由玩家自己开）。
"""
from __future__ import annotations

from dataclasses import dataclass, field, fields
import json
from pathlib import Path
from typing import Any

from longniang_pcr.maze import guilds
from longniang_pcr.ops import perf as PF

LAPS_MAX = 50
REROLL = "reroll"            # 「不合意就重开」那一组
PERF = "perf"                # 性能档位和判断时间那一组（2026-12-04 12:25 / 12:30 用户要的）；界面放在「更多选项」最上面（15:50 用户定）
PICK = "pick"                # 「更多选项」下半部分、和重开选项放在一起的：遗物只选最高星（15:50 用户定）


def _opt(default: Any, label: str, kind: str, remember: bool = True, lo: int = 0, hi: int = 0, note: str = "",
         group: str = "main", choices: tuple[str, ...] = (), extra: dict[str, Any] | None = None) -> Any:
    meta = {"label": label, "kind": kind, "remember": remember, "lo": lo, "hi": hi, "note": note, "group": group,
            "choices": list(choices), **(extra or {})}
    if isinstance(default, list):
        return field(default_factory=lambda: [list(x) for x in default], metadata=meta)
    return field(default=default, metadata=meta)


@dataclass
class RunOptions:
    queue: list = _opt([[guilds.SCORE, 1]], "公会排队", "queue",
                       note="按顺序完成各公会的局数，只计成功局。「刷分」自动选公会。")
    spend: bool = _opt(False, "使用门票（否则关底询问）", "bool", remember=False, note="关闭时在最终首领前询问是否用票。")
    settle: int = _opt(0, "结算分数线（0 = 不限）", "int", lo=0, hi=99999)
    resume: bool = _opt(False, "接着打", "bool", remember=False)
    brush_before: bool = _opt(False, "每局刷开局", "bool",
                             note="按队列公会和刷开局条件筛选难度 5。需保存账号和密码。")
    equip: bool = _opt(False, "自动穿戴 EX 装备", "bool")
    keep_team: bool = _opt(False, "普通战斗不换队", "bool",
                           note="普通战首战沿用已确认的五人队。可能影响得分，失败后换队。极难和首领不变。")
    fast_mode: bool = _opt(False, "高效模式", "bool",
                           note="每组敌人有两支队伍各通过五次达标模拟后停止常规搜索。剩余时间：普通≥80秒、极难≥70秒、好朋友X/蜂后≥60秒、美空≥50秒。"
                                "换层或名单、遗物变化后复验，不跳过普通战验证。可能少获金币、降低最终分数。首领与失败重打规则不变。")
    recover: bool = _opt(False, "换日 / 掉线后自动恢复", "bool")
    shop_expected: bool = _opt(False, "商店按预期得分购买", "bool",
                               note="扫描整批商品，比较购买、刷新和留钱的预期得分。关闭时沿用原策略。")
    early_retreat: bool = _opt(True, "最后商店前估分撤退", "bool",
                               note="用票且设置分数线时，预计通关分数加 3600 仍不达标则撤退。3600 是经验阈值，并非商店收益上限。"
                                    "关闭可保留冲分机会。")
    high_star: bool = _opt(False, "遗物只选最高星", "bool", group=PICK,
                           note="只从最高星级奖励中选择，留下更多低星遗物供商店购买。")
    perf: str = _opt(PF.DEFAULT, "性能档位", "choice", choices=PF.LEVELS, group=PERF, extra={"equiv": dict(PF.EQUIV)},
                     note="高：全部逻辑处理器；中：一半；低：八分之一；自定义：指定数量。部分档位降低进程优先级。"
                          "低档可延长判断时间，以保持搜索深度。"
                          "选择题有最低模拟量，低档可能超过时限。设置在本局结束后仍有效。")
    custom_cpus: int = _opt(PF.cpu_count(), "逻辑处理器数", "int", lo=1, hi=PF.cpu_count(), group=PERF,
                              note="仅自定义档位生效。限制可用逻辑处理器，不限制线程数。")
    think: int = _opt(5, "判断时间（秒）", "int", lo=2, hi=120, group=PERF,
                      note="普通、极难战斗及各类选择的判断时限（九成时间收手）。")
    boss_think: int = _opt(30, "首领判断时间（秒）", "int", lo=5, hi=600, group=PERF,
                           note="第三层及最终首领的判断时限（九成时间收手）。")
    gpu_acceleration: bool = _opt(False, "GPU 加速（实验性）", "bool", group=PERF,
                                  note="Windows 便携版。OCR 需 DirectX 12；编队搜索需支持 CUDA 12 的 NVIDIA 显卡。"
                                       "首次需联网，预留约 5 GB。不可用时自动回退 CPU。")
    experimental_speed: bool = _opt(False, "预计算与快速编队（实验性）", "bool",
                                    note="等待时提前模拟印记与极难，按已核实名单快速找人。"
                                         "首领第三队仅作保险时，首战可编两队；失败后补齐。")
    marks1: bool = _opt(False, "首层无双角色格则重开", "bool", note="区域 1 的第 2、4 列角色格必须都能到达。", group=REROLL)
    shop2: bool = _opt(False, "二层无法绕店打极难则重开", "bool", note="区域 2 路线须经过极难且避开商店。", group=REROLL)
    boss3: bool = _opt(False, "三层首领单队不过则重开", "bool", note="区域 3 首领只用一队，达到重试上限仍失败则重开。", group=REROLL)
    ex4: bool = _opt(False, "四层无双极难则重开", "bool", note="区域 4 的两个极难格必须都能到达。", group=REROLL)
    opening_only: bool = _opt(False, "刷开局", "bool", remember=False, group="opening")
    opening_boss3: tuple[str, ...] = _opt((), "区域 3 首领", "bosses", group="opening")
    opening_boss5: tuple[str, ...] = _opt((), "区域 5 首领", "bosses", group="opening")
    opening_dual: bool = _opt(True, "首层双角色格", "bool", group="opening")
    opening_perfect: bool = _opt(False, "完美开局", "bool", group="opening")
    opening_area2: str = _opt("任意", "区域 2 第 4 格", "choice", choices=("任意", "遗物", "商店"), group="opening")
    opening_area35: str = _opt("任意", "区域 3 / 5 第 3 格", "choice", choices=("任意", "遗物", "事件"), group="opening")
    opening_tries: int = _opt(20, "最多尝试（含首次）", "int", lo=1, hi=100, group="opening")
    opening_replace: bool = _opt(False, "允许放弃已有进度", "bool", group="opening")
    pause: int = _opt(0, "测试用：回到地图就停（1 = 这次打完一场以后；2 = 一到地图就停；3 = 同 1，另外每场开打前等你回答 y）", "int",
                      remember=False, lo=0, hi=3,
                      group="dev", note="只在测试版起作用（有 tools\\dev 文件夹）；界面不画这一项，测试时从接口传")

    # ---- 从字段说明里生成的各种写法 ----
    @classmethod
    def specs(cls) -> list[dict[str, Any]]:
        """每个选项一条 {key, label, kind, default, remember, lo, hi, note}：界面的表单照它画。"""
        blank = cls()
        specs = [dict(f.metadata, key=f.name, default=getattr(blank, f.name)) for f in fields(cls)]
        for spec in specs:
            if spec["key"] == "custom_cpus":
                spec.update(hi=PF.cpu_count(), default=PF.cpu_count())
        return specs

    def any_reroll(self) -> bool:
        return any(getattr(self, k) for k in REROLL_KEYS)

    def reroll_fields(self) -> list[Any]:
        """四个重开选项的字段（界面和开工前的说明照它列）。"""
        return [f for f in fields(self) if f.name in REROLL_KEYS]

    def laps(self) -> int:
        return sum(n for _g, n in self.queue)

    def judge_seconds(self) -> dict[str, float]:
        """判断模块每类题的时限（覆盖设置里的 judge.seconds）：首领战用「首领判断时间」，别的都用「判断时间」。"""
        out = {k: float(self.think) for k in THINK_KINDS}
        out["首领战"] = float(self.boss_think)
        return out

    def to_dict(self, remembered_only: bool = False) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self) if f.metadata["remember"] or not remembered_only}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "RunOptions":
        """从界面或存下来的选择读。不认识的键不要；值不对的用默认值。"""
        out = cls()
        out.custom_cpus = PF.cpu_count()
        for f in fields(cls):
            if f.name in (data or {}):
                setattr(out, f.name, _clean(f, data[f.name], getattr(out, f.name)))
        return out

    def to_args(self) -> list[str]:
        """→ 命令行参数（界面启动子进程时用）。和默认值一样的不写。"""
        blank, out = type(self)(), []
        for f in fields(self):
            v = getattr(self, f.name)
            if v == getattr(blank, f.name):
                continue
            if f.metadata["kind"] == "bool":
                out.append(f"--{f.name}" if v else f"--no-{f.name}")
            elif f.metadata["kind"] == "queue":
                out += [f"--{f.name}", queue_text(v)]
            elif f.metadata["kind"] == "bosses":
                out += [f"--{f.name}", ",".join(v)]
            else:
                out += [f"--{f.name}", str(v)]
        return out

    @classmethod
    def from_args(cls, argv: list[str]) -> tuple["RunOptions", list[str]]:
        """命令行参数 → (选项, 没用上的参数)。"""
        data, rest, i = {}, [], 0
        by_name = {f.name: f for f in fields(cls)}
        while i < len(argv):
            name = argv[i][2:] if argv[i].startswith("--") else ""
            negated = name.startswith("no-") and name[3:] in by_name and by_name[name[3:]].metadata["kind"] == "bool"
            if negated:
                name = name[3:]
            f = by_name.get(name)
            if f is None:
                rest.append(argv[i])
                i += 1
            elif f.metadata["kind"] == "bool":
                data[name] = not negated
                i += 1
            else:
                data[name] = argv[i + 1] if i + 1 < len(argv) else ""
                i += 2
        return cls.from_dict(data), rest


def queue_text(queue: list) -> str:
    return ",".join(f"{g}:{n}" for g, n in queue)


def load_enemies(data_dir: Path) -> dict[str, Any]:
    try:
        return dict(json.loads((data_dir / "enemies.json").read_text(encoding="utf-8")).get("enemies") or {})
    except (OSError, ValueError, TypeError):
        return {}


def opening_bosses(enemies: dict[str, Any]) -> dict[str, list[str]]:
    return {f"opening_{area}": [name for name, row in enemies.items() if row.get("where") == area]
            for area in ("boss3", "boss5")}


def parse_queue(value: Any) -> list[list]:
    """排队表：[["咲恋救济院", 3], ["刷分", 5]]，或者写成 "咲恋救济院:3,刷分:5"。认不出的公会、不是正数的局数那一行不要。"""
    rows = value
    if isinstance(value, str):
        rows = [part.replace("：", ":").split(":") for part in value.replace("，", ",").split(",") if part.strip()]
    out: list[list] = []
    for row in rows or []:
        if not isinstance(row, (list, tuple)) or not row:
            continue
        name = str(row[0]).strip()
        guild = guilds.SCORE if name == guilds.SCORE else guilds.canon(name)
        try:
            n = int(row[1]) if len(row) > 1 else 1
        except (TypeError, ValueError):
            continue
        if guild and n > 0:
            out.append([guild, min(n, LAPS_MAX)])
    return out


def _clean(f: Any, value: Any, default: Any) -> Any:
    kind, meta = f.metadata["kind"], f.metadata
    if kind == "bool":
        return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
    if kind == "int":
        if f.name == "custom_cpus":
            return PF.custom_count(value)
        try:
            return min(max(int(value), meta["lo"]), meta["hi"])
        except (TypeError, ValueError):
            return default
    if kind == "queue":
        return parse_queue(value) or default
    if kind == "choice":
        v = str(value).strip()
        return v if v in meta["choices"] else default
    if kind == "bosses":
        if isinstance(value, str):
            value = value.replace("、", ",").replace("，", ",").split(",")
        if isinstance(value, (tuple, list)):
            return tuple(dict.fromkeys(name.strip() for name in value
                                       if isinstance(name, str) and 0 < len(name.strip()) <= 80))
        return default
    return value


REROLL_KEYS = tuple(f.name for f in fields(RunOptions) if f.metadata["group"] == REROLL)
THINK_KINDS = ("开局", "普通战斗", "极难战斗", "选遗物", "选人", "印记", "事件")     # 「判断时间」管的这几类（首领战另算）
