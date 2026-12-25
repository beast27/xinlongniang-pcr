# 黎明界改

Fork 自 [bwxnQAQ/xinlongniang-pcr（原项目 README）](https://github.com/bwxnQAQ/xinlongniang-pcr/blob/main/README.md)，由 [beast27](https://github.com/beast27) 维护。

<p align="center"><img src="assets/logo_256.png" width="160" alt="黎明界改"></p>

《公主连结》国服黎明界迷宫自动化工具。

自动走图、选人、编队、战斗和购买遗物。通过 [PCRCalculator](https://github.com/cc004/PCRCalculator) 模拟战斗，选择合适的队伍。

## 主要功能

- **自动迷宫：** 自动完成普通战斗、极难战斗、首领战和奖励选择。
- **刷开局：** B 服支持按首领、地图路线和特殊格子筛选开局。
- **角色管理：** 扫描持有角色、编辑练度、管理特别装备和账号强化。
- **多账号：** 分别保存角色资料、运行设置和成绩。
- **门票与刷分：** 自设分数线。未勾选使用门票时，最终首领前会再次询问。
- **性能设置：** 限制模拟占用的 CPU 核心数。可开启快速模式，减少重复模拟和换队。
- **统计：** 查看通关时间、分数、首领和初始金箱数量。

## 使用环境

- Windows 10 / 11（64 位）
- MuMu Windows 版，1920×1080，开启 ADB 调试
- 《公主连结》国服（目前验证难度 5）
- PCRCalculator（可在工具内下载，也可导入已有安装）

普通打图不需要绑定 B 服账号。只有刷开局需要登录 B 服。

## 快速开始

1. [下载 ZIP](https://github.com/beast27/xinlongniang-pcr/archive/refs/heads/main.zip)，完整解压，双击 `新龙娘pcr.exe`。
2. 打开「模拟」，安装或导入 PCRCalculator，等待就绪。
3. 打开「角色与练度」，登记持有角色和实际练度。
4. 在游戏迷宫设置中关闭「角色加入动画」，返回迷宫首页。
5. 选择公会、局数和门票设置，点击「开始」。已有一局未完成时，点击「接着打」。

首次启动需要联网下载组件。首次热身可能较慢，请耐心等待。

## 使用说明

- **[完整使用指南](docs/USER_GUIDE.md)**：安装、升级、刷开局、性能设置和常见问题。
- [更新记录](CHANGELOG.md)：各版本的功能变化和开发状态。
- [版本标签](https://github.com/beast27/xinlongniang-pcr/tags)：选择对应版本下载。

当前版本为 V1.5.4。快速模式默认关闭，可按需开启。

使用自动化工具有账号处罚风险。验证码、实名验证和支付需要自行处理。分享日志或截图前，请检查个人信息。

## 来源与许可

- 本项目基于 [上游 V1.0](https://github.com/bwxnQAQ/xinlongniang-pcr/tree/6c86438cfabb5a5f21caa84c057358974927c026)，保留原作者署名。上游基线未声明仓库级许可证。
- 战斗模拟使用 [PCRCalculator](https://github.com/cc004/PCRCalculator)，遵循其 [MZQ Noncommercial and Source-Sharing License 1.0](https://github.com/cc004/PCRCalculator/blob/master/LICENSE)。仓库不重新打包该程序。
- 刷开局使用 [AutoPCR](https://github.com/cc004/autopcr/tree/da44af773c03064f22b56c06288e9f9a93dea695)，遵循 [CC BY-NC-SA 4.0](https://github.com/cc004/autopcr/blob/da44af773c03064f22b56c06288e9f9a93dea695/LICENSE)。
- 其他组件遵循各自的许可。上游改动来源见[上游改动来源](docs/history/RELEASE-DETAILS.md)。
