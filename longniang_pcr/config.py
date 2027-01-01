"""设置：config/settings.json。界面上没有的细项才在这里；默认值只在这个文件里定义一次。

文件不存在或缺项时用默认值；随版本发的 settings.example.json 由 default_file_text() 生成。
界面上的选项（公会排队、使用门票、重开选项……）不在这里，见 options.py。
"""
from __future__ import annotations

import json
import threading
from typing import Any

from longniang_pcr import paths, profiles

PROFILE_KEYS = {"maze", "judge", "account", "limits", "human", "detail_output"}
_PATCH_LOCK = threading.RLock()
SIM_CACHE_DEFAULT_MIB = 2048
SIM_CACHE_MIN_MIB = 256
SIM_CACHE_MAX_MIB = 16384


def validate_sim_cache_limit_mib(value: Any) -> int:
    """Strict JSON integer for explicit user changes; no coercion or clamping."""
    if type(value) is not int or not SIM_CACHE_MIN_MIB <= value <= SIM_CACHE_MAX_MIB:
        raise ValueError(f"模拟缓存容量必须是 {SIM_CACHE_MIN_MIB}～{SIM_CACHE_MAX_MIB} MiB 的整数")
    return value


def sim_cache_limit_mib(cfg: dict[str, Any]) -> int:
    """Old and manually edited settings must not prevent startup."""
    try:
        return validate_sim_cache_limit_mib(cfg.get("sim_cache_limit_mib", SIM_CACHE_DEFAULT_MIB))
    except ValueError:
        return SIM_CACHE_DEFAULT_MIB


def _validated(cfg: dict[str, Any]) -> dict[str, Any]:
    valid = sim_cache_limit_mib(cfg)
    raw = cfg.get("sim_cache_limit_mib", SIM_CACHE_DEFAULT_MIB)
    if type(raw) is not int or raw != valid:
        print(f"  ! 模拟缓存容量设置无效，使用默认 {valid} MiB")
    return {**cfg, "sim_cache_limit_mib": valid}


DEFAULTS: dict[str, Any] = {
    "stop_key": "F12",                 # 紧急停止键：F1～F12、PAUSE、END、HOME
    "sim_cache_limit_mib": SIM_CACHE_DEFAULT_MIB,
    "keep_awake": True,                # 运行期间不让电脑自己睡眠
    "notify": True,                    # 等待人工协助的右下角通知（兼容旧设置）
    "notify_end": None,                # 结束通知：None 兼容已有 notify；界面修改后独立保存布尔值
    "detail_output": False,            # 窗口里写多细：False 只写干了什么；True 连点在哪个坐标都写（log.txt 里永远是全的）
    # 自动跑的时候玩家自己动手点了模拟器：先停手，等停够 quiet 秒再接着来。match = 模拟器窗口的程序名或标题里带的字
    "hands": {"on": True, "quiet": 12, "match": ["mumu", "nemu"]},
    "logs": {"keep_laps": 3, "lap_mib": 768, "battle_mib": 8, "keep_runs": 200, "full_shots": False},  # 0 关闭对应限制
    # unknown_timeout：认不出的画面先等多少秒；unknown_wait：请玩家手动点过去以后最多再等多少秒（0 = 不等，直接停）
    "limits": {"max_taps": 60, "max_seconds": 600, "unknown_timeout": 20, "wait_timeout": 90, "unknown_wait": 1800},
    "maze": {
        "defeat_retries": 2,           # 一场战斗打输以后最多换队重打几次，再输就撤退重开
        "start_coins": 5000,           # 开局时手里的阿尔法金币（选开局三人时地图还没出来，读不到；只影响按金币算的两件公会遗物）
        "battle_timeout": 300,         # 一场战斗最多等多少秒（首领战派几队就乘几）
        "max_restarts": 3,             # 最多重开几次
        "max_restarts_reroll": 20,     # 勾了任何一个重开选项时最多重开几次
        "settle_max_tries": 30,        # 勾了「使用门票」又定了分数线：最多允许这么多局没到分
        "unknown_event": "first",      # 没见过的事件："first" 选第 1 项往下走，"ask" 停下交给玩家
        "slot_bet": False,             # 老虎机赢了第一把以后的「再较量一次！」押不押
        "route_values": {},            # 改某种格子的分值，例 {"event": 550}；不写的用 route.TILE_VALUES
        "shop": {"buy": True, "max_rate": 5.0, "refresh_max": 600},
        "rest_between": [20, 60],      # 连续打几局时，局与局之间歇多少秒（在这两个数之间随机）
        "idle": False,                 # 自动跑的时候偶尔发呆
        "relaunch": True,              # 游戏闪退或卡死时替玩家重新启动游戏再走回迷宫
        "difficulty": 5,               # 打的是哪个难度（模拟按这个难度算；只核对过难度 5）
    },
    # 判断模块：每类问题的时限（秒）。迷宫战热起来以后每秒约算 110～130 场（2026-12-02 在你电脑上测的）
    # 快速判断一律 5 秒（用户 2026-12-03 10:21：「快速判断是五秒」；原来是龙娘pcr2 的旧数 普通 3 / 首领 10）
    "judge": {"seconds": {"开局": 5, "普通战斗": 5, "极难战斗": 5, "首领战": 5, "选遗物": 5, "选人": 5, "印记": 5, "事件": 5},
              "boss_teams": 3,                           # 首领战最多派几队接力
              "background": True},                       # 等待的空闲时间在后台提前算接下来要打的关
    # PCRCalculator 的模拟程序。server_dir：它的 server 文件夹（或者装它的文件夹）；不写 = 首次设置时下载的那一份
    # persistent_data_path：程序目录内的自定义缓存位置，默认 runtime/pcrcalc_data。
    "sim": {"server_dir": "", "port": 18200, "persistent_data_path": "", "ready_timeout": 900},
    # 账号数据里扫不到的：阿尔法强化（黎明界的强化树）这一版还不扫，全部点满了就写 true
    "account": {"alpha_all": False},
    "human": {},                       # 想改拟人化参数就写在这里，名字见 human.py 的 HumanParams
}


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def default_file_text() -> str:
    """设置示例和「重置到初始状态」使用的默认内容。"""
    return json.dumps(DEFAULTS, ensure_ascii=False, indent=2) + "\n"


def _read(f) -> dict[str, Any]:
    if not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as e:
        print(f"  ! {f.name} 读不了（{type(e).__name__}: {e}），这次先用默认设置")
        return {}


def load(profile: profiles.Profile | None = None) -> dict[str, Any]:
    profile = profiles.current() if profile is None else profile
    shared = _read(paths.PROJECT_ROOT / "config" / "settings.json")
    if profile.key == profiles.LEGACY:
        return _validated(_merge(DEFAULTS, shared))
    common = {name: value for name, value in shared.items() if name not in PROFILE_KEYS}
    local = _read(profile.root / "config" / "settings.json")
    return _validated(_merge(_merge(DEFAULTS, common), {name: value for name, value in local.items() if name in PROFILE_KEYS}))


def completion_notify(cfg: dict[str, Any]) -> bool:
    chosen = cfg.get("notify_end")
    return chosen if isinstance(chosen, bool) else bool(cfg.get("notify", True))


def diagnostic_settings(cfg: dict[str, Any]) -> dict[str, bool]:
    return {"notify_end": completion_notify(cfg), "full_shots": (cfg.get("logs") or {}).get("full_shots") is True}


def save_patch(patch: dict[str, Any], root=None, *, strict: bool = False) -> None:
    """把几项设置改掉（界面上换模拟程序的文件夹时用）：只改给的那几项，文件里别的不动。"""
    if "sim_cache_limit_mib" in patch:
        validate_sim_cache_limit_mib(patch["sim_cache_limit_mib"])
    with _PATCH_LOCK:
        f = (paths.PROJECT_ROOT if root is None else root) / "config" / "settings.json"
        try:
            cur = json.loads(f.read_text(encoding="utf-8-sig")) if f.exists() else {}
        except (OSError, ValueError):
            if strict:
                raise
            cur = {}
        if not isinstance(cur, dict):
            if strict:
                raise ValueError("现有 settings.json 不是对象，保留原文件。")
            cur = {}
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(_merge(cur, patch), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(f)
