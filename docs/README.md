# docs/ 索引

按「现在要不要照它干」分三类。新建文档请归到对应类别，历史态一律进 `archive/`。

## 当前规范（实现与文档冲突时以此为准）

| 文件 | 内容 |
|---|---|
| [`architecture.md`](architecture.md) | 仓库结构、统一更新引擎、发布流程的唯一权威文档 |
| [`fnnas-app-requirements.md`](fnnas-app-requirements.md) | fnOS 官方开发要求归纳（冲突时以官方为准） |
| [`add-app.md`](add-app.md) | 新增应用的脚手架与接入步骤 |
| [`p115assistant-strm-play-chain.md`](p115assistant-strm-play-chain.md) | p115assistant STRM 播放链权威说明与事故教训 |
| [`p115assistant-strm-remote-guide.md`](p115assistant-strm-remote-guide.md) | 外网自建反代播放指引 |

## 当前待办

| 文件 | 内容 |
|---|---|
| [`audit-open-items.md`](audit-open-items.md) | 2026-09-21 审计复核后的未修/待确认项（修一项删一条） |

## 参考与历史（全部在 `archive/`，只作留存，不要按它们核对现状或施工）

| 文件 | 状态 |
|---|---|
| [`archive/checkin-center-redesign.md`](archive/checkin-center-redesign.md) | 2026-09-22 重构方案稿，主体已落地（路由分组 / 积分 / 交互登录 / 账号运维）；`auth.js` 已放弃 |
| [`archive/checkin-ux-design.md`](archive/checkin-ux-design.md) | 2026-09-20 交互设计稿，P0 大部分落地、P2 扩展性已达成；朱印视觉方案后被推翻（现为绿色主题） |
| [`archive/migration-baseline.md`](archive/migration-baseline.md) | 2026-09-20 迁移基线快照，迁移已完成，文中数字均已失效 |
| [`archive/audit-20260921.md`](archive/audit-20260921.md) | 2026-09-21 全量审计快照（只读证据；未修项见 [`audit-open-items.md`](audit-open-items.md)） |

> 历史文档一律放 `archive/`；`docs/` 根只保留当前规范与当前待办，避免旧稿被当成现行规范。
