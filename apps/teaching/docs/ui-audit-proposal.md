# 教材管理全应用界面违和点审查方案

## 审查基准

从 `apps/teaching/frontend/src/styles/app.css` 与 `poster.css` 提炼的设计语言：

- **配色**：影院档案风，墨黑底 + 场灯金。主按钮纸白底墨字（`.btn-primary`，app.css:721）；金色 `--verd` 仅用于强调 / 激活 / 焦点 / 番号，动作按钮不用金。语义色固定：ok 铜绿 `#7cbf8e`、warn/lamp 琥珀 `#d98a3d`、err 朱 `#d0575f`、info 蓝 `#7aa7c7`、purple 紫 `#a89bd8`（app.css:69–84 附近）。
- **字号**：统一字阶 `--fs-*`，最小 `--fs-caption2` = 11px，不得低于此值（app.css:126–135 区间）。
- **圆角**：`--r-s` 3 / `--r-m` 6 / `--r-l` 10 / `--r-xl` 14 / `--r-full` 999；卡片只用发丝边不用投影（`.card`，app.css:631）。
- **命中区**：触屏最小 `--touch-min: 44px`，次级紧凑档 `--touch-secondary: 32px`（app.css:139–140）；小于 44 的按钮须有 `::after` 扩展或 `pointer: coarse` 放大。
- **控件规格**：`.btn` / `.input` 高 44、圆角 `--r-m`；`.btn-sm` 高 32；`.chip` 高 32 矩形 `--r-s`，选中为金边金字（app.css:878）；`.errbar` 圆角 `--r-m`（app.css:1010）；`.empty` 内边距 64 / 28（app.css:934）；全局 `.spinner`（app.css:962）。
- **层次与过渡**：z-index 令牌 `--z-sticky` / `--z-overlay` / `--z-sheet` / `--z-fullscreen` / `--z-popup` / `--z-toast`（app.css:32–37）；动画使用 `--t-*` 与 `--ease*`，并有全局 `prefers-reduced-motion` 兜底。
- **留白**：视图横向留白固定 16px，`--view-pad` 供吸顶通栏做负边距抵消（app.css:145–149）；吸顶栏用 `.sticky-bar` 玻璃态（app.css:673）。
- **弹层**：`.sheet` 桌面 ≥768px 起居中（app.css:1284 起），遮罩使用 `--scrim`、投影 `--sh-*`。
- **状态体系**：入库、订阅、促销、更新等状态应有唯一视觉定义；状态灯统一 8px 圆点 + 3px 光晕。

## 违和点清单

### 明显

#### A1. 触屏命中区成片小于 44px，集中在演员页、详情页和列表工具栏

- **位置**：
  - `views/ActorsView.vue:1039`（`.av-back`）、`:1063`（`.av-fav`）`min-height: 36px`；`:1156–1196`（`.pf-tag` / `.pf-tag-clear`）`min-height: 24px`，且移动端横滑（`:1201–1217`）；`:1299` 头部占位字号非令牌。
  - `views/SearchView.vue:722`（`.search-clear` 32×32）、`:790–804`（`.hot-list .chip` 22px / coarse 32px）、`:839–844`（`.result-tab` 高 34）。
  - `views/SubsView.vue:622–640`（`.manage-btn` 桌面 32、手机强制 34，无 `::after`）；`views/DownloadsView.vue:995–1009` 同类 `.manage-btn`。
  - `components/FilterBar.vue:151–171`：手机端把 `.filters .chip / .more-entry / .reload` 统一压到 34px，特异性高于全局 44px 规则；`components/TagEntry.vue:76` 同样压到 34px。
  - `components/DetailSheet.vue:1930–1965`（`.d-title-retry` 22×22）、`:1967`（`.d-zh-btn` 30）、`:2167`（`.d-sec-more` 26）、`:2202–2260`（`.d-tag` 24 / coarse 28）、`:2067`（`.d-actor` 34）、`:2669–2693`（`.d-prog-btn` 28×28，无 coarse 扩展）。
- **现象**：这些按钮 / 标签视觉高度和可点击区域都在 22–36px，部分即使加 `::after` 也没有；手机上必须精确点击。
- **为什么违和**：违反 `--touch-min: 44px` 纪律；同页其他控件（如 `.d-mini-icon`、Subs 的 `.head-icon`）做了 `::after` 扩到 44，说明标准存在但执行不齐。
- **建议改法**：统一「视觉 32 + `::after` 扩到 44」或 coarse 下 `min-height: 44`；去掉 FilterBar / TagEntry / Subs / Downloads 手机端 34px 覆盖；详情页图标按钮与演员标签在 coarse 下至少 44px；搜索页热词 chip 对齐全局 `--touch-secondary` + 44 命中区。

#### A2. 「选中态」同时存在两套视觉：金边矩形 vs 实心金胶囊

- **位置**：全局 `.chip.active`（app.css:858–880，金边金底金字、矩形 `--r-s`）对照：
  - `components/FilterBar.vue:219–241`（`.more-entry`）、`components/TagEntry.vue:46`（`.tag-entry`）：32px 胶囊、金边金底，hover/active 变实心金底墨字；
  - `views/ActorsView.vue:1387–1410`（`.pk-kind` 胶囊）、`:1452–1482`（`.pk-add.on` 实心金底墨字）；
  - `views/SearchView.vue:839–844`（`.result-tab` 活性态实心金底 + `var(--ink)`）；
  - `components/TagCloud.vue` 搜索区按钮 active 实心金底。
- **现象**：同一筛选栏里矩形 `.chip` 与胶囊 `.more-entry` 并存，选中效果一套金边金填充、一套实心金块；搜索页结果页签也采用实心金块。
- **为什么违和**：全站选中态应有唯一形状和色彩逻辑；金色代表强调，大量实心金块会盖过场灯金克制的气质，且同排控件圆角体系不统一。
- **建议改法**：在 `app.css` 固化「选中 = 金边 + `--ac-dim` 淡金底 + 金字」一种样式，形态按控件类型统一为矩形 `--r-s` 或胶囊 `--r-full`，并让 FilterBar / TagEntry / Actors / Search / TagCloud 全部引用同一条规则。

#### A3. 硬编码颜色大量存在，且语义色被写死或错用

- **位置**：
  - `views/DownloadsView.vue:697`（active 背景 `rgba(12,10,9,.22)`）、`:752–785`（进度条 `rgba(0,0,0,.42)` / `rgba(124,191,142,.38)`）、`:796–797`（白色进度文字 + 硬编码阴影）、`:813`、`:855–856`、`:861–864`（`.sp-up` 用 `#f0b072`，不在 `--warn/--lamp` 体系）、`:906–936`、`:939–956`（tooltip `rgba(6,8,10,.84)`）、`:970–972`（`.act.is-danger` `#ff9298`，未用 `--err/--hot`）。
  - `components/DetailSheet.vue:1876`（封面投影）、`:1912`（标题 text-shadow）、`:2369`（BT 磁链左边框 `rgba(156,143,214,.6)`，应走 `--purple/--purple-line`）。
  - `views/ActorsView.vue:1074`（收藏已点 `rgba(227,179,65,.5)`）、`:1355`（危险 hover 边）、`:1407`（无码标签边）。
  - `views/SearchView.vue:858 / 871`（页签计数 active 背景 / 滚动遮罩）。
  - `components/FilterBar.vue:97`（stuck 阴影 `rgba(0,0,0,.18)`）、`components/ConfirmDialog.vue:320`、`components/TagFilter.vue:191`、`components/UpdateNotesDialog.vue:493`（遮罩 `rgba(0,0,0,.55)`）、`settings/SettingsSheet.vue:374 / 389`（遮罩 `rgba(0,0,0,.6)`、投影 `rgba(0,0,0,.5)`）。
  - `App.vue:590`（登录背景金色 radial 渐变直接写 `rgba(227,179,65,.1)`）。
  - `components/LibraryBadge.vue:95–122`（整套硬编码色，且组件未被引用）。
- **现象**：多处颜色绕开 `--ac / --warn / --err / --purple / --scrim / --sh-*` 令牌。
- **为什么违和**：与全局变量体系冲突，浅色主题或统一换肤时这些位置不会跟随；语义色出现 `#f0b072`、`#ff9298` 等近似但不一致的色值。
- **建议改法**：把所有硬编码色替换为对应令牌：遮罩 `--scrim`、投影 `--sh-2/--sh-3`、紫色 `--purple` / `--purple-line`、琥珀 `--warn`、朱红 `--err` / `--err-line`、渐变用 `--ac-dim`；删除或改写 `LibraryBadge.vue`。

#### A4. 普通动作按钮和链接使用了金色，违反「动作不用金」

- **位置**：`components/DetailSheet.vue:2167`（`.d-sec-more` 金字）、`:2669–2691`（`.d-prog-btn.btn-primary` 金边金字）、`:1967` 附近 `.d-zh-btn` 金色；`views/DownloadsView.vue:973–975`（`.act.is-folder` 用 `var(--verd)`）；`settings/DownloaderPanel.vue:458`（`.badge-def` 金底「默认」徽标）；`components/UpdateNotesDialog.vue:530–541`（`.un-close` 金色文字动作）；`settings/SettingsSheet.vue:416 / 454`（左右「返回 / 完成」金色文字）；`settings/RulePanel.vue:493`（stepper hover 变金）。
- **现象**：金色被用作可点击动作的默认颜色，而主按钮已规定纸白底墨字。
- **为什么违和**：全站纪律是金色只用于选中、强调、番号；动作按钮大量用金会导致页面金点过多，主次失衡。
- **建议改法**：动作类文本链接统一用 `--tx-2` / `--tx-1` hover 变亮，或沿用 `.btn-ghost`；详情页进度按钮改回 `.btn-sm` 纸白 / 幽灵体系；`返回/完成` 沿用眼睛中性的导航文字色，焦点态再用金色。

#### A5. 弹层五套实现，断点、遮罩、z-index 与圆角互不一致

- **位置**：
  - `components/Sheet.vue`：桌面 ≥768px 居中，遮罩走全局；
  - `settings/SettingsSheet.vue:372`：桌面 ≥900px 才居中，768–899 平板仍全屏；遮罩与投影硬编码（`:374 / :389`）；
  - `components/UpdateNotesDialog.vue:493 / 776`：遮罩硬编码，手机底部抽屉 + 640px 断点，圆角 `--r-xl`；
  - `components/TagFilter.vue:191`：自建 modal，遮罩硬编码，z-index 为 popup+30，关闭按钮文案由页面传入（`← 返回列表 / ← 返回搜索 / ← 返回`），语义是「关闭」却显示「返回」；
  - `components/ConfirmDialog.vue:320`：自建遮罩 `.55`、z-index popup+20、宽 300；
  - `components/Lightbox.vue:515–649`：全屏黑底白字硬编码，另起 `--z-lightbox: 500` 令牌，不在全局层级表内；
  - `components/sub/SubsSchedSheet.vue`：Sheet 头已有「关闭」，内容底部再放全宽「关闭」按钮（`:155`）。
- **现象**：同一套应用里弹层的居中阈值、遮罩浓度、z 层级、圆角、关闭文案各不相同。
- **为什么违和**：用户在不同弹层会感到尺寸、层级与操作位置跳变；「返回」与「关闭」语义混淆；层级令牌被绕过有堆叠顺序风险。
- **建议改法**：所有模态统一到 `.sheet` / `.sheet-mask` / `--scrim` / `--z-sheet` 体系，断点统一 768px；确需窄抽屉的用同一原子组件加尺寸参数；`--z-lightbox` 纳入 `app.css` 令牌表；TagFilter 关闭按钮改为「关闭」或统一图标；删除 SubsSchedSheet 底部重复关闭按钮。

#### A6. 危险确认按钮与全站危险按钮风格相反

- **位置**：`components/ConfirmDialog.vue`（危险确认按钮实心 `--err` 底 + 纸白字），对照 `app.css:779` `.btn-danger`（透明底 + `--err` 边 + `--err` 字）。
- **现象**：全站普通危险操作是描边朱红按钮，确认弹窗里的危险按钮突然变成整块红色实心。
- **为什么违和**：同一动作语义出现两种视觉强度，且 ConfirmDialog 自造 spinner（0.7s）与全局不一致。
- **建议改法**：ConfirmDialog 直接复用 `.btn-danger` / `.btn` 体系；仅保留焦点 / 确认后的强调态；spinner 改用全局 `.spinner`。

#### A7. 入库状态、促销标签、更新徽标各有多套视觉

- **位置**：
  - 已入库：`poster.css` 的 `.ps-chip`（高 19px、`--r-s`、11px / 800、5px 圆点）对照 `components/DetailSheet.vue:1991–2018` 的 `.d-lib-state`（高 22px、`--r-full`、5px 点）；`components/LibraryBadge.vue` 是第三套「已入库」样式（未被引用）。
  - 促销：`poster.css` 促销实心 `#7cbf8e / #d98a3d`；`components/PickDialog.vue:583–601` 用 warn/ok 的 dim 版；`components/TorrentDetail.vue` 用 `.badge-ok / .badge-warn`；`components/DetailSheet.vue:2262` `.d-tag--promo` 用 `--lamp` 字 + 金底。
  - 更新：`settings/UpdateSection.vue:458–467` `.upd-badge` 圆角 `--r-full` 琥珀；`:538–546` `.upd-dot` 7px 琥珀点；对照设置页状态灯 8px + 3px 光晕、全局 `.badge` 高 17px `--r-s`。
- **现象**：同一语义（已入库 / 促销 / 有新版本）在不同页面换形状、换字号、换底色。
- **为什么违和**：状态视觉不唯一，用户无法形成一致认知，也让组件库失去复用价值。
- **建议改法**：在 `poster.css` 或 `app.css` 定义唯一的状态组件与促销标签规范；PosterStatus、DetailSheet、PickDialog、TorrentDetail 共用一个组件；更新徽标和状态灯统一尺寸与光晕。

### 中等

#### B1. 输入框 / 搜索框的规格和字号不统一

- **位置**：全局 `.input`（app.css:835，高 44、字号 `--fs-subhead` 14px）对照各设置面板 `.inp`（如 `GeneralPanel.vue`、`SitesPanel.vue:377–386`、`ProxyPanel.vue:57–65`，高 44、字号 `--fs-body` 16px）；`views/SearchView.vue:713` `.search-input` 高 48；`views/ActorsView.vue:1250` `.av-search .input` 高 34；`App.vue:644 / 659` `.login-input / .login-btn` 高 46；`views/SearchView.vue:722` `.search-clear` 32×32；`components/TagCloud.vue` 搜索框为 `--r-full` 且 focus 仅描边无全局 focus outline。
- **现象**：同类输入控件高度在 34 / 44 / 46 / 48 间跳变，字号 14 vs 16，圆角 3 / 6 / 胶囊三套。
- **为什么违和**：输入框是全站最高频控件，应统一走 `.input` 规格与焦点环。
- **建议改法**：所有输入统一 `.input`（44 / 14px 或统一 16px）并复用 focus 样式；搜索框若需 48px 作为全局变体在 `app.css` 定义 `.input-lg`；登录输入和按钮回归 44px；清空按钮做 44px 命中区。

#### B2. 行高、进度条高度、紧凑控件尺寸体系分裂

- **位置**：
  - 设置 / 列表行高：`SettingsView.vue:327` 60px、`GeneralPanel.vue:347` 52px、`UpdateSection.vue:478` 44px、`DownloadPanel.vue:260` 48px、`CachePanel.vue` 52px、`TranslatePanel.vue:494` 52px、`ScrapePanel.vue:1209` 52px、`SitesPanel.vue:730` 52px。
  - 进度条：`CachePanel.vue` `.bar` 8px、`DetailSheet.vue:2610` `.d-prog-track` 8px、`DownloadsManageSheet.vue:608` 4px、`TranslatePanel.vue:634` 6 / 4px。
  - 紧凑控件尺寸：`RulePanel.vue` 28 / 36 / 44 混用（`:381 / :359 / :421`）、`DownloaderPanel.vue:350` `.add-btn` 36、`SitesPanel.vue:846` `.mini-btn` 32、`ScrapePanel.vue:1478` `.seg-btn` 32。
- **现象**：同一类「设置行」在 8 个面板里有 5 种行高；进度条 4 / 6 / 8 三种粗细；紧凑控件 28–44 无规律分布。
- **为什么违和**：页面切换时行密度变化明显，视觉节奏不统一。
- **建议改法**：收敛为两档行高令牌（如常规 52 / 大行 60）并统一应用；进度条统一 4px（细）与 8px（大）两种并写入令牌；紧凑控件统一 `--touch-secondary` 32，配 `::after` 44 命中区。

#### B3. 分区标题四套样式并存

- **位置**：
  - 设置页 `.sec-title`（`GeneralPanel.vue:317–340`、`ScrapePanel.vue:1161`、`SitesPanel.vue:640`）：3×13 金色竖条 + 13 / 600 `--tx-3` + 发丝线；
  - `UpdateSection.vue:432–456` 复制一套 `.group-title / .gt-mark`；
  - `components/DetailSheet.vue:2152–2162` `.d-sec-title`：14 / 600 `--tx-1`，无金条无发丝线；
  - `components/TorrentDetail.vue:405–410` `.td-r-title`：13px `--tx-4`，无金条；
  - `components/sub/SubsSchedSheet.vue:210–215` `.ss-sec-title` 13 / 600 `--tx-2` 无金条；
  - `components/TagCloud.vue` `.tag-sec-head` 无竖条；`SitesPanel.vue:654` `.fgroup` 金条 3×11（宽度与 sec-title 3×13 不一致）。
- **现象**：同样是分区标题，设置页、详情页、种子详情、订阅调度、标签云呈现五种样式。
- **为什么违和**：分区标题是页面骨架，应有统一层级语言；风格差异让组件间缺少整体感。
- **建议改法**：抽出全局 `.sec-title`（含金条 + 发丝线）与无金条的次级标题 `.sub-title` 两档，详情页与弹层内统一复用；`UpdateSection` 删除重复样式；`SitesPanel` 的 `.fgroup` 对齐 3×13。

#### B4. 空态组件被反复重写，内边距覆盖全局

- **位置**：全局 `.empty`（app.css:934，padding 64 / 28）对照：
  - `SubsView.vue:678` `.subs .empty` padding 48 / 16；
  - `DownloaderPanel.vue` `.empty` padding 30 / 16；
  - `DownloadsManageSheet.vue` 与 `SubsManageSheet.vue` `.mng-empty` padding 36 / 12；
  - `SitesPanel.vue:716` `.empty` padding 28 / 16；
  - `TorrentDetail.vue:405–410` `.td-empty` 自造 13px `--tx-3`；
  - `PickDialog.vue:481–499` `.pk-empty` 自造 15px；
  - `TagCloud.vue` `.tag-empty` 自造。
- **现象**：空态的高度、字号、文案层级各不相同，部分直接覆盖全局 `.empty` 的 padding。
- **为什么违和**：全局已给出统一空态（标题 + 描述），局部重写造成留白和字号跳变。
- **建议改法**：所有空态复用 `.empty / .empty-title / .empty-desc`；弹层和底部列表可使用全局的紧凑变体（在 `app.css` 增加 `.empty-compact`），不在各面板覆盖 padding。

#### B5. 加载 spinner 多套自造，时长与 reduced-motion 处理不统一

- **位置**：全局 `.spinner`（app.css:962）对照：
  - `SearchView.vue:862–869` `.tab-spin` 11px 0.7s；
  - `PtSquareView.vue:954–967` `.foot-spin` 13px 0.7s；
  - `DownloaderPanel.vue:507 / 618` `.spin-xs` 9px、`.dl-spin` 11px；
  - `SitesPanel.vue:1082` `.dl-spin` 11px；
  - `CachePanel.vue:721` `.spinner` 14px 0.7s（同名但未用全局实现）；
  - `DetailSheet.vue:2409` `.d-bt-spin` 12px 0.7s；
  - `PosterCard.vue:235` `.pcard-dl-spin` 9px 0.7s；
  - `ConfirmDialog.vue` 自造 0.7s spinner。
  - 另外 `FilterBar.vue:304–308`、`PickDialog.vue:765–769`、`PosterCard.vue:300` 在 reduced-motion 下把动画改成 2s / 2.5s，与全局 `0.01ms !important` 兜底重复且互相冲突。
- **现象**：同一加载语义存在 8 种尺寸和自建 keyframes，部分局部样式的 reduced-motion 规则实际被全局 `!important` 吞掉。
- **为什么违和**：加载指示是全局原子组件，重复实现导致尺寸和速度漂移；过渡时长没有统一走 `--t-*`。
- **建议改法**：全部改用全局 `.spinner` / `.spinner-sm`（app.css:962 / 971），只按场景选尺寸；删除重复 keyframes 与无效的 reduced-motion 局部覆写，统一依赖全局兜底。

#### B6. 按钮体系自造：测试按钮、更新按钮、添加按钮各写一套

- **位置**：`ProxyPanel.vue:227`、`LibraryPanel.vue:524`、`TranslatePanel.vue`、`ScrapePanel.vue` 的 `.btn-test`（44px 灰底 + 纸白字自造）；`UpdateSection.vue:503–537` `.upd-btn` 仿 `.btn` 另起一套；`DownloaderPanel.vue:350` `.add-btn` 高 36；`GeneralPanel.vue:274` 登录按钮用 `.btn-sm` 32px；`DetailSheet.vue:1967` `.d-zh-btn` 30px；`TagFilter.vue` 返回按钮由页面传入多种文案。
- **现象**：全局已有 `.btn / .btn-primary / .btn-ghost / .btn-sm / .btn-danger`，多个面板仍复制粘贴按钮样式，高度和圆角略有差异。
- **为什么违和**：按钮是基础组件，重复实现导致同功能按钮在不同面板里大小、底色、圆角不完全一致。
- **建议改法**：删除各面板 `.btn-test / .upd-btn / .add-btn / .d-zh-btn` 的视觉实现，直接使用全局类；确需新变体（如测试按钮的次要填充态）在 `app.css` 增补 `.btn-secondary`；登录按钮回归 44px 主按钮规格。

#### B7. 文案与交互语义口径不统一

- **位置**：
  - `settings/DownloaderPanel.vue:210 / 225` 用「测连接」「连接中」，而 `settings/LibraryPanel.vue:289` 等其他面板用「测试连接」「测试中」；
  - `views/DiscoverView.vue:660–661`「重新抓取列表 / 正在重新抓取」vs `views/PtSquareView.vue:752–753`「刷新列表 / 正在抓取站点」；
  - 空态指引 `DiscoverView.vue:778`「也可以点右上角重新抓取一次」与 `PtSquareView.vue` 同类「点右上角刷新再试」，但 FilterBar 右上刷新只有图标无文字标签；
  - `views/SubsView.vue` 页签「订阅中 / 已订阅」语义易混，实际含义要到 aria-label（`:390 / :400`）才能区分；
  - `views/ActorsView.vue` 等处返回按钮「← 返回」/「返回」/关闭写法并存；`SubsSchedSheet.vue:155` 重复「关闭」；
  - `TagFilter.vue` 关闭按钮文案「← 返回列表 / ← 返回搜索 / ← 返回」由外部传入。
- **现象**：同一动作多种叫法，空态指向的控件无文字标识。
- **为什么违和**：文案口径与交互语义不一致，增加用户理解成本。
- **建议改法**：统一动词：抓取类统一「刷新 / 正在刷新」或「重新抓取 / 正在重新抓取」二选一；连接测试统一「测试连接 / 测试中」；刷新按钮在窄屏给出文字或 `aria-label` 且空态文案点名「右上角刷新按钮」；订阅页签改为「下载中 / 已完成」并在标题旁给出说明；关闭一律用「关闭」。

#### B8. 横向滚动与卡片角标存在拥挤 / 遮挡风险

- **位置**：
  - `views/ActorsView.vue:1201–1217` `.pf-tags` 横滑无滚动提示；`components/DetailSheet.vue:2202–2215` `.d-tags` 横滑无提示；`components/FilterBar.vue` `.filters.stuck .filters-inner` 吸顶后横滑无提示；
  - `views/ActorsView.vue` `.pk-grid` 在 360px 以下仍 3 列；
  - `views/DownloadsView.vue:825–842 / 906–936` `.card-acts` 绝对定位 `right: 6px; bottom: 6px`，coarse 改到 `top: 6px; right: 6px`，最多 5 个 26px 按钮叠在封面角落，可能压住右上 / 左上状态与促销角标。
- **现象**：窄屏下筛选标签和详情标签横向挤出屏幕但没有渐隐或箭头提示；下载卡操作按钮在触屏移到封面顶部后与角标争夺同一角落。
- **为什么违和**：详情页已经大量使用横向滚动标签，缺少可滚动提示会显得内容被截断；角标与操作按钮重叠会破坏 `posterBadges.js` 的清晰角标顺序。
- **建议改法**：横向滚动容器统一加右缘渐隐或滚动阴影；`.pk-grid` 在 `<360px` 降为 2 列；下载卡操作按钮改为卡片底部固定操作栏或收进「更多」菜单，不在封面角落叠加。

#### B9. 圆角与投影使用不统一

- **位置**：全局圆角阶梯 `--r-s/m/l/xl` 与 `--r-full`；对照 `views/SearchView.vue:839`（结果页签用胶囊）、`views/ActorsView.vue:1156`（`.pf-tag` 胶囊）、`components/TagEntry.vue` 胶囊 vs 同排 `.chip` 矩形；`components/TagCloud.vue` 搜索框 `--r-full` vs `.input` `--r-m`；`UpdateNotesDialog.vue` `.un-btn` 用 `--r-s` vs `.btn` `--r-m`；`App.vue:644` `.login-err` 用 `--r-s` 左竖线 vs 全局 `.errbar` `--r-m`；`CachePanel.vue:457` `.bar` 4px、`DiscoverView.vue:883` `.skel-line` 2px 非令牌圆角；`poster.css` `.poster-card` 使用 `var(--sh-1)`，与 `.card` 无投影原则不同；`DetailSheet.vue:1876` 封面投影硬编码。
- **现象**：相近控件在不同页面使用不同圆角与阴影口径；有的卡片带投影、有的不带。
- **为什么违和**：圆角与投影是组件识别度的核心，同一功能的控件形状不统一会显得割裂。
- **建议改法**：明确「筛选类芯片 = 矩形 `--r-s`，可关闭标签 = 胶囊」两类并固化；页签在 `.chip` 与胶囊中选一种；卡片统一无投影，仅浮层使用 `--sh-*`；非令牌小圆角归入 `--r-s` 或 `--r-full`。

### 轻微

#### C1. 个别硬编码字号与非令牌 rem 字号

- **位置**：`components/TagCloud.vue:193` 18px、`settings/CachePanel.vue:444` 24px、`settings/RulePanel.vue:381` 13px、`views/SearchView.vue:852` 11px；`views/ActorsView.vue:1111` `1.9rem`、`:1299` `1.4rem`。
- **现象**：数字上大多与现有字阶接近，但绕过了 `--fs-*` 令牌。
- **为什么违和**：全局规则要求字号统一走令牌，硬编码值不随主题 / 系统字号缩放。
- **建议改法**：分别替换为 `--fs-title3`（18）、`--fs-title1`（24）、`--fs-footnote`（13）、`--fs-caption2`（11）；`rem` 字号改为对应 `--fs-title1 / --fs-title2` 或新增令牌。

#### C2. 变量 fallback 写错，掩盖了令牌拼写问题

- **位置**：`components/PickDialog.vue:382` `var(--fs-headline, 1.06rem)`；`settings/SettingsHome.vue` 用 `var(--fs-title3, 1.25rem)`（而 `--fs-title3` 实际为 1.125rem）。
- **现象**：主值若因拼写失效会静默回落到不一致的字号。
- **为什么违和**：fallback 数值与真实令牌不符，让设计系统出现隐藏分叉。
- **建议改法**：去掉错误 fallback，直接写 `var(--fs-headline)` / `var(--fs-title3)`；对全局令牌使用做一次 grep 清理。

#### C3. 未被引用的旧组件与重复样式维护

- **位置**：`settings/SettingsHome.vue`、`settings/GroupPage.vue`、`components/LibraryBadge.vue` 均无任何 import（GroupPage 只在注释中出现）；`DownloadsManageSheet.vue` 与 `SubsManageSheet.vue` 各自复制一份 `.mng-*` 样式（`:490` / `:665`）；`UpdateNotesDialog.vue` 的 `.un-items` 类模板未使用。
- **现象**：旧组件保留在源码中，带着过时的视觉（SettingsHome 7px 状态灯 / 错误 fallback、LibraryBadge 硬编码色）；两个管理抽屉样式重复。
- **为什么违和**：未被使用的旧样式会误导后续维护，重复样式容易改一处漏一处。
- **建议改法**：删除死组件与未使用 CSS；把 `.mng-*` 样式抽为共享样式或共享组件；在 CI 或审查清单中增加未引用文件检查。

#### C4. z-index 字面量散落，绕过全局层级令牌

- **位置**：`settings/SectionNav.vue:65` `z-index: 6`；`components/downloads/DownloadsManageSheet.vue:664` 与 `components/subs/SubsManageSheet.vue:941` `z-index: 5`；`components/LibraryBadge.vue:88` `4`；`components/PosterCard.vue:249` `2`；`views/DownloadsView.vue:803 / 834 / 945` `1 / 5 / 30`；`components/Lightbox.vue:515–517` 新造 `--z-lightbox: 500`。
- **现象**：局部层级使用小整数，与全局 100 / 200 / 210 / 300 / 400 不衔接。
- **为什么违和**：组件内的小 z-index 在弹层或吸顶栏出现时容易失控，Lightbox 的 500 又不在令牌表内。
- **建议改法**：卡片内元素改用 `isolation: isolate` + 局部 1 / 2 / 3；吸顶导航用 `--z-sticky`；Lightbox 令牌补充进 `app.css` 的层级表并取 `--z-fullscreen` 相邻值。

#### C5. 非令牌进度条圆角与局部组件高度特例

- **位置**：`settings/CachePanel.vue:457` 圆角 `4px`、`views/DiscoverView.vue:883` 圆角 `2px`、`settings/ScrapePanel.vue:1175` / `SitesPanel.vue:654` 竖条圆角 `1px`。
- **现象**：这些数值在视觉上接近 `--r-s` / `--r-full`，但未走令牌。
- **为什么违和**：令牌化不完整，未来统一调整圆角时会漏掉。
- **建议改法**：进度条统一使用 `--r-full` 或 `--r-s`；骨架线使用 `--r-s`；细竖条使用 `--r-full`。

#### C6. 过渡时长与局部动画没有全部使用 `--t-* / --ease`

- **位置**：`SearchView.vue:862–869`、`PtSquareView.vue:954–967`、`DownloaderPanel.vue`、`DetailSheet.vue:2409`、`PosterCard.vue:235` 的 0.7s linear 自造旋转；`FilterBar.vue:304–308`、`PickDialog.vue:765–769`、`PosterCard.vue:300` 的 2s / 2.5s reduced-motion 覆写。
- **现象**：动画时长和缓动未引用设计令牌，部分兜底规则与全局 `prefers-reduced-motion` 重复。
- **为什么违和**：全局已有 `--t-micro / --t-fast / --t-view / --t-mid` 与 `--ease*`，局部硬编码会让动效节奏漂移。
- **建议改法**：统一使用令牌并删除无效的局部 reduced-motion 规则；旋转加载只保留全局 `.spinner` 一处定义。

#### C7. 设置页表单行 / 提示文字的局部细节不齐

- **位置**：`settings/GeneralPanel.vue:274` 登录区「取消 / 登录」用 `.btn-sm`（32px）夹在 44px 输入框旁；`:384–406` `.warn-box / .err-box` 圆角 `--r-s`、左边框 2px，对照全局 `.errbar`（app.css:1010）`--r-m`；`SitesPanel.vue` `.switch-row` 44px vs 其他面板 `TranslatePanel.vue:494` 52px；`SubsManageSheet.vue:1047` 底部操作区按钮竖排全宽，与其他抽屉底部横排不一致。
- **现象**：同类表单行和提示框在不同面板里边距、圆角、按钮高度有小幅差异。
- **为什么违和**：细节不一致累积后会让面板之间缺少统一质感。
- **建议改法**：登录区和所有表单操作按钮回到 `.btn` 44px 体系；警示框统一使用全局 `.warn-box / .errbar`（`--r-m`）；开关行统一 52px；抽屉底部操作区统一一种排布（建议主按钮全宽 + 次按钮全宽或横排，全应用一致）。

## 建议优先级

1. **A1 触屏命中区**：影响移动端可用性，属于「点不到」的功能性问题，优先修；先处理 Actors 标签、DetailSheet 图标按钮、Search 热词、FilterBar 手机端 34px 覆盖。
2. **A2 选中态 + A4 金色动作按钮**：决定全应用的视觉主调与交互识别，先固化 `.chip` / 选中态规则和「动作不用金」纪律，再清理各页实心金块。
3. **A3 硬编码色 + A5 弹层五套 + A6 ConfirmDialog 危险按钮**：影响主题切换与所有模态体验，统一令牌与 `.sheet` / `.btn-danger` 后，后续页面改造成本最低。
4. **A7 状态 / 促销 / 更新徽标**：统一状态视觉定义，避免「已入库」「促销」在不同页变形。
5. **B1 / B2 / B3 输入框、行高、分区标题**：这三类控件覆盖所有页面，收敛为令牌和全局类可一次性降低界面碎片感。
6. **B4 / B5 空态与加载**：统一复用 `.empty` 与 `.spinner`，消除局部覆盖和重复动画。
7. **B7 文案口径**：与功能改动同步修正，统一动词和空态指引，避免用户误解。
8. **其余 B8 / B9 / C1–C7**：作为清理项随相关页面改造顺手处理；死组件和字面量 z-index 可在 JS/样式整理时集中清理。
