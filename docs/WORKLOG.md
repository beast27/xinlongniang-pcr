# 工作记录（dafeiyu 分支）

> 每次提交一行一条：做了什么、为什么、是否移植上游（注明版本/提交）。最终据此汇总 V1.4 的 CHANGELOG。

## 2026-12-10

- `9001ca3` **7.4 空答案 fail-fast**：`RunState.no_answer` 标记「因判断模块给不出队而撤退」；撤退文案改用真实 `f.reason`；`Session` 连续 2 局给不出队即停（`NO_ANSWER_LIMIT`）。不涉及上游。
- `ad36084` **7.19(1/2) 视觉减状态**：`eyes.py` 不再用「不在账号」覆盖徽标读数；借来身份改由 `run.expected_borrowed`（不在账号 or `sim.request.below_npc`）派生，经 `ctx.services["expected_borrowed"]` 传给 `_plan`。单测无该服务时暂时回退旧判断，待第二半删除。不涉及上游。
- `2df4a80` **7.19(2/2) 删除借来状态机制**（12 文件，+70/−625）：
  - 删 `ListCard.borrowed/borrowed_read`、`TeamScreen.member_lent/member_lent_read`、`Eyes.unowned/account_units`、`_cid` 的 `lent/dual`、`_known_lent/_card_lent/_selected_member_lent/_observe_lending`、`Edit.lent/borrow_known/own_confirmed`、`cards.py` 的 `borrow_score/_blue/BORROW_*`；
  - 同一帧重复认到同一角色改为 `identity_ambiguous`（不点、定向重扫），不再拆成两张卡；
  - `depart/reward` 的 `join(borrowed=)` 改由 `expected_borrowed` 服务决定；`_plan` 的兼容分支删除；
  - 测试同步：删 9 个只测借来状态的用例与 2 个真实截图回放类（其前提已不存在），其余改用新构造。
  - 不涉及上游。
- `4762cbd` **B1 进最后一家店前早撤退开关**（默认开，界面带说明）：新增 `RunOptions.early_retreat`（`note` 即气泡文案）；`map._early_retreat_before_shop` 在区域 5、最后一列是首领的那家店前判断 `score_if_cleared(当前) + 3600 < 分数线` → 撤退，记 `early_retreat`；`tests/test_early_retreat.py` 3 例。不涉及上游。
- `6df5812` **7.16 刷开局依赖延迟**：`setup_env.ensure()` 不再无条件装刷开局组件（只装迷宫的 5 个包）；`tools/opening.main` 在第一次真正跑刷开局时调用 `setup()`。首次启动不再被 GitHub/PyPI 挡住。不涉及上游。
- `3d551c3` **7.18 账号保存带档案**：前端 `/api/account`、`/api/enhancements` 带上 `profile`；后台 `Launcher.save_profile()` 校验「请求档案 == 当前档案」，不符则拒绝并提示重开编辑器。不涉及上游。
- `3ebf1e6` **7.7/7.8/7.9**：`_stuck_keys` 改 `dict[键, 时间]` + `STUCK_TTL=600s`（`_is_stuck()` 统一判断）；`Judge.stop_precompute()` 的 `_work` 改 `acquire(timeout=5)`，拿不到就跳过清账；`pick_unit` / `_mark_like` 捕获 `_JudgeQueueTimeout` 退「选第一个认出来的」而不是把整局停掉。不涉及上游。
- **目标 A 编队兜底**：`MAX_REOPENS` 1→2；新增 `_degrade_final()`——区域 5 首领编队核对失败且成员栏有 5 个已确认角色时，直接用这 5 人开打（记 `team_degraded`），不再报废整局；其余情况在停下前写 `team_incident.json`（原因、区域、尝试次数、池子大小、名单）。新增 2 个单测。不涉及上游。
- **目标 B 移植上游 V1.15**（上游 `f38724d`）：`Device` 增加 `release()`（补发抬手）、截图 3 连败当场切 ADB/每分钟回切/`drain_notes`；`Runner` 增加 `release()`、`_wait_for_screen()`（每 10 s 重试，最多 3 分钟，等待不计入时间上限）；`tap_wait` 增加 `stuck` 三态与 `RELEASE_WAIT`，新增 `took()`；地图点格改用 `took()`；三选一新增 `_again()/_after()`（点了没走不记账、下一眼照上次选的再点），`Scratch.stuck_pick` 记录；状态页页签 `release=False`；`on_equip` 对「自动装备按不下去」先取消再开打。`test_opening_handoff` 的等待桩改为可调用。未移植：接管局+分数线的界面弹窗（仅提示文案，行为已一致）、`loop.no_line_note`。
- **目标 C 判断提速**：`choice._decisive()` + `relic_values` 早停——第一轮若领先第二名 > 3×TIE 直接返回，换队轮每轮后 > 2×TIE 也停；`search.piece_size()` 新增 `PIECE_SHARE=0.30`，一批不超过剩余预算三成（低性能档不再一批吃掉 5 秒）。判稳等待未改：现有实现已是「按钮对齐才点」，不是固定 2 秒。新增 `tests/test_judge_speed.py`。不涉及上游。
- **V1.4 收尾**：`__version__` 改 `1.4`；`CHANGELOG.md` 新增 V1.4 段（按本记录汇总，逐项标出是否移植上游）；`docs/AGENT-NOTES.md`、`docs/HANDOFF.md` 更新问题表状态、参数与「下一步」（V1.5 候选：实机验证、打 tag、B2 筛选项、7.17、7.20）。

- **运行环境根因（2026-12-10）**：DSH 沙箱把 `黎明界改` 工作区标成 Low 完整性，继承到程序目录、`新龙娘pcr.exe`、`runtime`、`ui-browser`，Windows 因而把程序当不可信：SmartScreen/未签名拦截 + 浏览器应用窗口白屏。修复：`icacls … /setintegritylevel "(OI)(CI)M" /T /C`；并在 `tools/portable_start.ps1` 启动前自检 Low→Medium（只改标签）。与 V1.4 代码无关；Codex 工作区不打此标签故未出现。
