# 上游改动来源

本项目基于 [bwxnQAQ/xinlongniang-pcr V1.0（6c86438）](https://github.com/bwxnQAQ/xinlongniang-pcr/tree/6c86438cfabb5a5f21caa84c057358974927c026)。以下是已采用或参考的上游更新。部分功能按本项目流程重新实现。

## V1.1 已实装的上游更新

| 功能 | 来源 |
| --- | --- |
| 商店期望分数策略 | [V1.05 · `f13d63d`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/f13d63dbcdb5a3e8cc08bb8ef69c9e1aff03e69a) |
| 商店成交确认 | [V1.05 · `f13d63d`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/f13d63dbcdb5a3e8cc08bb8ef69c9e1aff03e69a) |
| 自动特别装备设定 | [V1.05 · `f13d63d`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/f13d63dbcdb5a3e8cc08bb8ef69c9e1aff03e69a) |
| 阿尔法强化识别 | [V1.06 · `b116c04`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/b116c041d2497f5dfc2f8f448fc4594bdb695ee0) |
| 地图交叉假连线 | [V1.07 · `1afd2fc`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/1afd2fcbcc9e4d3534ac48231583ef7b72501f5e) |
| 普通战斗不换队 | [V1.08 · `8e2d47d`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/8e2d47d00b42b99ffcb426e2a1c0056df14d115f) |

## V1.2 已实装的上游更新

| 来源 | 改动 |
| --- | --- |
| [V1.09 · `0952e8f`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/0952e8f636419d1a78e9a5da1ca14ea7045eb032) | 修正 ★5 特别装备扫描入口，增加资源下载进度监控与超时停止。 |
| [V1.10 · `db724eb`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/db724eb780573de16eac9ce5df2b81721c37582d) | 三选一按按钮数和位置判稳，等待有上限。 |
| [V1.12 · `b0e1105`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/b0e1105c5abd8dd4cd9f3e06fa8982d829845a5c) | 难度 5 热身覆盖召唤、变身和遗物技能；识别卡住的模拟请求，Fork 按具体请求处理。 |
| [V1.12 · `7523ec5`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/7523ec586b1a77abb75d15fdebad8c27f82e94f7) | 全图扫描按列重试、重新定位，过滤错位列和首领右侧误识别。 |
| [V1.13 · `fc7276c`](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/fc7276c8823d15bb45dab39da81e7b5d59f5d42e) | 确认移动后再记步，地图找路失败时尝试补扫，已确认的连接错误可原地重试。 |

遗物星级处理此前已具备，对应 [上游 V1.14](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/f12f1045e804be6d6e36d8b691799ff468a0cb72)。

## 后续更新

- V1.4：[上游 V1.15](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/f38724d)，补抬手与备用截图。
- V1.5.1：[上游 V1.19](https://github.com/bwxnQAQ/xinlongniang-pcr/commit/4244d13966a3c8bebaa2dd08e950246248ba17f3)，参考其国服数据兼容思路。
- V1.5.4：[上游 Issue #2](https://github.com/bwxnQAQ/xinlongniang-pcr/issues/2) 第 5、6、7 项，根据本项目流程独立实现。

[返回更新记录](../../CHANGELOG.md)
