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
PICK = "pick"                # 「更多选项」下半部分、和重开选项放在一起的：选遗物奖励只选高星（15:50 用户定）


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
                       note="每行一个公会和局数，打完一行再打下一行；成功打完才算一局。「刷分」= 让工具自己挑公会")
    spend: bool = _opt(False, "使用门票（不勾选则到最终首领前再询问）", "bool", remember=False)
    settle: int = _opt(0, "到多少分才结算（0 = 不看分数）", "int", lo=0, hi=99999)
    resume: bool = _opt(False, "接着打进行中的一局", "bool", remember=False)
    brush_before: bool = _opt(False, "每次开始前刷开局", "bool",
                             note="按当前排队任务的公会和「刷开局」的筛选条件刷难度 5，需要保存登录账号与密码")
    equip: bool = _opt(False, "编完队自动装备特别装备", "bool")
    keep_team: bool = _opt(False, "普通战斗不换队（提速）", "bool",
                           note="普通战斗首次挑战时，沿用已确认的五人队伍。可能影响得分，败北后照常换队重打，极难和首领战照常编队")
    fast_mode: bool = _opt(False, "快速模式（达标即停）", "bool",
                           note="普通战剩余80秒、极难70秒（好朋友X/蜂后60秒、美空50秒）；同阵容两支五种子达标队即停止搜索。"
                                "仍在当前关复验，普通不换队也不跳过验证。打得更快可多获金币；不继续追求极限最快可能降低金币和最终分数，首领及失败重打保留。")
    recover: bool = _opt(False, "换日 / 掉线后自己走回迷宫", "bool")
    shop_expected: bool = _opt(False, "商店按期望分数购买（V1.05）", "bool",
                               note="先扫完整批货，再比较购买、刷新和留钱的预期得分。关闭时沿用原有购买规则")
    early_retreat: bool = _opt(True, "进最后一家店前先算一次分", "bool",
                               note="进最后一个商店前，若预计通关分数加 3600 仍低于分数线，就提前撤退。3600 是取舍用的实战阈值，不是商店最高可能得分。"
                                    "想保留仍有机会达标的边缘局，可关闭此项。")
    high_star: bool = _opt(False, "选遗物奖励只选高星", "bool", group=PICK,
                           note="遗物三选一只在星数最高的几件里挑（挑哪件还是判断模块定）：高星的拿走了，商店更新出来的低星遗物更多，买起来更划算")
    perf: str = _opt(PF.DEFAULT, "性能档位", "choice", choices=PF.LEVELS, group=PERF, extra={"equiv": dict(PF.EQUIV)},
                     note="高 = 全部可用逻辑处理器；中 = 一半；低 = 八分之一；自定义 = 指定可用个数。部分 CPU 档优先级低于正常。"
                          "档位低了同样的判断时间算得少，想算得一样细就把判断时间放长（见下面那一行）；"
                          "另外每道选择题最少要算两百来场，低档只给 5 秒的话算不完，会用到 10 秒上下。跑完不改回，选了哪档就一直是哪档")
    custom_cpus: int = _opt(PF.cpu_count(), "自定义逻辑处理器", "int", lo=1, hi=PF.cpu_count(), group=PERF,
                              note="仅自定义档位生效，限制 PCRCalculator 进程可在哪些逻辑处理器运行；不设置固定 worker 数。")
    think: int = _opt(5, "判断时间（秒）", "int", lo=2, hi=120, group=PERF,
                      note="普通战斗、极难战斗、开局三人、选遗物 / 选人 / 印记 / 事件：每次最多想这么久（按九成收手）")
    boss_think: int = _opt(30, "首领判断时间（秒）", "int", lo=5, hi=600, group=PERF,
                           note="首领战（区域 3 首领、最终首领）每次最多想这么久（按九成收手）")
    gpu_acceleration: bool = _opt(False, "GPU 加速（实验性）", "bool", group=PERF,
                                  note="Windows 便携版。OCR 需要支持 DirectX 12 的显卡和驱动。编队搜索需要支持 CUDA 12 的 NVIDIA 显卡和驱动。"
                                       "首次启动迷宫需联网下载所需组件，完整安装请预留约 5 GB。任一项不可用会自动用 CPU。")
    experimental_speed: bool = _opt(False, "等待时预计算与快速编队（实验性）", "bool",
                                    note="利用战斗和走格的等待时间提前算印记及极难，按已核实的本局名单定向找人。"
                                         "首领的第三队仅为保险时，首战可只编两队，败北后补齐三队重打")
    marks1: bool = _opt(False, "第一层没有双角色格就重开", "bool", note="区域 1 第 2、4 列的两个印记格踩不全就重开", group=REROLL)
    shop2: bool = _opt(False, "第二层不能既绕开商店又经过极难就重开", "bool", note="区域 2 没有一条既不过商店、又经过极难的路就重开", group=REROLL)
    boss3: bool = _opt(False, "第三层首领一队过不了就重开", "bool", note="区域 3 首领只用一队，打满次数不过就重开", group=REROLL)
    ex4: bool = _opt(False, "第四层没有双极难就重开", "bool", note="区域 4 的两个极难没法都走到就重开", group=REROLL)
    opening_only: bool = _opt(False, "刷开局", "bool", remember=False, group="opening")
    opening_boss3: tuple[str, ...] = _opt((), "区域 3 首领", "bosses", group="opening")
    opening_boss5: tuple[str, ...] = _opt((), "区域 5 首领", "bosses", group="opening")
    opening_dual: bool = _opt(True, "首层能走到双角色格", "bool", group="opening")
    opening_perfect: bool = _opt(False, "完美开局", "bool", group="opening")
    opening_area2: str = _opt("任意", "区域 2 第 4 格", "choice", choices=("任意", "遗物", "商店"), group="opening")
    opening_area35: str = _opt("任意", "区域 3 / 5 第 3 格", "choice", choices=("任意", "遗物", "事件"), group="opening")
    opening_tries: int = _opt(20, "最多尝试（含首次）", "int", lo=1, hi=100, group="opening")
    opening_replace: bool = _opt(False, "允许放弃开始前已存在的一局", "bool", group="opening")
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
