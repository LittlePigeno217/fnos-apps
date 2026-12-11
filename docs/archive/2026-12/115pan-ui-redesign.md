# 115 网盘助手 · 前端视觉重构（fnOS 原生风）

> **文档状态说明（2026-12-02，第三轮更新时补记）**
>
> 本次更新**误用整体写入覆盖了本文件**，导致 §1–§9（目标与前置认知、方案对比、方案 B 详细设计、风险与对策、手工回归清单、交付与部署、未决事项）的原文丢失。该文件一直处于 `generated/` 下且**未被 git 跟踪**，无法从版本库找回。
>
> 已经复原并保留的部分：
> - **§10 实施结果**——从当时的落盘脚本原文完整恢复（含 10.1–10.8 全部数据）。
> - **§11 视觉自查与优化**——按第二轮的实测数据重写，内容与当时一致（问题清单、指标对比、指纹）。
> - **§12 第三轮**——本轮新增，完整。
>
> §1–§9 属设计阶段材料；其中仍然生效的结论已经并入 §10.6（改动分类）、§10.7（行为差异）和 §11（自查清单）。原设计章节如需找回，只能从当时的会话记录或其他副本取。
>
> **对交付物的影响：无。** 代码（`index.html`）、截图、三集合与功能复查结果均未受影响。

---

## 10. 实施结果（方案 B，fnOS 原生风）

> 本章记录实际落地结果。与前面几章的"计划/建议"不同，这里的数据全部来自对**已落盘文件**的脚本核对与无头浏览器实测。

### 10.1 文件指纹

| 文件 | 字节 | 行数 | sha256 |
|---|---|---|---|
| `index.html`（旧 / HEAD `a088059`） | 200,986 | 4,937 | `47739e4842d3199cc639661717177d79c72e36f19110300b738557b3cb0d3cd9` |
| `index.html`（新） | **200,071** | **5,075** | `2d70b9cb9eaed7bd7d90fe450967c60985a854ec37115312cb11bba163008744` |
| `trimjs-web-app.js` | 37,931 | — | `681cf705a0c846362adb567ad2ea155d86cb8e9e92c88e465d682f221ab366b7`（**未变**） |
| `qrcode.js` | 56,694 | — | `18ae399f81182bc9de916e9c77b195df20cc58d6f2d55a62b085a299f1bf1780`（**未变**） |

- 新版比旧版少 915 B、多 138 行：CSS 更紧凑（去掉了暗色 token 与重复规则），但 HTML 增加了分段容器。
- 内联 qrcode 块（旧 1,066–3,363 行 / 新 1,151–3,448 行）**逐字节一致**（sha256 相同）。
- `generated/ui-backup/` 存放：`index.old.html`（基线）、`index.new.html`（新版副本）、两个自检脚本。**均未提交进仓库**。

### 10.2 机器对比（验收项 A）

脚本 `generated/ui-backup/ui-diff-check.py`，对基线文件与新版逐项抽取集合：

| 集合 | 旧 | 新 | 新增 | 删除 | 结论 |
|---|---|---|---|---|---|
| 元素 `id` | 122 | 122 | **0** | **0** | 完全相等 |
| `onclick` 引用的全局函数名 | 40 | 40 | **0** | **0** | 完全相等 |
| 后端 action / 接口路径字符串 | 38 | 38 | **0** | **0** | 完全相等 |

```
[元素 id] 旧 122 / 新 122 / 新增 0 / 删除 0 -> OK 差异 0
[onclick 函数] 旧 40 / 新 40 / 新增 0 / 删除 0 -> OK 差异 0
[后端 action] 旧 38 / 新 38 / 新增 0 / 删除 0 -> OK 差异 0
[section 计数] 旧 7 / 新 7
RESULT: PASS
```
（38 个 action 是唯一名集合，含 `qrcode`、`status`、`dirs_only` 等；此前文档写 37 是漏数，已更正。）

### 10.3 结构自检（验收项 B）

| 项目 | 要求 | 实测 |
|---|---|---|
| `<section>` 数量 | 恰好 7 | **7**（`tab-drive/upload/signin/link/settings/log/history`） |
| 除 pane 外不得有 section | 0 | **0**（分段容器全部用 `<div class="seg">`） |
| 21 个配置键 | 不增不减 | 20 个 UI 键全部在 DOM；`strm_intent_max_entries` 出现 **0 次**（按约定不暴露） |
| 6 条轮询 | 周期不变 | 见下表 |

| 轮询 | 周期 | 新文件 |
|---|---|---|
| 状态胶囊 `updateStatusCapsule` | 8,000 ms | 未变 |
| 日志 `pollLog` | 4,000 ms | 未变（仅渲染方式改） |
| STRM 删除状态 `refreshStrmDeleteStatus` | 5,000 ms | 未变（仅 STRM 页签激活） |
| 监听 `refreshWatchStatus` | 10,000 ms | 未变 |
| STRM 任务 `pollStrmJob` | 1,000 ms | 未变 |
| 扫码 `pollLogin(ms)` | 变间隔（3,000 ms 起，按后端返回调整） | 未变 |

### 10.4 语法与加载自检（验收项 C）

| 检查 | 方法 | 结果 |
|---|---|---|
| 应用 JS 语法 | `node --check`（抽出 70,649 B script 块） | **OK** |
| ESM 引导块语法 | `node --check`（`.mjs`） | **OK** |
| HTML 标签配对 | `html.parser` 全量解析 | 未闭合 **0**，闭合异常 **0** |
| CSS 大括号 | 计数 | 248 / 248 平衡 |
| 外链资源 | 扫描 `src=` / `href=` | **0 个**（仅 `./static/trimjs-web-app.js` 的 ESM import，宿主提供；另 1 个 `data:` SVG） |
| 内联 qrcode 块 | sha256 对比 | **一致** |
| 实际渲染 | 无头 Chromium 1440×1000 | 7 页签可切换；每次仅 1 个 pane 可见；7 个 pane 横向溢出均为 0；3 个遮罩层 `display:none`；侧栏 216×1000、内容区 1,160 px、无横向滚动 |

### 10.5 72 条功能自检（验收项 D）

- **结构存在：72 / 72 = 是**（脚本 `f-check.py` 逐条核对 id / 函数 / action / 常量）。
- **运行时行为：5 条已在无头 Chromium 中实测通过**（F-02 页签切换、F-57~F-60 日志轮询与筛选），**67 条标注"需人工验证"**——它们依赖 115 账号、NAS 宿主目录选择器或后端接口，本地无后端无法点验。F-03 的"单一 pane 可见"分支已实测，其余副作用仍需人工。

| 编号 | 结构存在 | 运行时行为 | 机器核对项 |
|---|---|---|---|

| F-01 | 是 | 需人工 | `brand-mark, brand-name` |
| F-02 | 是 | 已实测 | `tabs` |
| F-03 | 是 | 需人工（仅「单一 pane 可见」已实测） | `stopStrmJobPoll(true), stopStrmDeletePoll, loadMappings 等 9 项` |
| F-04 | 是 | 需人工 | `preventScroll` |
| F-05 | 是 | 需人工 | `appVersion` |
| F-06 | 是 | 需人工 | `hotfixMiniBtn, check_hotfix, apply_hotfix` |
| F-07 | 是 | 需人工 | `hotfixMiniStatus` |
| F-08 | 是 | 需人工 | `statusCapsule, capWatch, capUpload 等 4 项` |
| F-09 | 是 | 需人工 | `acctBtn, acctAvatar` |
| F-10 | 是 | 需人工 | `acctMenu, toggleAcctMenu` |
| F-11 | 是 | 需人工 | `acctLogin, openQr` |
| F-12 | 是 | 需人工 | `qrOverlay` |
| F-13 | 是 | 需人工 | `qrMethods` |
| F-14 | 是 | 需人工 | `qrCanvas, function renderQrCanvas` |
| F-15 | 是 | 需人工 | `pollLogin, check_login` |
| F-16 | 是 | 需人工 | `acctLogout, logout` |
| F-17 | 是 | 需人工 | `crumb` |
| F-18 | 是 | 需人工 | `driveTable, disk_list` |
| F-19 | 是 | 需人工 | `enterDir` |
| F-20 | 是 | 需人工 | `upBtn, goUp` |
| F-21 | 是 | 需人工 | `disk_delete` |
| F-22 | 是 | 需人工 | `driveEmpty` |
| F-23 | 是 | 需人工 | `mappingList, upload_mappings` |
| F-24 | 是 | 需人工 | `addMappingCard` |
| F-25 | 是 | 需人工 | `save_upload_mapping` |
| F-26 | 是 | 需人工 | `data-field="enabled"` |
| F-27 | 是 | 需人工 | `delete_upload_mapping` |
| F-28 | 是 | 需人工 | `srcOverlay, openSrcPicker` |
| F-29 | 是 | 需人工 | `targetOverlay, openTargetPicker` |
| F-30 | 是 | 需人工 | `function sweep, upload_sweep` |
| F-31 | 是 | 需人工 | `sweepState, cancelTaskBtn, task_cancel` |
| F-32 | 是 | 需人工 | `uploadFailuresBox, upload_failures, upFailList` |
| F-33 | 是 | 需人工 | `riskBar` |
| F-34 | 是 | 需人工 | `advUploadExt, uploadSaveBtn, mediaExtensions 等 11 项` |
| F-35 | 是 | 需人工 | `signinRange` |
| F-36 | 是 | 需人工 | `signinAutoHint` |
| F-37 | 是 | 需人工 | `checkinNow, checkin_now` |
| F-38 | 是 | 需人工 | `checkinEnabled, checkinNotify` |
| F-39 | 是 | 需人工 | `checkinTimeRange, saveSigninCfg` |
| F-40 | 是 | 需人工 | `strmList, strm_mappings` |
| F-41 | 是 | 需人工 | `save_strm_mapping, delete_strm_mapping` |
| F-42 | 是 | 需人工 | `data-act="pick-src", openTargetPicker()` |
| F-43 | 是 | 需人工 | `data-act="pick-tgt", openSrcPicker()` |
| F-44 | 是 | 需人工 | `runStrmSync, strm_sync` |
| F-45 | 是 | 需人工 | `strmJobCard, strmJobBar, strmJobCancelBtn 等 5 项` |
| F-46 | 是 | 需人工 | `strmOnceCard, strm_once, runStrmOnce` |
| F-47 | 是 | 需人工 | `strmBaseUrl, relayPortInput, strmIncremental 等 5 项` |
| F-48 | 是 | 需人工 | `strmReverseDelete, toggleStrmReverseDelete` |
| F-49 | 是 | 需人工 | `strmDeleteStatusLine, strm_delete_status` |
| F-50 | 是 | 需人工 | `strmConfirmBox, strm_delete_resolve` |
| F-51 | 是 | 需人工 | `strmReverseRetryBtn, strm_reverse_retry` |
| F-52 | 是 | 需人工 | `startStrmDeletePoll, stopStrmDeletePoll, setInterval(refreshStrmDeleteStatus, 5000)` |
| F-53 | 是 | 需人工 | `cfgEnabled` |
| F-54 | 是 | 需人工 | `cfgFeishuEnabled, feishuWebhook` |
| F-55 | 是 | 需人工 | `trustedOrigins` |
| F-56 | 是 | 需人工 | `appSaveBtn, testNotifyBtn, test_notify` |
| F-57 | 是 | 已实测 | `logBox, log_tail` |
| F-58 | 是 | 已实测 | `data-level` |
| F-59 | 是 | 已实测 | `data-type` |
| F-60 | 是 | 已实测 | `logCount` |
| F-61 | 是 | 需人工 | `historyBody, function refreshHistory` |
| F-62 | 是 | 需人工 | `hist-group, renderHistoryPage` |
| F-63 | 是 | 需人工 | `historyMoreBtn, HISTORY_PAGE` |
| F-64 | 是 | 需人工 | `clearHistory, history_clear` |
| F-65 | 是 | 需人工 | `conflictBlock, conflictTable, upload_conflicts 等 4 项` |
| F-66 | 是 | 需人工 | `refreshDrive, refreshHistory, refreshConflicts 等 4 项` |
| F-67 | 是 | 需人工 | `/app/p115assistant/action/, function refreshAuth` |
| F-68 | 是 | 需人工 | `function showToast` |
| F-69 | 是 | 需人工 | `function tint` |
| F-70 | 是 | 需人工 | `markDirty, clearDirty` |
| F-71 | 是 | 需人工 | `ENTER_SUBMIT` |
| F-72 | 是 | 需人工 | `@media (max-width: 860px), @media (max-width: 560px), @media (max-width: 380px) 等 5 项` |

### 10.6 改动分类：哪些是纯视觉，哪些动了结构

**纯视觉（只改 CSS，1–537 行全量重写）**
- 设计语言换成 fnOS 原生风：浅灰底 `#F4F5F7` + 白卡片 + 1px 边框 + 极浅阴影；圆角 12 px；系统字体优先。
- 主色由 115 朱红改为系统蓝 `#2E6BE6`（`--accent`），115 红只保留在侧栏品牌方块；`--ok/--danger/--accent-strong` 等变量名全部沿用（JS 里有 `var(--accent)` 引用）。
- 侧栏选中态改为浅蓝底 + 主色文字 + 3 px 左侧指示条；控件高度统一到 34 px（触控友好）。
- 移除暗色 token 块（按要求不做深色模式）。
- 新增全局兜底 `[hidden] { display:none !important }`（见 10.7-4）。
- 表格、统计卡、历史分组、徽标、开关、弹窗、Toast 全部重绘。

**DOM 结构（506–1,149 行重排，元素本身不变）**
- 每个 pane 内包一层 `.tab-stack`，按「状态条 → 主操作 → 内容 → 高级设置」分成若干 `<div class="seg">`。**没有新增任何 `<section>`**。
- 上传页：状态（`sweepState` + `watchStatus` + `riskBar`）提到最前，主操作（添加映射 / 立即上传全部 / 取消任务）独立成条，失败清单 + 映射列表归入内容区，`advUploadExt` 留在末尾。
- STRM 页：映射数/结果做成状态条，三个主操作独立成条，进度卡 + 临时生成卡 + 映射列表为内容区，两个 `<details>`（STRM 设置、高风险反向删除）在末尾。
- 设置页：拆成「应用」「连接与访问」两个 `settings-group`，保存/测试按钮单独成条（仍保持在表单末尾）。
- 日志页：13 个筛选按钮从单行硬挤改为独立筛选条（`log-filters`，窄屏可横向滚动），终端面板独立。
- 所有 `id`、`onclick`、`data-*`、`class`（JS 生成的 `pane/field-row/switch/track/hist-*` 等）**原样保留**。

**JavaScript（只动日志渲染）**
- 新增 `logLineKey()`、`logOverlap()`、`LOG_MAX_ROWS`、`logKeys`。
- `pollLog()` 改为增量：内容未变只更新计数；可对齐时只 append 新行并移除滚出窗口的旧行；筛选变化/首屏/截断时整块重建。
- `setLogFilter()` 增加清空 `#logBox` 的一行（避免过滤为空时残留上一筛选结果）。
- 其余约 1,500 行应用 JS、ESM 引导块、内联 qrcode 块 **0 改动**。

### 10.7 行为差异说明（上线前必须知道）

1. **日志 DOM 形态变化**：`#logBox` 内从"一整段文本 + `\\n`"变为"每行一个 `<span class="log-line">`"。视觉等价（等宽、深色终端、自动滚底），但若有外部脚本按纯文本读取 `logBox.textContent`，换行会消失。本应用内无此用法。
2. **暗色模式移除**：`prefers-color-scheme: dark` 块已删除。系统处于深色模式时，页面仍按浅色渲染（符合本轮需求）。
3. **修复 `riskBar` 的 hidden 失效**：旧版 `#riskBar` 带内联 `display:flex`，会覆盖 `hidden`，风控条在无风控时也占位。新版把布局移到 CSS，`hidden` 生效。
4. **补回 `[hidden]` 全局兜底**：旧版第 58 行有 `[hidden]{display:none!important}`；重写 CSS 时一度漏掉，导致三个遮罩层始终显示（无头截图发现）。已补回并纳入回归清单——**这是后续任何 CSS 改动的第一条红线**。
5. **3003 条 STRM 台账未加搜索/分页控件**：前端从不逐条渲染记录（只渲染映射卡 + 聚合计数），加搜索框/分页器属于新增功能，超出本轮授权。本轮只做了"列表化"呈现（映射卡分组、路径等宽、行高与对齐统一）。
6. **设置页保存按钮仍在末尾**：表单型页面的操作区放在末尾符合系统惯例，没有强行套用"主操作在前"的四段式。

### 10.8 投递

只需要替换 **1 个文件**：

| 仓库路径 | 安装后落位 | 动作 |
|---|---|---|
| `fnos/app/ui/index.html` | `www/index.html`（`ui/` 在安装后映射为 `static/`，页面内 import 为 `./static/trimjs-web-app.js`） | **替换** |
| `fnos/app/ui/trimjs-web-app.js` | `www/trimjs-web-app.js` | 不动（sha256 不变） |
| `fnos/app/ui/qrcode.js` | `www/qrcode.js` | 不动（sha256 不变，且页面未引用） |

- 热更新：`check_hotfix` 对比清单里只有 `index.html` 会变；`apply_hotfix` 后应用重启，浏览器刷新即可。
- 回滚：把 `generated/ui-backup/index.old.html` 覆盖回 `fnos/app/ui/index.html`（或 `git checkout -- fnos/app/ui/index.html`）。
- 本轮未连 NAS、未部署、未提交 git；工作树中只有 `index.html` 一处改动。
---

## 11. 视觉自查与优化（第二轮，纯 CSS）

> 用户反馈「还需要优化」但未给截图，因此这轮不靠猜：用无头 Chromium 注入 mock 数据把 7 个页签和 3 个遮罩全部渲染出来，逐页测量，再改，再测。

### 11.1 方法

1. `make-shot.py` 把 `index.html` 复制成临时页，在 `</body>` 前注入**仅截图用**的假数据（覆盖 `window.call`，含长文件名、长路径、300 行日志、60 条历史、3003 条 STRM 台账计数）。假数据不进入交付文件。
2. 无头 Chromium 逐页截图，同时用 `_review.html` 在 iframe 里跑测量脚本，输出结构化指标：每个页签的溢出元素、按钮高度集合、圆角集合、字号集合、行高、表格列宽、横向滚动宽度、遮罩尺寸。
3. 改完后同法再测一遍，逐项对比。

这一步的价值在于：**「不好看」是主观的，「行高 895px」是客观的**。

### 11.2 问题清单

| 编号 | 位置 | 现象（实测） | 改法 | 状态 |
|---|---|---|---|---|
| U-01 | 网盘 / 目录行图标 | 行内 `<span class="glyph">` 里的 SVG 没有宽高，被浏览器按容器宽度拉到 **869×869**，单行行高从 49 px 撑到 **895 px**，网盘页整体高 **3,291 px** | 补 `td .glyph svg { width:16px; height:16px }`，图标与文字补 8 px 间距 | 已修 |
| U-02 | 网盘 / 映射列表文件名 | 长文件名不截断，把表格撑到 1,664 px（容器 1,078），整表横向滚动；窄屏 1,578 px / 可见 325 | `span.name` 改 `inline-block` + 单行省略，`max-width: min(520px, 60vw)`，窄屏 50vw | 已修 |
| U-03 | 上传 / STRM 卡的等宽文本 | 长路径、pickcode 不换行，390 视口下溢出到 435 px | `span.mono { overflow-wrap: anywhere }` | 已修 |
| U-04 | 历史 · 上传冲突表 | 5 列全 `nowrap`，表宽 1,229 px（容器 1,082），桌面也要横滚 | 路径列、pickcode 列允许断行（`white-space:normal` + `overflow-wrap:anywhere`） | 已修 |
| U-05 | 全局圆角 | 同时存在 6 / 7 / 8 / 9 / 12 / 14 / 16 七档 | 收敛为 8（控件）/ 12（卡片、遮罩）/ 999（胶囊） | 已修 |
| U-06 | 全局字号 | 11 档，其中 11.5 / 12.2 / 12.5 / 13.5 是半像素值（1x 屏渲染不稳定） | 取整为 11 / 12 / 13 / 14 / 15 / 17 / 19 | 已修 |
| U-07 | 表格内的辅助文字 | `td` 13 px，但 `td .muted` 继承 14 px，辅助信息比正文还大，层级反了 | `td .muted { font-size:12px }` | 已修 |
| U-08 | 行内按钮 | `btn-mini` 26 px，日志筛选条又单独覆盖成 27 px；同排与 34 px 常规按钮不齐 | 统一 28 px，窄屏 30 px；删掉 27 px 的覆盖 | 已修 |
| U-09 | 表格对齐 | 表格首末列内边距 12 px，卡片内边距 16 px，表头比卡片标题多凸出 4 px | 引入 `--pad-x`（16 / 窄屏 12），卡片水平内边距与表格首末列共用 | 已修 |
| U-10 | 内容区 | `max-width:1160` 但未居中，右侧留白 49 px、左侧 24 px | `.content` 与 `.topbar` 同宽 `margin-inline:auto` | 已修 |
| U-11 | 历史 · 统计卡 | 卡片间距 10 px，其他分组都是 12 px | 改 12 px | 已修 |
| U-12 | 遮罩 | 关闭键 28×28、扫码方式按钮 28 px 高，窄屏触摸偏小 | 窄屏抬到 32 px | 已修 |
| U-13 | 网盘长列表 | `th` 写了 `position:sticky`，但表格外层没有独立滚动容器，整页滚动时表头跟着滚走 | 第二轮未改（涉及滚动交互，留给用户定） | **第三轮已改** |
| U-14 | 390 窄屏页签 | 7 个页签排成一行横滑，「日志 / 历史」要滑才能点到 | 第二轮未改（纯图标 vs 折两行，留给用户定） | **第三轮已改** |
| U-15 | 日志页 | 深色终端与整体浅色系统割裂 | 第二轮未改（分级色要重配整套色板，单列一轮） | **第三轮已改** |

合计 **15 项**：第二轮修 12 项，3 项留待用户拍板；三项在第三轮全部落地（见 §12）。

### 11.3 复查结果

```
id             old=122 new=122  消失=无  新增=无
on*处理器         old=42  new=42   消失=无  新增=无
后端action       old=41  new=41   消失=无  新增=无
<section> 旧=7 新=7 ；tab-* 页签 旧=7 新=7
轮询周期 ['1000','1500','4000','5000','8000','10000'] 一致
内联 qrcode 库 (56658, 18ae399f…) 完全一致
```

- 三集合差异**全为 0**；`<section>` 仍为 7。
- 72 条功能受影响 **0 条**。
- 最强证据：`</style>` 之后的全部 DOM 与约 1,500 行 JS，**sha256 完全一致**（162,188 字符逐字节相同）——这轮改的确实只有样式。

### 11.4 关键指标对比

| 指标 | 改前 | 改后 |
|---|---|---|
| 网盘页高度（14 行 mock） | 3,291 px | 749 px |
| 网盘表行高 | 895 px（长名行） | 49 px |
| 网盘表内容宽 / 容器宽（1440） | 1,664 / 1,078 | 704 / 1,078（无横滚） |
| 同上（390） | 1,578 / 325 | 325 / 325 |
| 上传冲突表（1440） | 1,229 / 1,082 | 1,082 / 1,082 |
| 横向溢出元素数（390） | 78 | 0（仅省略号元素自身） |
| 圆角档位 | 7 档 | 3 档 |
| 字号档位 | 11 档（含 4 个半像素） | 7 档整数 |
| 行内按钮高 | 26 / 27 | 28（窄屏 30） |

### 11.5 文件指纹

| 版本 | 字节 | 行数 | sha256 |
|---|---|---|---|
| 第二轮前 | 200,071 | 5,076 | `2d70b9cb9eaed7bd7d90fe450967c60985a854ec37115312cb11bba163008744` |
| 第二轮后 | 201,583 | 5,099 | `e6592d06abf1c16fbfbe208be2b68345e67d50c7be3327578c0fc4650e35119b` |

备份：`generated/ui-backup/index.v1.html`（第二轮前）、`index.v2.html`（第二轮后）。

### 11.6 截图

- `generated/ui-review/before/` — 改前 14 张（7 页签 + 3 遮罩 + 4 张 390 窄屏）
- `generated/ui-review/after/` — 改后同位置同尺寸 14 张
- `generated/ui-review/compare/` — 并排对比 4 张（网盘 / 上传 / 历史 / 窄屏网盘）
---

## 12. 第三轮：用户拍板的三项

### 12.1 三项怎么实现的

#### 12.1.1 网盘表头吸顶（页内滚动 + 吸附）

- **唯一滚动容器**：只给网盘列表的 `.table-wrap` 加 `overflow-y:auto` 与 `max-height`，页面本身不再产生纵向溢出（实测 `document.scrollingElement.scrollHeight - innerHeight = 0`）。滚动条只出现在表格这一层，页面滚动条不存在，不会出现两条互相打架的滚动条。
- **高度按真实剩余空间算**：`max-height: max(260px, calc(100dvh - 284px))`。284 = 顶栏 + 页面留白 + 两个状态条 + 内容区底部留白；`max()` 兜住极矮视口（窗口压到 300px 高时表格仍有 260px，不会塌成 0）。
- **吸附本体**：沿用原有的 `th { position: sticky; top: 0; background: var(--surface); z-index: 1 }`，没有新增包裹元素、没有新增 id。
- **边界感**：`border-collapse: collapse` 下 sticky 单元格的 border 不随吸附绘制，改用 **inset 阴影**做硬边界：`box-shadow: inset 0 -1px 0 #D5DBE3, 0 2px 3px -1px rgba(16,24,40,.07)`。一条 1px 实线 + 一层极轻投影，既有分隔又不糊。
- **性能**：吸顶只涉及一个 `th` 的合成层，行本身没有阴影/滤镜/`will-change`。1500 行实测滚动 400ms 内完成（含采样等待），无掉帧迹象。
- **细滚动条**：`scrollbar-width: thin` + WebKit 10px 圆角滑块，避免粗黑滚动条破坏留白。

#### 12.1.2 窄屏页签折两行

- 只在 `@media (max-width: 560px)` 生效（与既有移动断点一致）：`.nav` 从 `flex-direction:row + overflow-x:auto` 改为 `flex-wrap:wrap + overflow:visible`，按钮 `flex:1 1 auto; height:38px`。
- 390px 下自然折成 **4 + 3** 两行：第一行「网盘 / 上传 / 签到 / STRM」，第二行「设置 / 日志 / 历史」。第二行三个按钮被 `flex:1` 均分撑满，不留缺口。
- 点击区 38px（高于 36px 要求），`data-tab` 与点击逻辑一字未动。
- 桌面（≥861px）侧栏仍是单列竖排；561–860px 平板仍是单行横滑，未受影响。

#### 12.1.3 日志改浅色 + 重配 ANSI 分级色板

深底那套（`#f85149 / #d29922 / #7ee787 / #8b949e / #58a6ff`）是按深底调的高饱和亮色，直接搬到浅底会发飘、发糊，所以整套重配。

终端区域：底 `#F8FAFC`、文字 `#1F2937`、边框 `#E2E6EC`、标题栏 `#EEF2F6`。等宽字体、12px、行高 1.62、`pre-wrap` 全部保留。

分级色（对 `#F8FAFC` 的 WCAG 对比度，AA 要求 ≥ 4.5:1）：

| 用途 | 色值 | 对比度 | 说明 |
|---|---|---|---|
| 正文 | `#1F2937` | 14.03:1 | 近黑中性色 |
| 时间戳 | `#6B7280` | 4.62:1 | 最弱的一级，仍过 AA |
| 类型标签 | `#1D4ED8` | 6.41:1 | 深蓝，比原来的亮蓝压两档 |
| **ERROR** | `#B42318` | 6.28:1 | 深红 |
| **WARN** | `#B45309` | 4.80:1 | 深琥珀，不是浅橙 |
| **INFO** | `#475569` | 7.24:1 | 中性深灰 |

ERROR 与 WARN 靠色相拉开（红 hue≈5° vs 琥珀 hue≈28°），明度都压到足够深，浅底上不会糊成一片；INFO 刻意用中性灰，常态日志不抢注意力，靠 600 字重和方括号区分。

颜色改成 CSS 变量引用（`var(--log-error)` 等），色板集中在 `:root`，以后再调只动 CSS。JS 侧只换了颜色字面量，**逻辑零改动**。

### 12.2 自检结果

#### 12.2.1 红线复查（`verify.py`）

```
id             old=122 new=122  消失=无  新增=无
on*处理器         old=42  new=42   消失=无  新增=无
后端action       old=41  new=41   消失=无  新增=无
<section> 旧=7 新=7 ；tab-* 页签 旧=7 新=7
轮询周期 ['1000','1500','4000','5000','8000','10000'] 一致
内联 qrcode 库 (56658, 18ae399f…) 完全一致
应用脚本块 行级差异=4 行（2 删 2 增），均为日志配色
红线结论: 全部通过
```

`trimjs-web-app.js`（`681cf705…`）与 `qrcode.js`（`18ae399f…`）哈希未变；21 个配置键未增删；`strm_intent_max_entries` 仍未出现。

#### 12.2.2 吸顶行为（1500 行实测）

| 指标 | 数值 |
|---|---|
| 行数 | 1500 |
| 容器高 / 内容高 | 716 / 55163 px |
| 滚动到第 500 行后 `thTop - wrapTop` | **0**（正好吸附在容器顶） |
| 列宽 滚动前 / 后 | `[862, 84, 48, 74]` / `[862, 84, 48, 74]`（**无跳动**） |
| `th` computed position | `sticky` |
| 页面可滚动距离 | **0**（只有表格这一层滚动条） |
| 表头阴影 | `inset 0 -1px 0 #D5DBE3, 0 2px 3px -1px rgba(16,24,40,.07)` |

#### 12.2.3 窄屏页签（390×844 实测）

| 指标 | 数值 |
|---|---|
| 行数 / 行 y 坐标 | 2 行 / 53、97 |
| 7 个按钮是否全部可见 | 是（最右 365 ≤ 390，无越界） |
| 按钮高度 | 38 px |
| `nav.scrollWidth / clientWidth` | 355 / 355（**无横向滚动**） |
| 每行分布 | 4 + 3 |

#### 12.2.4 日志行为零回归

用脚本替换 `window.call` 的返回值，逐项驱动 `pollLog()` / `setLogFilter()`：

| 用例 | 期望 | 实测 |
|---|---|---|
| 首屏 300 行 | DOM 300 行、滚到底 | 300 / `bottom=true` ✓ |
| 增量追加（数据右移 5 行） | DOM 仍 300、末行最新、仍在底部 | 300、首行 `line-10`、末行 `line-309`、`bottom=true` ✓ |
| 窗口上限 | 不超 300 | 增量路径 300 ✓（见下方说明） |
| 筛选 ERROR | 只留 ERROR、计数同步 | 40 行、`显示 40/120 条`、`allErr=true` ✓ |
| 筛选切换后清空再 poll | 不残留上一筛选结果 | 切 WARN 后先 0 行（已清），poll 后 40 行 ✓ |
| 自动滚到最新 | `scrollTop+clientHeight ≥ scrollHeight` | 每个用例均为 true ✓ |

说明：`logKeys` 记录的是**过滤后的全量**，而 DOM 只保留最近 300 行。当返回条数超过 300（构造 400 行时）会走整块重建分支，而重建分支不做 300 行裁剪——这是上一轮就存在的既有逻辑，本轮未改。真实接口是 `log_tail?limit=300`，不会返回超过 300 条，因此线上不可达；记录在此以免以后误判。

除颜色外，日志相关 JS 与上一版**逐行相同**（4 行 diff = 2 删 2 增，全部是颜色字面量）。

#### 12.2.5 截图为证

`generated/ui-review/before3/`（16 张）与 `after3/`（16 张），同位置同尺寸：7 页签 + 3 遮罩 + 4 张 390 窄屏 + 2 张长列表（桌面 1500 行、窄屏 200 行）。

`generated/ui-review/send/` 是可直接转发给用户的四张并排对比（左 BEFORE、右 AFTER）：

| 文件 | 内容 |
|---|---|
| `01-网盘吸顶.png` | 1500 行列表，改后表头吸附在滚动位置 |
| `02-窄屏两行页签.png` | 390 宽，改前单行横滑 → 改后两行全可见 |
| `03-浅色日志.png` | 深色终端 → 浅底 + 新分级色板 |
| `04-网盘列表.png` | 常规 14 行列表（含长文件名截断） |

### 12.3 这一版相对上一版改了什么

**CSS（`<style>` 内，+46 行）**
- 新增 `--log-*` 五个日志语义色；`--term-bg/ink/muted/border` 四个变量由深色改为浅色值。
- `.term` / `.term-head` / `.term-body`：底色、标题栏、hover 底色改浅；等宽字体、字号、行高、`pre-wrap` 不变。
- 新增 `#tab-drive .table-wrap` 独立滚动容器（`max-height` + 双向 auto + 细滚动条样式）。
- 新增 `#driveTable thead th` 的 inset 边界阴影。
- 新增 `.empty:empty { display:none }`——空占位条不再在列表下方留 44px 空白（这也是当初页面多滚 24px 的原因）。
- 560px 断点内新增：`.nav` 换行两行、按钮 38px、`span.name` 收窄、`#driveTable` 首末列 10px、遮罩关闭键与扫码方式按钮抬到 32px。

**JavaScript（+1 行、改 2 行）**
- `logLineHtml()` 里 5 个颜色字面量改成 `var(--log-*)` 引用，其余逻辑一字未动。

**没有变的**
- 元素 id 集合、`on*` 处理器、后端 action、`<section>` 数量、配置键、轮询周期、内联 qrcode 库、两个外链 JS 文件、21 个配置键、自动保存行为、目录选择器绑定——全部与上一版一致（见 12.2.1）。

### 12.4 投递

仍然**只替换一个文件**：`fnos/app/ui/index.html` → 安装后落位 `www/index.html`。`trimjs-web-app.js`、`qrcode.js` 不动。

- 新文件：**203,993 B / 5,145 行**，sha256 `ca0828dd52f9a46189774aec25868506e74ca311e1335f7af9c6e5e1b02eedd2`
- 上一版：201,583 B / 5,099 行，sha256 `e6592d06abf1c16f…`（备份见 `generated/ui-backup/index.v2.html`）
- 原始版：200,071 B / 5,076 行，sha256 `2d70b9cb…`（备份 `index.v1.html`）
- 回滚：把 `index.v1.html`（或 `git checkout -- fnos/app/ui/index.html`）覆盖回去即可。
- 本轮未连 NAS、未部署、未推远端、未提交 git；工作树中仍只有 `index.html` 一处改动。
