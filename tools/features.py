"""功能清单：界面上有哪些功能、各自跑哪个脚本。功能用名字，不用数字编号；只在这里定义一次。

测试用的那一栏不在这里：它的清单在 tools/dev/test_items.py。正式版不带 tools/dev 这个文件夹，那一栏就自然没有了。
"""
from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from longniang_pcr.maze.options import RunOptions  # noqa: E402

TEST_ITEMS = Path("tools") / "dev" / "test_items.py"


@dataclass(frozen=True)
class Feature:
    key: str                         # 名字：界面、命令行、日志里都用它
    title: str                       # 按钮上的字
    desc: str                        # 一句说明
    script: str                      # 跑哪个脚本（相对项目文件夹）
    args: tuple[str, ...] = ()
    group: str = "other"             # main（最上面那一栏）/ other（「其他」）/ test（「测试」）/ hidden（不出按钮，界面自己调）
    confirm: str = ""                # 点之前要玩家确认的话；空着 = 不问
    sim: bool = True                 # 要不要模拟程序：要的话模拟程序没准备好（没下载、在准备、在热身、没接上）时不能开


MAZE = Feature("maze", "黎明界迷宫", "照排队表一局一局打；不勾「使用门票」只打一局，走到最终首领跟前停下",
               "tools/maze.py", group="main")
OPENING = Feature("opening", "刷开局", "筛选首领与首层路线，命中后保留地图", "tools/maze.py", group="hidden")
OTHERS: list[Feature] = [                       # 「其他」那一栏只有按钮，不带说明
    Feature("scan", "扫描持有角色", "根据编组列表的头像更新持有名单", "tools/scan.py",
            confirm="请把游戏停在「角色一览」。程序会打开「我的队伍编组」，取消选中底栏的全部角色，再滚动识别头像，最后点「取消」。扫完整轮后将覆盖本地持有名单，仍持有的角色沿用原练度。现在开始吗？"),
    Feature("scan_ex5", "扫描装备", "读取仓库里的 ★5 特别装备和词条", "tools/scan.py", args=("--ex5",),
            confirm="请先把游戏停在底部有导航栏的页面。扫描会读取仓库里的 ★5 特别装备和词条。现在开始吗？"),
    Feature("scan_enhancements", "扫描账号强化", "读取公主骑士强化、职能精通和阿尔法强化", "tools/scan.py", args=("--enhancements",),
            confirm="请先把游戏停在底部有导航栏的页面，或公主骑士强化页。扫描会更新读到的属性等级、技能、职能精通和阿尔法强化。现在开始吗？"),
    Feature("export", "导出排查包", "", "tools/export_report.py", sim=False),
    Feature("reset", "恢复初始状态", "", "tools/reset.py", sim=False,
            confirm="恢复初始状态会删掉这台电脑上工具自己存的东西：界面记住的选择、运行记录和截图、边打边学的头像、扫描写的账号数据、公会成绩。\n\n"
                    "游戏、模拟器、PCRCalculator 和这个项目的代码都不动。删了就找不回来，确定吗？"),
]


# 首次设置：没有做过的时候界面最上面出一栏「首次设置」，在那里点（照 V1.14；2026-12-02 用户定并进 V1.14 的几项检查）
FIRST = Feature("first_run", "首次设置", "检查运行环境、MuMu 和游戏内设置", "tools/first_run.py",
                group="hidden")
# 新龙娘pcr 自己的更新：没有按钮（2026-12-02 用户定：不要手动检查更新），打开界面时查到新版本弹窗，你点「更新」才跑
UPDATE = Feature("update", "更新新龙娘pcr", "下载新版本、检查、换上，换好了界面自己重新打开", "tools/update.py", args=("--yes",),
                 group="hidden", sim=False)


def test_items(root: Path = ROOT) -> list[Feature]:
    """测试那一栏的清单（只有开发用的文件夹在的时候才有）。"""
    path = root / TEST_ITEMS
    if not path.is_file():
        return []
    spec = importlib.util.spec_from_file_location("lnpcr_test_items", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod                 # 数据类要按模块名查回自己所在的模块
    spec.loader.exec_module(mod)
    return [Feature(group="test", **item) for item in mod.ITEMS]


def all_features(root: Path = ROOT) -> dict[str, Feature]:
    """现在能用的功能：脚本文件在的才算。"""
    feats = [MAZE, OPENING] + OTHERS + [FIRST, UPDATE] + test_items(root)
    return {f.key: f for f in feats if (root / f.script).is_file()}


def command(feature: Feature, opts: RunOptions | None, python: str, root: Path = ROOT) -> list[str]:
    """启动功能脚本；迷宫任务和刷开局共用迷宫入口。"""
    cmd = [python, str(root / feature.script), *feature.args]
    if feature.key in (MAZE.key, OPENING.key):
        cmd += (opts or RunOptions()).to_args()
    return cmd
