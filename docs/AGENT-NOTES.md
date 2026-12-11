# 新龙娘pcr · 代理工作笔记

> 给后续的 AI / 代理人。人类版见 [HANDOFF.md](HANDOFF.md)。
> 基线：`main` @ `64bdec0`（自述 V1.3，2026-12-09）。文中行号按该版本。

## 0. 速览

- 《公主连结》国服「黎明界迷宫（难度 5）」的 Windows 自动化工具：**只截图 + 只模拟触摸**（MuMu 渲染 IPC），不注入、不读内存、不抓包。
- 每一场战斗派谁、每一道三选一选谁，都交给本机 **PCRCalculator**（HTTP `/simulate`）预算后决定。
- 一局约 30 分钟：5 层 31 格、约 6 场普通 + 6 场极难 + 2 个首领。
- 三层：`tools/`（入口/界面）→ `longniang_pcr/maze/`（页面状态机）→ `ops/`（感知与点击）+ `judge/`（决策）+ `sim/`（模拟器）。
- 最大成本项：编队（20~25%）、三选一/事件（21%）、战斗动画（22~28%）。

## 1. 环境与命令

| 用途 | 路径 |
| --- | --- |
| 源码仓库（git） | `...\黎明界改\xinlongniang-pcr-release` |
| 可运行副本（含 runtime/logs/data） | `...\黎明界改\xinlongniang-pcr` |
| 便携 Python 3.12（依赖已装） | `...\xinlongniang-pcr\runtime\python\python.exe` |
| 实跑日志 | `...\xinlongniang-pcr\logs` |
| 离线基线 / GPU 对照 | 工作区根 `maze-offline-audit.json`、`gpu-offline-benchmark.json` |

```powershell
$py = '...\xinlongniang-pcr\runtime\python\python.exe'
& $py tools\maze.py --spend --settle 49500      # 跑一局（参数=界面开关）
& $py tools\gui.py                              # 起界面
& $py -m unittest discover -s tests -p 'test_opening.py'
```

**判断一条日志是哪份代码**：`logs/maze-timing.jsonl` 每行带 `source_id`；跑 `from longniang_pcr import paths; print(paths.source_id())` 与之对比。当前三个指纹互不相同：V1.3 开发中间版 `f2e28d6b…`、HEAD `5d6406fe…`、可运行副本 `c52743c7…`（差一个 `account/scanpages.py`）。

**跑测试的两个坑**：① 当前 DSH 沙箱里 `TemporaryDirectory()` 建出的目录不可再写（`WinError 5`），会挂在 `test_opening_session`；换普通 `%TEMP%` 即可，**不是代码 bug**。② 完整 `discover` 无 per-test timeout，一个用例挂住就整体卡住。

## 2. 代码地图

```
tools/                 入口与外围（3.3k 行）
  gui.py               本地 HTTP + 浏览器界面（1195 行）；一次功能 = 一个子进程
  gui_page/            前端（450ms 轮询 /api/state）
  features.py          功能注册表；launcher.cs 是 exe 源码（无编译脚本）
  update.py            自更新（本仓库不启用）
  portable_start.ps1   便携启动；setup_env.py 依赖清单
  opening.py scan.py first_run.py reset.py export_report.py   各功能 CLI
  replay_audit.py gpu_compare.py  离线分析工具
longniang_pcr/         主体（103 文件、约 22.7k 行）
  maze/                页面状态机（team.py 1383 行最大）
  judge/               决策（judge.py 1612 行）
  sim/                 模拟器安装/启动/HTTP/缓存/热身
  ops/                 截图、点击、识别、拟人化、恢复
  account/             角色练度、扫描、档案
  ui/                  运行记录、统计、控制台
assets/pages/          页面与标记模板（pages.json + templates.npz）
data/                  faces.json（头像种子 1.4MB）、events.json、enemies.json、train/v3
tests/                 19 模块 148 用例
```

依赖方向：`tools/gui.py → tools/maze.py → maze/run.py（装配）→ session/loop → 各页面处理器 → runner → device`，旁挂 `judge → sim`、`eyes/cards/tiles`。

## 3. 一次运行的数据流

1. **装配** `maze/run.py:249-465`：读配置 → `RunOptions` → 账号 → GPU 准备 → 起/接模拟器并热身 → 设备 → `PageBook/Human/Runner` → 恢复、人手检测、头像库 → `Judge` → `table.build(*FLOWS)` → `Session`。
2. **外圈** `maze/session.py:297-360`：按排队表逐局 `_trip()`（125-179）；每局新建 `RunState`，可选刷开局，跑 `Loop`，记录小结。
3. **小循环** `maze/loop.py:109-180`：`observe()` 等到稳定页面 → 查 `PHASES` → 校验 stage 门控 → `observe_move` → 调 `Page.handle` → 返回 `LapResult`。
4. **看** `ops/runner.py:139-235`：连续两次同页才算数（0.25 s；地图 1.2 s）；未知画面等 20 s → 请人点 → 最多 1800 s → `Halt`。
5. **点** `ops/runner.py:325-382`：点前再看一眼；拟人化按下/抬手；记录 `held_ms`/`up`。
6. **设备** `ops/device/device.py`：截图走 MuMu `external_renderer_ipc.dll`（~10 ms），触摸同接口；ADB 仅截图兜底。
7. **收尾** `run.py:419-464`：关 judge/sim、存头像库、写 `summary.txt`、统计按压与判断用时。

战斗时序：`on_map` 点格 → `dlg_monster` 确认 → `battle_ready` → `team.on_team`（清空→扫名单→问 judge→点卡→核对→特别装备→开打）→ `battle` → `win`/`defeat`。输了且还有重试，`battle.on_defeat` 再问一次队。

## 4. 数据结构与不变量

| 结构 | 位置 | 要点 |
| --- | --- | --- |
| `RunState` | `maze/state.py` | `stage`(DEPARTED/INSIDE/CONFIRMED)、`area/col`、`hud`、`fight`、`roster/borrowed`、`moves`、`score_wins`、`settled`、`final_score` |
| `Fight` | 同上 | `kind`、`quest`、`teams`、`reserve`、`attempt`、`lost`、`result` |
| `Ctx` | `maze/loop.py:29-50` | 处理器拿到的一切 + `services`（跨步共享：`edit`、`boss_roster`、`opening_map`…） |
| `Page` | `maze/loop.py:55-60` | `handle` + `stage` 门控 + `same_limit` |
| `Edit` | `maze/team.py:44-84` | 编队进度：`phase`、`pool`、`selected`、`busy`、`queue` |
| `TeamAnswer`/`Choice` | `judge/answers.py` | `teams`/`predicted`/`defer_third`；`index` 0 基 |
| `Profile` | `profiles.py:18-29` | 每 B 服账号一份数据根 |

**硬规则**：

1. 没勾「使用门票」绝不点最终首领、绝不结算（`map._final_gate:749-754`）。
2. 撤退只走「撤退（无报酬）」。
3. 页面必须过 `stage` 门控；不该出现的页面 → `Halt`（`loop.py:144-147`）。
4. 失败/超时不进持久缓存（`simulator.py:629-634` 只写 `ok`）。
5. 坐标归一化 1280×720，模板阈值按该尺度写死。
6. 日志事件名是契约（`events.jsonl` ↔ `replay_audit.py` ↔ `ui/history.py`），改名要三处同改。

## 5. 参数

| 项 | 值 | 位置 |
| --- | --- | --- |
| 一局上限 | 1765 次点击 / 10340 s | `run.py:128-133` |
| 页面判稳 | 0.25 s（地图 1.2 s），轮询 0.22 s | `runner.py:37-40` |
| 判断时限 | 普通/极难/选择 5 s；首领 30 s；×0.9 收手 | `options.py:52-58`、`judge.py:50` |
| 每批模拟 | ≤1 s、≤剩余 85%、**≤剩余预算 30%**；首批 24、最多 96、最少 4 | `judge/search.py:30-53`、`judge.py:250` |
| 种子 | (666…670)，搜索用 666，前 3 名补 5 个 | `search.py:20` |
| 分数公式 | `2.0×(100×格 + 500×区 + 100×角色 + 200×遗物 + 100×普通 + 1000×极难 + 1500×首领)` | `score.py:15-17` |
| 估分假设 | 31 格（30+首领格）、5 区、2 首领 | `score.py:9-22` |
| 格子估值 | 普通 640 / 极难 2890 / 印记 600 / 遗物 400 / 事件 500 / 商店自动 / 未知 250 | `route.py:20-27` |
| 商店 | 4.4 金币/分；单店上限 13700；最后区域 `LAST_RATE=8` | `route.py:28-42`、`shoprules.py` |
| 重开/重试 | 重开 3（勾条件 20）；未达线 30 局；战斗重试 2 | `config.py:26-31` |
| 编队容错 | 重进 2 次、核对 3 轮；最终首领核对失败降级开打 | `team.py:36-37`、`team.py:214-238` |
| 下载 | 180 s 无成功即停；连续 5 个文件放弃即停 | `simulator.py:54`、`netwatch.py:35` |
| 日志 | 每类 3 份、768 MiB、运行摘要 200、战斗日志 8 MiB | `config.py:22` |

## 6. 判断层与模拟器

- 现场决策抢同一把 `judge._work`，吃不到按剩余预算等（`judge.py:1567-1569`）。
- 三套搜索：`quick_one`（现场）、`full_one`（后台/首领，组合 >2.5M 退 `big_one`）、`quick_boss/full_boss`（接力）。
- 搜索只用种子 666；前 3 名补 5 个种子。胜负分 `1+(90-用时)/90`，败按打掉比例；排序 `(最差关胜率, 中位分, 均值)`。
- 首领「能打死」= 各队独立伤害相加 ≥ 血量 ×1.15（`boss.py:25`）。估算，未按实战回填。
- 缓存 SQLite 键含程序身份/数据版本/账号指纹/关卡/队伍/遗物/金币/种子；只写成功结果。
- **空答案**（`TeamAnswer([])`）6 处：遗物编号没读出 `:325`、名单空 `:327`、缺关 `:332`、最终首领关卡未确认 `:337`、普通战无验证候选 `:411`、首领置信不足 `:567`、真没候选 `:445/:593`——**注意前 4 处是状态问题**。

## 7. 已定决策（不要再翻案）

| 议题 | 结论 | 依据 |
| --- | --- | --- |
| 估分常数 31/2 | **正确**，不改；30 格是「还没打首领」 | 两局逐分复算吻合（49,400 / 49,600） |
| 「±误差带」「每层提前撤退」 | **不做** | 估分在首领前精确，没有随机误差；加容差等于私自放宽用户设的分数线 |
| 33% 低分撤退 | **不是缺陷** | 最后一家店一店 +2,600~3,600 分，是边际（100~400）的 6.5~36 倍，提前无法判死 |
| 进店前早撤退开关 | **做，默认开**（界面气泡说明） | 条件 `score_if_cleared(当前) + 3600 < 分数线`；3600 是实战阈值，不保证被撤退的局都无法达标 |
| 无队伍/置信不足（`:411`/`:567`） | **fail-fast**：直接撤退，不补算、不硬打；连撤 2 次停 | 预测判负实测 0/4 胜；上游也从未修这条 |
| 视觉判「借来」 | **不做**。视觉只认人（头像）；借来状态由**角色库**派生（不在账号 or `below_npc`），只用于模拟与登记 | 游戏角色唯一，无「自有卡+借用卡并存」；账号更新滞后时任何猜测都会卡住 |
| 完整扫描练度 | **不做**（上游旧设计，已弃用） | 太耗时；改为只扫名单 + 用户手填。死代码保留不删 |
| 自动更新 | **不做**（个人自用） | 仅需改 README Fork 节那一句承诺 |
| 统计口径 | 上游 V1.16「只算结算局」**做成筛选项**（结算局 / 全部） | 由用户按需切换，不写死 |
| 败北提示 | 做：模拟预测赢却输 / 队里有身份没认全 → 提示「可能货不对板」 | 494 场里预测赢 490/490 全胜，反向信号极强 |

## 8. 已知问题

| # | 问题 | 状态 | 下一步 |
| --- | --- | --- | --- |
| 7.2 | 发布版本 | V1.5 | 历史标签不改；新版本按发布清单验收 |
| 7.3 | 编队身份核对兜底仍是「报废整局」（V1.3 重写后 4 局未复现） | ✅ V1.4 | 修订：重进 2 次 + 事故落盘，不用未验证阵容强打；待实机 |
| 7.7 | `simulator._stuck_keys` 进程级永久拉黑 | ✅ V1.4 | `STUCK_TTL=600s` + `_is_stuck()` |
| 7.8 | `Judge.close()`/`stop_precompute()` 抢锁无超时 | ✅ V1.4 | `acquire(timeout=5)`，拿不到跳过清账 |
| 7.9 | `pick_unit`/`_mark_like` 等锁超时未兜底 | ✅ V1.4 | 退「选第一个认出来的」 |
| 7.10 | 单批可达 96 场，吃掉 5 s 预算 | ✅ V1.4 | `PIECE_SHARE=0.30` 封顶 |
| 7.11 | 首领接力余量 1.15 偏乐观、用时外推 | 待做（低） | 用真实击杀秒 |
| 7.12 | token 在 URL、无 CSP | 记录 | 低危 |
| 7.13 | 选择题总把预算跑满（缓存命中也要 3.6~4 s） | ✅ V1.4 | `_decisive()` 早停（3×TIE / 2×TIE） |
| 7.14 | 依赖不锁版本 | 记录 | 见 §11 依赖 |
| 7.15 | 「扫描练度」不可达 = 设计选择 | 📌 关闭 | 仅清理模块说明（死代码保留） |
| 7.16 | 首次启动无条件装刷开局依赖（联网失败进不去界面） | ✅ V1.4 | 首次真正用刷开局时才 `setup()` |
| 7.17 | 停止/F12 链路缺口（前端不查返回值、watcher 起得晚、Stopped 不点取消） | 待做 | 目标 B 未包含，留下一版 |
| 7.18 | 多档案保存可能写错档案；头像库是项目级 | ✅ V1.4（保存） | 请求带 `profile` 并后台校验；头像库仍项目级 |
| 7.19 | 视觉用账号状态覆盖徽标（`eyes.py:342/350`） | ✅ V1.4 | 已按 §7 决策删干净（约 −600 行） |
| 7.20 | 「队伍已选中」的整卡变暗未利用（只有勾） | 可选 | 作勾的二次确认 |

> 7.1（不提供自动更新）、7.4（空答案 fail-fast）、7.5/7.6（估分与低分撤退）已作为决策关闭，见 §7。

## 9. 性能基线

一局 1800~2000 s：编队 375~469（20~25%，扫名单/点卡为主）、战斗 400~507（22~28%）、三选一/事件 374~403（21%，几乎全是固定等待：57 次×(2 s 判稳+4.5 s 判断)）、走图 228~253（13%）、商店 170~206（10%）、入口 40、刷开局 30~154、结算 22。

- 判断真实吞吐：高 153.9 / 中 99.9 / 低 29.4 场/秒（`perf.py` 的 `EQUIV` 注释）；`config.py:41` 的「110~130」过时。
- 后台预计算每局 CPU 200~274 s；首领决策单次 reply ≈22.5 s。
- 每局 700~850 张截图；PNG 编码 52 ms/张 vs JPEG 4.8 ms。
- 基线：13 局 / 7.9 h → 8 通关、4 低分撤退、1 中断；达标率 66.7%、1.008 局/h、每达标局 3571 s。

## 10. 测试

19 模块 148 用例，正常环境 `Ran 148 tests in 8.8s / OK (skipped=19)`。跳过的 19 个由 `LNPCR_BOSS_REPLAY_LOCAL`、`LNPCR_REPLAY_LOCAL`、`LNPCR_REPLAY_GPU` 控制（缺本机实跑素材）。冒烟子集（<1 s）：`test_opening`、`test_opening_handoff`、`test_relic_timeout`、`test_final_boss`、`test_experimental_speed`、`test_upstream_gameplay`。

## 11. 上游与仓库

- 上游 `bwxnQAQ/xinlongniang-pcr` 已到 **V1.17**（V1.13→V1.17 未触及 `judge/*` 与 `battle.py`）：
  - V1.14 遗物读星（已移植）
  - V1.15 抬手补发 + 截图降级/回切 + 自动装备按不下去 + 接着打弹窗（**V1.4 已移植**，上游提交 `f38724d`；弹窗文案与 `loop.no_line_note` 未跟，行为已一致）
  - V1.16 统计只算结算局（未跟；本仓库做成筛选项，**筛选项前端待接**）
  - V1.17 编队提速（名单复用/成员栏直接下场/角色加入>4 人滚动，作者实测省 ~1.8 min/局）（未跟，且与本仓库路线冲突）
- 分支：`main` + `experiment/gpu-compare`（4 提交，独有 `-CompareMode`、`start_cpu_compare.cmd`、隔离试验目录；保留现状）。
- 标签：本地有 v1.1/v1.2/v1.3，**远端只有 v1.1/v1.2**（v1.3 是轻量 tag，`--follow-tags` 不会推）。
- 依赖（首次启动自动装）：
  - 基础 5 个：`numpy、opencv-python、psutil、onnxruntime、rapidocr`（`setup_env.py:17`）。与代码 import 一致；`ocr.py:138-140` 对旧名 `rapidocr_onnxruntime` 有回退。
  - 刷开局 7 个：`setuptools、msgpack、pycryptodome、requests、pydantic、UnityPy、SQLAlchemy`，装到独立 target（`opening.py:92-99`）；**V1.4 起改为第一次真正用刷开局时才装**（`tools/opening.main` 调 `setup()`）。
  - GPU：`ops/gpu.py` 在**迷宫开始时**按需 pip 安装（DirectML / CuPy）到 `runtime/gpu/`，失败回退 CPU；**GUI 勾选时不检查也不下载**（`gui.py` 无 GPU 引用）。
  - 无版本锁；`--only-binary=:all:` 在部分环境会失败（有回退）；`deps_ok.json` 只按 import 名判断，版本不兼容发现不了。
- 三份未入库的实验产物：`maze-offline-audit.json`、`gpu-offline-benchmark.json`、`.ui-replay/`（`fixture.cjs` 无头浏览器验证统计面板，产物 `PASS dates guild aggregate layout 2/1`）。**按维护者决定，仓库结构保持现状，不搬入。**

## 12. 下一步

**当前分支**：`dafeiyu`（大肥鱼版，2026-12-10）。V1.4 的改动已全部提交（`git log main..dafeiyu`）：

| 提交 | 内容 |
| --- | --- |
| `9001ca3` | 7.4 空答案 fail-fast |
| `ad36084` | 7.19(1/2) 视觉减状态 |
| `2df4a80` | 7.19(2/2) 删除借来状态机制（−625 行） |
| `4762cbd` | B1 进最后一家店前早撤退开关 |
| `6df5812` | 7.16 刷开局依赖延迟 |
| `3d551c3` | 7.18 保存带档案 |
| `3ebf1e6` | 7.7/7.8/7.9 小修 |
| `ea0bf8d` | 目标 A 编队兜底 |
| `a4868c2` | 目标 B 移植上游 V1.15（`f38724d`） |
| `a18ef79` | 目标 C 判断提速 |

**V1.5 候选（按优先级）**：

1. **实机跑批验证 V1.4**：重点看 `team_degraded`、`early_retreat`、`release_extra`/`choice_stuck`、`screen_lost`/`screen_back`、`equip_auto_dead` 这几类事件是否出现、是否救回了局；`test_normal_team_timeout`、`test_maze_offline_acceptance`、`test_profiles_history`、`test_sim_resource_watch` 需要在普通终端补跑（本沙箱 `TemporaryDirectory` 不可写）。
2. **发版收尾**：打附注 tag `v1.4` 并推远端；README 的 Fork 版本说明同步。
3. **B2 统计筛选项**：数据层已按「结算局/全部」预留，前端筛选与说明未接。
4. **7.17 停止链路**：前端不查停止返回值、watcher 起得晚、`Stopped` 不点取消。
5. **7.20（可选）**：整卡变暗作勾的二次确认。
6. **上游 V1.16/V1.17 评估**：V1.16 统计口径（已决定做筛选项）、V1.17 编队提速（与 7.19 后的识别路线有冲突，需单独立项）。

**已知未移植**：V1.15「接着打 + 分数线」的界面弹窗与 `loop.no_line_note`（仅提示文案，行为已是不看分数线直接打）。

## 13. 术语

出发/门票（通行证）、刷开局（AutoPCR 重掷）、极难/普通、印记（3 名角色）、遗物（系列+星级）、阿尔法（强化树+金币）、特别装备（队伍 3→2→1 倒装）、热身（预读资源）、判断模块（judge）、档案（profile）、接着打（resume，不估分）、排查包、F12。

> V1.4 后续修订：早撤退仍默认开且阈值 3600 不变。难度 5 的顶配 9 件遗物＋6 名新角色是 4800 分，很难达到。只把 3600 当实战取舍。验收优先看每小时达标结算数（计入重打、撤退和恢复等待）、关底进格到结算墙钟、默认选择率和首战胜率。

### V1.5 后续补丁索引（维护者先读）

以 [WORKLOG 的 V1.5 维护记录](WORKLOG.md#v15-维护记录) 覆盖上面仅描述标签版本的条目。关键测试入口：`python -m unittest discover -s tests`；单独回归 `test_v14_review.py`（冷启动、档案、未知帧）、`test_team_identity_replay.py`（真异常处理链）、`test_defeat_training_hint.py`（确认结果和提示去重）、`test_post_tap_poll.py`（虚拟时钟、ADB/单步节奏、补点门槛）。截图提速尚无相同设置的实机 A/B 数据；旧日志回放缺文件应列为未验证，不要拿新增测试替代。

- 最终首领继承的二、三队：只在确认队号且占位连续靠右时批量清末槽；第三层首领和保险队策略不动。看发出、复核、整段三种日志事件：final_team_clear_presses、final_team_clear_verify、final_team_clear。测速从首次切二队到清队结束。
- 关底门票确认用 final_ticket_prompt；仅当前局许可有效。金箱用 settlement_initial_gold 和 game_summary.initial_gold_chests；null 表示证据不足，不按 0 聚合。测试入口：test_final_clear_series.py、test_final_ticket.py、test_settlement_loot.py。
