# apps/teaching 前端 UI 审查报告（2026-12）

- 审查对象：`apps/teaching/frontend/src/`（Vue 3 + Vite），含 8 个主页面、共享组件、settings 面板、全局样式与主题入口。
- 审查方式：逐文件通读模板与 `<style scoped>`，交叉对照 `styles/app.css` 令牌与全局规则、`styles/poster.css`、`App.vue`、`index.html`、`store.js`。
- 只读检查：`npm --prefix frontend test` 基线 88 pass / 0 fail；未修改任何源码、未构建、未部署。
- 已审查范围（覆盖）：8 个主页面 DiscoverView、PtSquareView、SearchView、SubsView、DownloadsView、ListsView、ActorsView、SettingsView；共享组件 FilterBar、CatPopover、PosterCard（+ poster.css）、PosterStatus、DetailSheet、Sheet、ConfirmDialog、PickDialog、TorrentDetail、UpdateNotesDialog、Lightbox、JavdbImageSearchSheet、JavdbCollectionsSheet、JavdbEntitySheet、JavdbMyListsSheet、TagCloud、TagFilter、TagEntry、TabIcon、ConfirmHost、SubsManageSheet、SubsSchedSheet、DownloadsManageSheet；settings 下 SettingsSheet、SectionNav、UpdateSection 及 10 个业务面板（Cache/Download/Downloader/General/Library/Proxy/Rule/Scrape/Sites/Translate）与薄包装面板；全局 `app.css`、`poster.css`、`App.vue`、`index.html`、`main.js`、`store.js`、`vite.config.js`、`public/momo-tokens.css`。

## 1. 总览

| 优先级 | 数量 | 含义 |
|---|---:|---|
| P0 | 5 | 造成文字/图标不可读、控件尺寸被全局规则撑坏、明显视觉错位 |
| P1 | 11 | 规格分叉、触屏命中不足、响应式/主题缺漏、组件与全局不一致 |
| P2 | 12 | 打磨项、重复/孤儿样式、硬编码、断点与维护性问题 |
| 合计 | 28 | — |

涉及文件分布（按主要归属）：

| 区域 | 条目数 | 主要文件 |
|---|---:|---|
| 全局样式 | 7 | `styles/app.css`、`styles/poster.css`、`index.html`/`store.js` |
| 共享组件 | 9 | `FilterBar.vue`、`TagCloud.vue`、`TagEntry.vue`、`UpdateNotesDialog.vue`、`CatPopover.vue`、`DetailSheet.vue`、`JavdbCollectionsSheet.vue`、`SettingsSheet.vue` |
| 主页面 | 9 | `DownloadsView.vue`、`SettingsView.vue`、`ListsView.vue`、`ActorsView.vue`、`SearchView.vue`、`DiscoverView.vue`、`SubsView.vue`、`PtSquareView.vue` |
| settings 面板 | 2 | `CachePanel`、`DownloadPanel`、`ScrapePanel` 等 10 个面板 |
| 应用框架 | 1 | `App.vue` |

## 2. 逐项清单（P0 → P2）

### P0-1 `components/FilterBar.vue:248`：未定义令牌 `--fs-caption` 导致筛选维度标签回落 16px

- **问题**：`:deep(.dim-tag){ font-size: var(--fs-caption); }` 引用了不存在的变量（全项目仅此一处使用，令牌表只有 `--fs-caption1` / `--fs-caption2`），声明失效后继承根字号 16px。
- **对照口径**：全站字号走 `--fs-*` 令牌；维度标签应是与 `--fs-caption1`（12px）或 `--fs-footnote`（13px）同级的辅助文字，不应与正文 16px 同大。
- **建议修法**：改为 `var(--fs-caption1)`（或按设计统一到 `--fs-footnote`），并在测试中加一条「CSS 引用的 `--*` 变量必须在 `:root` 或本地定义」的静态断言。
- **影响面**：发现页、广场页、搜索页的 FilterBar 维度标签（站点/分区/分类/区域/类型/排序等），全宽度、深浅主题。
- **优先级**：P0（已修复 2026-12-26）

### P0-2 `views/DownloadsView.vue:670-673`：下载页激活页签计数在深/浅主题下都不可读

- **问题**：`.chip.active .tab-n{ background: rgba(12,10,9,.22); color: var(--ink); }`。深色（默认）主题下 active chip 底色为 `--bg-2`（#19191a），再叠 22% 黑后接近黑，文字 `--ink` 又是 #0a0a0b，近黑压近黑；浅色主题下 `--ink` 为亮色，叠灰底同样低对比。
- **对照口径**：状态色与文字对比度应在深浅两套主题均达到可读；同类计数徽标应使用语义令牌而非固定深色叠加。
- **建议修法**：改为随主题的语义组合，例如 `background: var(--ac-dim); color: var(--verd);` 与 `.chip.active` 选中语义一致；或固定 `background: rgba(255,255,255,.18); color: #fff` 用于深色 chip 底。改后分别在两套主题核对。
- **影响面**：下载页筛选栏所有带计数的页签（全部/下载中/已完成/已删除），手机与桌面、深浅主题。
- **优先级**：P0（已修复 2026-12-26）

### P0-3 `views/DownloadsView.vue:944-947`：主操作按钮 `.act.is-primary` 在深色主题近黑压深色玻璃

- **问题**：注释写「动作键用纸白：卡片底是深色半透明，深墨色在这里几乎看不见」，实现却是 `color: var(--ink)`。默认深色主题 `--ink` 为 #0a0a0b，放在卡片底部 `rgba(0,0,0,.42)` 的深色玻璃底上几乎不可见；浅色主题 `--ink` 虽为亮色，但这里背景其实不随主题变化。
- **对照口径**：下载卡片为固定深色信息层（`.card-meta` / `.card-prog` 用白色文字），深色主题是默认主题，主操作图标必须清晰。
- **建议修法**：改为固定纸白 `#fff`（或新增不随主题切换的 `--on-media` 令牌），并复核 `.act` 默认色（当前 `rgba(255,255,255,.75)` 量级）、`.act.is-danger` 同样固定为错误亮色。
- **影响面**：下载页下载中/已暂停卡片的「开始/恢复」主按钮，桌面悬浮态与触屏常显底栏。
- **优先级**：P0（已修复 2026-12-26）

### P0-4 `styles/app.css:1943-1953`：分段控件 `.seg button` 被全局 `button{min-height:44px}` 撑成 44px

- **问题**：全局 `button` 规则设置 `min-height: var(--touch-min)`（44px，`styles/app.css:412`）；`.seg button` 只写 `height: 28px`，未重置 `min-height`，实际渲染高度取 `max(28, 44) = 44px`。与 `SettingsView.vue:971-975` 注释「桌面 28px 分段钮」不符，也把 `.seg` 撑高、破坏行内对齐；桌面细分段钮的设计尺寸完全失效。
- **对照口径**：控件规格应显式声明并覆盖全局按钮兜底；桌面 28px 分段钮 + 触屏仅扩命中区。
- **建议修法**：`.seg button{ min-height: 0; position: relative; }`（桌面 28px），触屏命中区用 `::after` 扩展。同时注意 `SettingsView.vue:1082-1090` 现有 `.seg button::after{ inset:-8px -4px }` 的含定位块：按钮未设 `position: relative` 时伪元素以 `.seg` 为定位祖先，多个按钮的伪元素会铺满整条 `.seg` 互相重叠，需一并补 `position: relative`。
- **影响面**：设置页外观主题、下载时机、JavDB 访问模式等所有 `.seg` 分段控件；桌面与移动端；`settings/*Panel.vue` 中同类 `.seg-btn` 也需同步核对（另有独立 `min-height:32`，受影响较小）。
- **优先级**：P0（已修复 2026-12-26）

### P0-5 `views/SettingsView.vue:812-825`：筛选栏左右箭头 `height:32` 被 min-height 撑到 44px，溢出 32px 内层与 50px 外框

- **问题**：`.filter-arrow` 设 `width/height: 32px`，没有 `min-height: 0`，继承全局 `button{min-height:44px}`，实际高度 44px；而 `.settings-filter-inner` 固定 `height: var(--touch-secondary)`（32px，`SettingsView.vue:805-810`），`.settings-filterbar` 固定 `height: var(--settings-filter-h)`（50px，`SettingsView.vue:793-798`）。子元素挤出内层 6px、并顶出外框。手机端 `SettingsView.vue:882-885` 的 34px 同样被 44 覆盖。
- **对照口径**：吸顶筛选栏高度固定、内部控件不应溢出；触屏命中扩展应走伪元素而不是改变视觉高度。
- **建议修法**：`.filter-arrow{ min-height: 0; position: relative; }`，触屏加 `::after` 扩展至 44×44；移动端若保留 34px 需同步调整 `.settings-filter-inner` 与 `.settings-filterbar` 高度变量。同类问题还有 `app.css:2138` `.cat-pop-close{height:28px}` 未重置 `min-height`（被撑到 44px），建议给所有显式定高的按钮类统一 `min-height: 0` 或调整全局 `button` 兜底策略。
- **影响面**：设置页顶部筛选栏，桌面与手机全宽度；CatPopover 关闭按钮。
- **优先级**：P0（已修复 2026-12-26）

### P1-1 `styles/app.css:786-803` 与多处局部规则：`.chip` 高度/圆角/字号出现 7 套以上实现

- **问题**：全局 `.chip` 规格为 32px 高 / 8px 圆角 / 12px 字号；但 `@media (pointer: coarse)` 给 `.chip{min-height:44px}`（`styles/app.css:1638-1643`），直接把视觉高度改成 44px；同时 `FilterBar.vue:255-280` 手机端 34px、`TagEntry.vue:84-94` 34px/30px、`TagCloud.vue:227-281` 32/36（粗指针 38/42，radius 4px/字号 13）、`SearchView.vue:898-904` 热门 chip 22px（粗指针 32px，字号 11px）、`ListsView.vue:418-421` 与 `JavdbCollectionsSheet.vue:187-190` `.col-tabs .chip{min-height:34px}`、`CatPopover` 弹层内 28/30px、`DownloadPanel.vue:296-304` 面板 `.chip` 用 4px 圆角 + 13px 字号、`SectionNav.vue:95-111` 用 4px 圆角 + 14px 字号。同一控件在不同页面大小、圆角、字号各不相同，且触屏端有的靠 min-height 变形、有的靠 `::after` 扩命中。
- **对照口径**：筛选栏 chip 规格 32px 高 / 12px 字号 / 8px 圆角；触屏命中 ≥44px 通过伪元素扩展，不应改变视觉尺寸。
- **建议修法**：确定唯一 `.chip` 视觉规格（桌面/触屏一致 32px，或移动端明确一档 30px），统一 radius `--r-m`、font `--fs-caption1`；删除 `coarse .chip{min-height:44px}`，统一用 `::after` 扩命中；各局部覆盖改为只在必要时调整尺寸并写清依据。
- **影响面**：全站所有筛选栏、标签云、清单页签、分类弹层、设置面板 chips；所有断点。
- **优先级**：P1（已修复 2026-12-26）

### P1-2 `components/FilterBar.vue:255-280`、`views/SettingsView.vue:876-886`：注释称「收小一档」，实际 32px→34px 且撑破 32px 容器

- **问题**：两处 `@media (max-width:767px)` 的注释都写「手机端筛选栏按钮收小一档」「与 FilterBar 同步收小一档」，但实现把 32px 改成 34px（放大），FilterBar 内 `more-entry/reload/bar-expand` 也同改 34px；SettingsView 的 34px 子项塞在固定 32px 的 `.settings-filter-inner` 里上下溢出。手机屏上 chip 反而比桌面更大，与注释、与「32px 筛选 chip」口径都冲突。
- **对照口径**：手机端应按统一档位（若收小则应 <32，如 30px；若保持 32px 则不改），并且容器高度同步；不得出现注释与数值相反。
- **建议修法**：二选一定稿：收小到 30px 并同步容器/图标尺寸，或保持 32px 删除该覆盖；修正注释。若触屏命中不足用 `::after` 补足 44px。
- **影响面**：≤767 的 FilterBar（发现/广场/搜索/订阅/下载/片单）与设置页吸顶筛选栏。
- **优先级**：P1（已修复 2026-12-26）

### P1-3 `styles/app.css:809-821` 等：选中态存在三套视觉语义，注释与实现自相矛盾

- **问题**：全局 `.chip.active, .tchip.active, .tag-entry.active, .pk-kind.on ...` 使用 `background: var(--bg-2); border-color: var(--verd); color: var(--verd)`（`app.css:809-821`），但上一行注释写「选中态唯一语义：金边 + 淡金底 + 金字…筛选芯片矩形 --r-s」（实际无淡金底、`.chip` 圆角是 `--r-m`）。`TagCloud.vue:259-265` 本地覆盖为 `--ac-dim/--ac-line`；`SettingsView.vue:865-870` `.filter-chip.on` 用 `--ac-dim/--ac-line/700`；`SettingsView.vue:999-1004` `.choice-chip.on` 与 `DownloadPanel.vue:311-317` `.chip.active` 又用 `--ac-dim/--ac-line`；`SectionNav.vue:123-128` 用 `--ac-dim/--ac-line`。结果同样是「选中」在不同页面底色/字重不同，且 `SectionNav.vue:94` 注释自称「与全站 .chip 同一套筛选语言」但用了不同圆角/字号。
- **对照口径**：选中态应全站统一（金色只给选中/强调），组件可复用语义令牌，不应各写一份。
- **建议修法**：定稿一套选中语义（推荐注释所写的金边 + 淡金底 + 金字：`--ac-dim` / `--ac-line` / `--verd`），抽成共享类或令牌组合；同步 `TagCloud` / `SettingsView` / `SectionNav` / `DownloadPanel`，并修正 `app.css:807-808` 的 `--r-s` 表述。
- **影响面**：所有页面 chip/标签/分段筛选选中态；深色、浅色主题。
- **优先级**：P1（已修复 2026-12-26）

### P1-4 `styles/app.css:753-783` 等：输入框高度有 36/40/44/48 四档，且 `.inp::placeholder` 未主题化

- **问题**：全局 `.input, .inp` 高 36px（36/8px 圆角，`app.css:753-766`）；`ListsView.vue:427-431` 与 `JavdbCollectionsSheet.vue:194-198` 的 `.col-search .inp` 改 40px；全部 settings 面板把 `.input/.inp` 设成 `min-height: var(--touch-min)` 44px（CachePanel.vue:563-564、DownloadPanel.vue:353-354、DownloaderPanel.vue:523-524、GeneralPanel.vue:610-611、LibraryPanel.vue:448-449、ProxyPanel.vue:179-180、ScrapePanel.vue:1225-1226、SitesPanel.vue:977-978、TranslatePanel.vue:697-698 等）；`ActorsView.vue:1671-1672` `.av-input` 44px；`app.css:780-783` `.input-lg` 48px。另 `app.css:768` 只写 `.input::placeholder{color:var(--tx-4)}`，没有 `.inp::placeholder`，`ListsView`/`JavdbCollectionsSheet` 等用 `.inp` 的输入框占位符随浏览器默认色，与主题不一致。
- **对照口径**：同类输入框应统一高度/字号/占位色；触屏可统一 44px，桌面可 36px，但需成体系（普通/大号两档）。
- **建议修法**：定义 `--input-h` / `--input-h-lg` 两档，全局 `.input,.inp` 按档取值，面板不要再各写 44；补 `.input::placeholder, .inp::placeholder` 选择器；`.av-input` 与 `.search-input` 归入同一体系。
- **影响面**：片单/收藏列表搜索框、设置全部面板、演员搜索框、搜索页主搜索框；所有断点。
- **优先级**：P1（已修复 2026-12-26）

### P1-5 `components/UpdateNotesDialog.vue:530-543/568-575`、`components/TagCloud.vue:271-281`、`views/ListsView.vue:412-431`：触屏命中仍不足 44px

- **问题**：
  - `UpdateNotesDialog.vue:530-541` `.un-close{min-height:36px}`、`:568-575` `.un-tool-btn{min-height:32px}`，无 coarse 规则或 `::after` 扩展，触屏实际命中 36/32px；
  - `TagCloud.vue:271-281` 粗指针下 `.tchip{min-height:38px}`、`.tchip.hot{min-height:42px}`，均 <44 且无 `::after`；
  - `ListsView.vue` 样式仅 40 余行，`.col-tabs .chip{min-height:34px}`（:418-421）没有任何 coarse 扩展，触屏命中 34px；
  - `SettingsView.vue` `.filter-arrow` 无 `::after`（桌面靠误继承 44，见 P0-5）；
  - `TagEntry.vue:95-112` 虽有 `::after` 44，但 `.filters .tag-entry`（:84-89，34px）和 `.more-panel .tag-entry`（:91-94，30px）选择器特异性高于 coarse 的 `.tag-entry`，触屏视觉仍是 34/30，且 `.more-panel` 的 30px 比桌面 32px 还小。
- **对照口径**：触屏命中区 ≥44px（可视觉小、命中大），全项目统一。
- **建议修法**：为上述控件补 `::after` 命中层（或 coarse 下 `min-height:44` 配合外层留白）；统一 `TagEntry` 的移动端/更多面板尺寸并用 `::after` 扩命中；给 `SettingsView` 箭头补 `::after`。加一条触屏遍历检查（Playwright coarse 模拟测量命中尺寸）。
- **影响面**：更新弹窗、发现页标签云/标签入口、片单页签、设置筛选箭头、筛选栏更多面板；触屏设备（手机/平板）。
- **优先级**：P1（已修复 2026-12-26）

### P1-6 `views/ListsView.vue:427-434` 与模板 `:344`：搜索框与按钮高度错位、长清单名可能横向溢出

- **问题**：`.col-search .inp{flex:1;min-width:0;min-height:40px}` 而查询按钮使用 `.btn-sm`（全局 30px，`app.css:703-709`），同一行 40px 输入框配 30px 按钮，默认 stretch 下高度/基线不齐，手机端尤其明显。`.list-chip{margin:0 6px 6px 0}`（:432-434）没有 `max-width`/省略号约束，而 `.chip` 全局 `white-space: nowrap`（`app.css:800`），长清单名在 320px 宽度下会撑出容器产生横向滚动。
- **对照口径**：同行控件高度对齐；长文本在窄屏必须截断或换行，不允许 320px 横向溢出。
- **建议修法**：`.col-search` 容器 `align-items: center`，按钮与输入框同高（如统一 40px 或 `.btn-sm` 触屏 44）；`.list-chip` 加 `max-width: 100%; overflow: hidden; text-overflow: ellipsis`（或允许 `white-space: normal` 两行截断），并为 chip 内文本设 `min-width: 0`。
- **影响面**：片单页清单模式搜索行与长清单名；320–480 手机宽度。
- **优先级**：P1（已修复 2026-12-26）

### P1-7 `views/DownloadsView.vue:799-809/852-876`：卡片悬浮时操作按钮只预留 32px，实际按钮组 ≥56px 会压住进度/速度文字

- **问题**：`.card-acts` 绝对定位 `right:6px; bottom:6px`（:799-809），桌面细指针默认隐藏、`hover/focus-within` 显示（:852-876）。让位规则只给 `.card-meta{padding-right:32px}`（:868-871）；但模板（:539 起）至少有 2 个 `.act`（暂停/开始 + 删除/清除记录），每键宽 26px + gap 4px，2 个按钮占 56px，3 个占 86px，且右偏移 6px。悬浮时按钮组会直接覆盖速度/进度文字；同时卡片没有加 `.has-acts`，`poster.css:413` 现成的 `poster-acts` 让位 62px 规则未生效。
- **对照口径**：悬浮操作层不得遮挡信息；让位宽度应覆盖按钮组实际宽度（随按钮数变化）。
- **建议修法**：让位宽度按按钮数量计算（如 `padding-right: calc(26px * n + 4px * (n - 1) + 12px)` 或用 CSS 变量传入），或给卡片根加 `has-acts` 并统一按 62px/更宽让位；hover 时也可将 `.card-meta` 换行/收缩而不是被盖住。
- **影响面**：下载页进行中/暂停卡片（桌面悬浮/键盘聚焦）；窄屏卡片宽度小，遮挡更明显。
- **优先级**：P1（已修复 2026-12-26）

### P1-8 `views/ActorsView.vue` 多处：组件内自成一套标题/空态/错误条/网格/输入规格

- **问题**：
  - `.works-head .sec-title`（:1547-1551）被覆盖为 `--fs-title3`（18px）/600/`--tx-1`，全局 `.sec-title`（`app.css:873` 起）是 14px/500/`--tx-3`，与订阅、设置等页的区块标题不一致；
  - `.av-state`（:1565-1584）48px 内边距 16px，标题 18px/600、说明 16px，对比全局 `.empty`（`app.css:897-930`）64px/28px、`--fs-headline` 16px/600 标题、13px 说明，空态视觉分叉；
  - 本地 `.errbar`（:1585-1599）为 `margin:12px 0`、`border:1px solid var(--err-line)`、`border-left:3px solid var(--err-text)`、`font-size:var(--fs-headline)` 16px、`color:var(--tx-1)`；全局 `.errbar`（`app.css:981-994`）为 `margin:12px 16px`、`border-left:2px solid var(--err)`、footnote 13px、`color:var(--tx-2)`，两处错误条外观与占位不同；
  - `.av-grid`（:1693-1729）用固定列数断点（2/3/4/4/5/6 列），不走全局 `.archive-grid`（`app.css:541-573`，auto-fill minmax 126/146）；`.av-card` 圆角 `--r-l` 10px（:1730-1742），而海报卡 `.poster-card` 是 `--r-m` 8px（`poster.css:13`）；
  - `.av-input` 高 44px（:1673-1674），与全局输入 36px 体系不同（见 P1-4）。
- **对照口径**：同名组件/语义应复用全局类与令牌；若演员页确有专属规格，需要单独文档口径而不是静默覆盖。
- **建议修法**：优先复用全局 `.sec-title`、`.empty`、`.errbar`、`.archive-grid`；确需更紧凑时改用局部 token 并在 `docs` 记录；`.av-card` 圆角与 `.poster-card` 统一到 `--r-m` 或全站卡片统一到 `--r-l`；本地 `.errbar` 删除，仅保留演员页特有的按钮布局。
- **影响面**：演员页作品史/收藏列表/挑选弹层全宽；与其它页并排滚动时视觉不一致。
- **优先级**：P1（已修复 2026-12-26）

### P1-9 `settings/*Panel.vue`：设置子面板卡片圆角、控件圆角/字号、输入高度与主设置页分叉

- **问题**：主设置页 `.group-card` 圆角 `--r-m` 8px（`SettingsView.vue:895-900`），而 10 个设置面板本地 `.card` 全部 `border-radius: var(--r-l)` 10px（CachePanel.vue:406-409、DownloadPanel.vue:227-230、DownloaderPanel.vue:346-349、GeneralPanel.vue:520-523、LibraryPanel.vue:362-368、ProxyPanel.vue:155-158、RulePanel.vue:437、ScrapePanel.vue:1164-1167、SitesPanel.vue:680-683、TranslatePanel.vue:477-480、UpdateSection.vue:444）；面板内 `.chip`/`.seg-btn` 多为 `min-height:32px` + `border-radius: var(--r-s)`（4px）+ `font-size: var(--fs-footnote)` 13px（DownloadPanel.vue:296-304、323-331；ScrapePanel.vue 等），与全站 chip 32px/R8/12px 不一致；ScrapePanel.vue:1791 `.risk-status{font-size:16px}` 硬编码字号；状态点 `.dot` 8px（GeneralPanel.vue 等）与设置页 `.tone` 7px 不一致；面板断点混用 480/640/767，主框架用 768。
- **对照口径**：设置页 9 分区单页内主卡片与子面板卡片应同规格；chip/按钮遵循全站令牌；字号走 `--fs-*`；断点归口 `app.css` 断点表。
- **建议修法**：面板 `.card` 统一 `var(--r-m)`（或把主 `.group-card` 也改成 `--r-l` 并定稿）；面板 `.chip/.seg-btn` 改用全局 `.chip` 规格或统一到 32/R8/12；`.risk-status` 改用 `var(--fs-headline)`；状态点统一尺寸；断点归口到 480/640/768 中选定的一两档。
- **影响面**：设置页进入各面板后的全部卡片、控件；手机/平板/桌面。
- **优先级**：P1（已修复 2026-12-26）

### P1-10 `styles/app.css:249/323`：`--sh-float` 只在浅色主题定义，默认深色主题下弹层阴影全部失效

- **问题**：grep 全项目 `--sh-float` 只有 `styles/app.css:249` 与 `:323` 两处定义，均在浅色主题块内；深色主题 `:root` 只定义 `--sh-1`（:109）。使用处 `CatPopover.vue:331`、`styles/app.css:2118`（`.toast`）、`:2135`（`.cat-pop`）、`SettingsSheet.vue:514` 的 `box-shadow: var(--sh-float)` 在默认深色主题解析失败，整条声明无效，弹层/浮层没有阴影，与浅色主题表现不一致、层级感弱。
- **对照口径**：深浅两套主题的 elevation 令牌应完整对称；弹层应有可辨识阴影。
- **建议修法**：在深色 `:root` 增加 `--sh-float: 0 12px 32px rgba(0,0,0,.55)`（并核对 `--sh-2/--sh-3` 等是否也只在浅色定义），提供深/浅两套 fallback。
- **影响面**：CatPopover、Toast、分类弹层、SettingsSheet；默认深色主题全局。
- **优先级**：P1（已修复 2026-12-26）

### P1-11 `components/DetailSheet.vue:2405`：`.d-zh-error` 使用未定义变量 `--text`，错误提示失去语义色

- **问题**：`.d-zh-error{ color: var(--text); }`，`--text` 全项目未定义（全站是 `--tx-1..4`），声明失效回落继承色；译文失败提示不会显示错误色，与成功/普通文字无法区分。全项目另一处未定义变量是 P0-1 的 `--fs-caption`。
- **对照口径**：错误反馈使用 `--err-text` / `--err` 语义令牌；CSS 引用变量必须已定义。
- **建议修法**：改为 `color: var(--err-text)`，并补静态检查覆盖所有 `var(--*)` 引用。
- **影响面**：详情抽屉译文错误行；所有页面打开 DetailSheet 时。
- **优先级**：P1（已修复 2026-12-26）

### P2-1 `components/DetailSheet.vue:3314-3372`：文件尾追加「定版预览」覆盖块，硬编码 22/13/14/12px 与 12px 圆角并与前文规则叠写

- **问题**：样式表末尾追加一整块“定版预览 view-detail”覆盖：`.d-top` 圆角写死 `12px`（:3319）、`.d-title` 硬编码 `22px`（:3330）、`.d-facts` 硬编码 `13px`（:3337）、`.d-mag-name` 14px（:3367）、`.d-mag-meta` 12px（:3368）；与前面同名 `.d-top`/`.d-cover`/`.d-title`/`.d-actions` 规则叠加覆盖，维护时容易改错位置。另 `.d-tag` 高 24px（coarse 28px，:2689-2703）、`.d-sec-more` min-height 26px（:2627）、`.d-actor` 34px（:2503-2507），均小于全站 chip 32px 规格。
- **对照口径**：字号走 `--fs-*`，圆角走 `--r-*`；同组件同一元素不应多处覆盖；标签类控件对齐 chip 规格或明确例外。
- **建议修法**：把尾部覆盖合并回前面对应规则（或删除被覆盖的旧声明），字号替换为 `--fs-title1/title2/headline/subhead/caption1` 等令牌，圆角用 `--r-xl`/`--r-m`；`.d-tag` 统一到 32px 高或文档化 24/28 的紧凑规格并保证触屏命中。
- **影响面**：详情抽屉头部、磁力/资源列表、标签行；桌面与手机。
- **优先级**：P2

### P2-2 `styles/app.css:829-841 / 2055-2065` 等：全局样式重复定义并互相覆盖

- **问题**：多处同一选择器写了两遍且取值不同：`.badge` 第一次 829-841（height 17 / padding 0 5 / caption2），第二次 2055-2065（height 18 / padding 0 7 / 硬编码 11px）；`.toast` 1042-1053 与 2114-2124；`:focus-visible` 432-439 与 2242-2250；`@media (prefers-reduced-motion)` 出现在 382、1096、1399、1417、1592、2248 多段。后定义的规则静默覆盖前者，改样式时极易只改到一份。
- **对照口径**：同一规则只保留一处权威定义；无重复/死规则。
- **建议修法**：合并 `.badge`/`.toast`/`:focus-visible`，保留一份并删除旧定义；把重复的 reduced-motion 合并为一处末尾兜底；用 stylelint 重复选择器规则防止回归。
- **影响面**：全站徽标、Toast、键盘焦点、动画偏好；所有页面。
- **优先级**：P2

### P2-3 `views/DiscoverView.vue:1428-1504` 等：孤儿样式与三套 `.cat-pop` 定义

- **问题**：`DiscoverView.vue:1428-1504` 的 `.tagpick-*` 一整段（约 77 行）在模板中无引用（模板只有 `cat-pop`，无 `tagpick` 类），为历史残留；`views/SubsView.vue:766-772` `.empty-actions` 定义但模板未用（空态按钮直接挂在 `.empty` 下）；`views/PtSquareView.vue:1217-1220` 同一注释「列数断点统一走全局 .archive-grid（P2-2）」重复两遍。`.cat-pop` 同时在 `app.css:2126-2160`、`CatPopover.vue:316-425`、`DiscoverView.vue:1525-1595` 三处定义，尺寸/内边距/z-index 各写一份，Teleport 弹层实际用哪套取决于加载顺序。
- **对照口径**：无未引用样式；弹层样式单一来源。
- **建议修法**：删除 `.tagpick-*`、`.empty-actions` 或把 Subs 空态按钮包进该 wrapper 复用；删除重复注释；`.cat-pop` 收口到全局或 `CatPopover.vue` 一处，Discover 只保留页面特有覆盖。
- **影响面**：发现页、订阅页、广场页；Teleport 分类弹层与标签挑选弹层。
- **优先级**：P2

### P2-4 `styles/app.css:1827-1849` 与 `:2290-2328`：`.filters.cat-card/.pt-filter-card` 有两套重复覆盖并含 `!important`

- **问题**：前段 1827-1849 定义 `filters.cat-card, .filters.pt-filter-card` 的卡片外观、内层纵向排列与 gap；后段 2290-2328 又写一套 `.view .filters.cat-card:not(.stuck)`（带 `!important`）、`.filters.cat-card.stuck` 等规则，其中 stuck 背景写成 `var(--ink)`（:2317）且 padding 6 12、radius 0，而 `FilterBar.vue:194-200` `.filters.stuck` 用 `background-color: var(--bg-1)`，再加 Discover/PtSquare 各自 scoped 覆盖，最终吸顶态底色/内边距由多层特异性和 `!important` 竞争决定，难以维护。
- **对照口径**：同一组件状态（stuck）样式应单一权威定义，避免 `!important` 堆叠。
- **建议修法**：保留一处（建议 FilterBar.vue 内组件级）的卡片/吸顶规则，删除 app.css 后段重复块与 `!important`；如必须全局覆盖，限定 `.filters.card` 并写清优先级；统一 stuck 背景为 `--bg-1`（或设计定稿色）。
- **影响面**：发现页、广场页筛选栏，吸顶前后布局/底色；所有断点。
- **优先级**：P2

### P2-5 全项目硬编码字号/颜色清单

- **问题**：
  - `styles/app.css:2062` `.badge` 硬编码 11px；`styles/app.css:2104` `.actor-head h2` 硬编码 20px；`styles/app.css:2348` `.risk-notice` 硬编码 16px；
  - `views/DiscoverView.vue:1318` `.catalog-status` 硬编码 16px；
  - `views/SettingsView.vue:821` `.filter-arrow` 硬编码 22px；
  - `settings/ScrapePanel.vue:1791` `.risk-status` 硬编码 16px；
  - `components/DetailSheet.vue:3330/3337/3367/3368` 22/13/14/12px（见 P2-1）；
  - 颜色硬编码：`views/DownloadsView.vue:948-950` `.act.is-danger{color:#ff9298}`、`:841-849` `.sp-up{color:#f0b072}`；`styles/poster.css:330-340` promo 色 `#7cbf8e/#d98a3d/#e3b341` 及若干覆盖层 `rgba(0,0,0,...)` / 白色 `#fff` 硬编码。
- **对照口径**：字号一律用 `--fs-*`，语义色用 `--ok/--warn/--err-text/--verd` 等令牌；色彩应随深浅主题。
- **建议修法**：逐条替换为语义令牌；确需固定值（如封面上的纸白、媒体层文字）集中成 `--on-media`/`--glass-*` 令牌，便于主题审计。
- **影响面**：全站（上述各组件所在页面）；深浅主题。
- **优先级**：P2

### P2-6 `views/SearchView.vue:898-904/909-918/741-747`：热门题材 chip 仅 22px/11px，搜索框容器内边距与卡片口径不一

- **问题**：`.hot-list .chip{height:22px;min-height:22px;padding:0 9px;font-size:var(--fs-caption2)}`（11px），粗指针下 `min-height:32px`（:909-918），与全站 chip 32px/R8/12px 差距大，视觉上像微缩标签、触屏偏小且字号 11px 低于多数文本；`.search-hero` padding `14px 14px 12px`（:741-747）与卡片统一 16px 内边距不同；该页空态操作区用 `.empty-actions`，广场用 `.empty-tag-actions`、订阅无 wrapper，空态文案引号「」与“”混用。
- **对照口径**：chip 规格统一 32px/12px/8px（或明确小号 chip 档位与触屏命中）；容器内边距按 16px 节奏。
- **建议修法**：热门题材 chip 提到标准 chip 规格（或定义 `--chip-sm` 并保证 ≥44 命中）；`search-hero` 内边距对齐 14/16 统一；抽公共空态组件/类（含 actions slot）统一各页 wrapper 与中文引号样式。
- **影响面**：搜索页热门题材区、搜索框卡片；手机/桌面；空态横跨搜索/广场/订阅三页。
- **优先级**：P2

### P2-7 `styles/poster.css:436-443`、`views/DownloadsView.vue:953-972`：相邻操作按钮的 `::after` 触屏命中区互相重叠

- **问题**：`.poster-dl::after,.poster-act::after{ inset:-10px }`（poster.css:436-443）使 26px 宽的按钮命中宽度变为 46px；但同一行 `.poster-acts` 按钮 gap 仅 4px（poster.css:402-409），相邻两个按钮的命中区横向各外扩 10px，重叠 16px，触屏点分隔缝容易触发错误按钮。DownloadsView coarse `.act` 宽 32px、gap 4px + `::after` 44px 扩展（:953-972）同样重叠。
- **对照口径**：触屏命中区应 ≥44px 且相邻可点击区不重叠。
- **建议修法**：伪元素只做纵向扩展或使用 `clip-path`/限制横向扩展量；相邻操作按钮 gap 提到 12px 以上，或把操作收进底部独立操作栏（coarse 已有底栏模式，直接复用到更宽范围）。
- **影响面**：订阅/广场/演员/片单海报卡右上/底部操作按钮、下载卡操作按钮；触屏设备。
- **优先级**：P2

### P2-8 `settings/SettingsSheet.vue:374` 与 `:510-516` 等：断点碎片化、媒体查询重复定义

- **问题**：`SettingsSheet.vue` 在 `@media (min-width:768px)`（:374）已定义 `.sheet-card` 的边框/阴影，又在 :510-516 追加第二段同条件 `.sheet-card{border:1px solid var(--bd); border-radius:12px; box-shadow:var(--sh-float)}`，后段硬编码 12px 覆盖前段；`UpdateNotesDialog.vue:773` 底部抽屉断点在 640，DetailSheet 用 640/480，Sheet/SettingsSheet/CatPopover 用 768，settings 面板又混用 480/640/767，全站断点表（`app.css:14` 起）未被统一执行。
- **对照口径**：断点按全局断点表归口（xs≤360 / 480 / 640 / 767 / 768 / 1024 / 1280 / 1440 / 1920）；同一媒体查询不重复定义同名规则。
- **建议修法**：合并 SettingsSheet 两段 768 媒体查询，圆角改 `var(--r-xl)`；评估 UpdateNotesDialog 640 是否改为 768 或明确文档化例外；面板媒体查询归并到统一档位。
- **影响面**：所有弹层在手机/平板/桌面切换时的卡片形态。
- **优先级**：P2

### P2-9 `App.vue:5-8/106-127/441`：导航注释与实现过期，TABS/TOP_TABS 两份数组顺序不同

- **问题**：文件头注释 :5-8 仍写「<768 底部索引条；768–1023 左侧图标栏；≥1024 左侧索引栏」，实际全端为底部页签栏；:441 KeepAlive 注释写「避免 7 个页面常驻内存」，实际 8 个页签；`:106-115` `TABS` 顺序为发现/搜索/片单/演员/广场/订阅/下载/设置，`:118-127` `TOP_TABS` 顺序为发现/广场/搜索/订阅/下载/片单/演员/设置，两份数据重复且顺序不同，修改页签需同步两处。另 `app.css:6-12` 设计纪律写「主按钮是纸白填充 + 墨色字…动作按钮不用金色」，与 `.btn-primary` 金色底（`app.css:615` 附近）及 `DetailSheet.vue:3343-3348` 重复声明的金色主按钮相冲突；`app.css:101` 注释写圆角「3/6/10/14」，实际令牌是 4/8/10/12。
- **对照口径**：注释/文档与实现一致，数据单一来源。
- **建议修法**：删除过期导航注释或改写为当前底部 tabbar 事实；`TOP_TABS` 由 `TABS` 按页面展示顺序派生或只保留一份；修正在线注释；设计纪律注释若已转向金色主按钮需更新章节或收敛按钮实现。
- **影响面**：文档/维护面（无直接视觉影响，但严重误导后续样式修改）。
- **优先级**：P2

### P2-10 `index.html:5` 与 `store.js:163-171`：`meta theme-color` 固定深色，浅色主题状态栏不联动

- **问题**：`frontend/index.html:5` 固定 `<meta name="theme-color" content="#0a0c10" />`（注意实际深色底令牌是 #0a0a0b，本身也不一致）；`store.js:164-170` 的 `applyTheme(next)` 只写 `document.documentElement.dataset.theme`，不更新 meta；切换到浅色主题（背景 #f5f2ec）后浏览器/系统状态栏仍显示深色，页面顶部出现深色条。
- **对照口径**：主题切换应联动浏览器 UI 颜色；theme-color 与当前 `--bg-0` 保持一致。
- **建议修法**：`applyTheme` 内同步 `document.querySelector('meta[name="theme-color"]')?.setAttribute('content', t === 'light' ? '#f5f2ec' : '#0a0a0b')`；`index.html` 初始值改为 `#0a0a0b`。
- **影响面**：手机/PWA/浏览器状态栏，浅色主题所有页面。
- **优先级**：P2

### P2-11 `views/SettingsView.vue:793-804/901-912`：吸顶定位未计入 `--safe-t`，与全局 `.sticky-bar` 口径不一致

- **问题**：`.settings-filterbar{top: calc(-1 * var(--main-pt))}`（:793-804），`.card-head{top: calc(var(--settings-filter-h) - var(--main-pt))}`（:901-912），都没有加 `var(--safe-t)`；全局 `.sticky-bar`（`app.css:580-590`）使用 `top: var(--safe-t)`。在刘海屏/独立窗口下，设置页吸顶栏与分区标题会贴到状态栏区域，与其它页吸顶栏行为不同。
- **对照口径**：全站吸顶 top 统一计入安全区。
- **建议修法**：将安全区纳入高度/偏移计算（例如 `top: calc(var(--safe-t) - var(--main-pt))`，并给 `.card-head` 同步加 `--safe-t` 偏移）；实测 iOS/WebView 安全区。
- **影响面**：设置页吸顶筛选栏与 9 个分组标题；带安全区的手机/平板。
- **优先级**：P2

### P2-12 空态/加载态/错误条跨页规格不统一

- **问题**：全局 `.empty`（`app.css:897-930`，padding 64 28、说明 13px）与演员页 `.av-state`（48 16、16px 说明，见 P1-8）不同；全局 `.loading-row`（`app.css:953-962`，padding 48 24）与演员骨架、广场整批动画样式各自为政；全局 `.errbar` 外边距 `12px 16px`（`app.css:981-994`）在已经带 16px 内边距的 `.view` 内会额外缩进 16px，与卡片/网格左边缘不对齐；各页空态按钮容器命名 `empty-actions`（搜索）/`empty-tag-actions`（广场）/无 wrapper（订阅）不一致；空态标点混用「」与“”。
- **对照口径**：空态、加载、错误条的间距与排版按统一组件规格；网格/卡片与错误条左边缘对齐。
- **建议修法**：抽公共 `EmptyState`（含 actions slot）并统一容器类；`.errbar` 外边距改为 `12px 0` 或在页面层重置；统一加载/错误条字号（footnote/13px）与左右对齐。
- **影响面**：发现/广场/搜索/订阅/下载/片单/演员/设置各页空态与网络错误提示。
- **优先级**：P2

## 3. 快速修复建议

### 可一次性批量统一（改动局部、模式明确，适合一次提交）

1. **未定义令牌（P0-1、P1-11、P1-10）**：`FilterBar.vue:248` 改 `--fs-caption1`；`DetailSheet.vue:2405` 改 `--err-text`；`app.css` 深色 `:root` 补 `--sh-float`（并检查 `--sh-2/3` 是否同样缺失）。
2. **对比度三处（P0-2、P0-3、P2-5 部分）**：`DownloadsView.vue` 的 `.chip.active .tab-n`、`.act.is-primary`、`.act.is-danger`、`.sp-up` 统一换成固定玻璃层亮色/主题语义令牌。
3. **按钮 min-height 重置（P0-4、P0-5）**：给 `.seg button`、`.filter-arrow`、`.cat-pop-close` 等显式定高控件补 `min-height:0`（同时给 `.seg button`、`.filter-arrow` 补 `position: relative` 及 `::after` 命中）；建议同时梳理全局 `button{min-height:44}` 的影响清单，防止再出现同类撑高。
4. **触屏命中伪元素（P1-5）**：UpdateNotesDialog 两按钮、TagCloud `.tchip`、ListsView `.col-tabs .chip`、Settings `.filter-arrow` 统一补 `::after`；`SettingsView` `.seg button::after` 的定位祖先补正。
5. **空态/孤儿/重复样式清理（P2-2、P2-3、P2-4、P2-1 部分）**：删除 `.tagpick-*`、重复注释；合并 `.badge`/`.toast`/`:focus-visible`；删除 `app.css` 后段重复 `filters.*.cat-card` 块；`SettingsSheet` 合并两段 768 媒体查询；删除或复用 Subs `.empty-actions`。
6. **硬编码字号（P2-1、P2-5）**：DetailSheet 尾部 22/13/14/12px、app.css 2062/2104/2348、Discover 1318、Settings 821、ScrapePanel 1791 换 `--fs-*`；DetailSheet 圆角 12px 换 `--r-xl`。
7. **小布局修正（P1-6）**：ListsView 搜索行 `align-items:center`、按钮与输入同高；`.list-chip` 加省略号约束；全局补 `.inp::placeholder` 选择器。
8. **App/主题收尾（P2-9、P2-10）**：更新 App.vue 过期注释、合并 TABS/TOP_TABS；`applyTheme` 同步 `meta[name=theme-color]`，index.html 初值改 `#0a0a0b`。

### 需要逐个判断/先定口径（避免盲改引入回归）

1. **chip 标准与移动端档位（P1-1、P1-2）**：先定稿「桌面/触屏是否同 32px、手机是否另设 30/34px」以及选中态唯一视觉（淡金底还是 bg-2），再逐组件替换；涉及 FilterBar、TagCloud、TagEntry、SearchView、Lists/Javdb、CatPopover、设置面板，需真机触屏核对。
2. **输入框高度体系（P1-4）**：决定普通/大号两档（36/48 或 44/48），评估设置面板全部输入从 44 改 36 对触屏命中的影响（可能需要保留 44 仅触屏或改为视觉 36 + 命中扩展），需逐面板确认。
3. **Downloads 卡片悬浮操作让位（P1-7）**：按按钮数量动态计算或统一改为常显底栏（coarse 已有底栏），需要桌面鼠标/触屏两套交互复核。
4. **ActorsView 与设置面板是否回收全局规格（P1-8、P1-9）**：涉及产品口径（演员页是否需要更紧凑/更大的专属设计、设置面板卡片圆角统一到 8 还是 10），建议先出一页规范再统一改。
5. **DetailSheet 尾部覆盖块合并（P2-1）**：需逐个元素核对“定版预览”与旧规则的视觉结果，不能机械删除；合并后做截图对比。
6. **触屏伪元素重叠（P2-7）**：需要决定操作按钮是增大 gap 还是改为 coarse 底栏，涉及订阅/广场/下载/演员多页卡片结构，逐页验证误触。
7. **空态/错误条组件化（P2-12）**：涉及多页模板结构调整，建议独立任务单做，不与样式批量清理混在一次提交。
8. **断点收口与安全区（P2-8、P2-11）**：需在真实移动端/WebView 上实测刘海屏、640/768 临界宽度，确认后再统一改断点。
