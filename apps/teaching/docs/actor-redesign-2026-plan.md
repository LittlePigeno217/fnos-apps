# 演员页完整重设计方案（2026）

工作目录：`apps/teaching`；功能版本 1.3.2；Vue 3 + Vite 内联单文件 + FastAPI / uvicorn UDS。
范围：只读输出方案，不改源码。数据契约保持 `GET/POST/DELETE /api/favs`、`GET /api/actors`、`GET /api/actor?name=&page=` 不变。页面保留「收藏列表 → 点演员看作品史」两级结构。

## 1. 设计目标与现状问题

### 1.1 设计目标

1. 保留现有两级下钻：一级收藏列表负责找人、搜索、添加、取消收藏；二级作品史负责档案卡、题材筛选与代表作品海报墙。
2. 视觉沿用现有「A 影院档案」设计系统：墨黑绒幕 + 场灯金、发丝线卡片、无卡片投影、浅色主题走同一套语义令牌。
3. 建立档案卡与演员卡的信息层级：一张卡只承担一种表达，去掉重复姓名、灰字小字旁白和隐藏操作。
4. 作品墙复用 `.archive-grid` 与 `PosterCard`，与发现页 / 订阅页保持同一海报口径，不在演员页单独改海报列数或卡片外观。
5. 全页可访问：键盘可达、焦点可回、系统返回逐层回退、触屏命中区不低于 44px，所有说明文案并入正常字号正文或控件标签。
6. 320 至 2560 全宽度无横向溢出；预览页与真实应用的两级结构保持一致。

### 1.2 现状问题与证据

**预览结构与真实应用不一致**

- `docs/preview/stage.html:1900-1935` 的 `viewActors()` 仍是「作品史 / 收藏列表」顶部页签（`stage.html:1929`）；真实应用没有页签，是列表页与作品史页二选一（`frontend/src/views/ActorsView.vue:690-834` 与 `ActorsView.vue:837-902`）。
- 预览「作品史」把档案卡、代表作品、收藏演员网格堆在同一屏（`stage.html:1906-1921`），与真实应用「点开演员后整页进入作品史」不符；预览里的「收藏演员」区在真实二级页并不存在。
- 预览演员卡与「添加演员」都打开 `entity-sheet`（`stage.html:1903`、`stage.html:1931`）；`entity-sheet` 实际是「演员 / 标签实体」浮层（`stage.html:2214-2226`），不是挑选弹层。真实应用的挑选弹层（`ActorsView.vue:906-993`）在预览里没有对应注入项。
- 预览演员卡写死「128 部」副行（`stage.html:1901-1903`），但真实收藏接口 `GET /api/favs` 只返回 `name / zh / avatar / jid`（`fnos/app/server/backend/db/conn.py:679-690`、`fnos/app/server/backend/api/compat.py:1001-1007`），没有作品数字段。方案不得虚构作品数。

**样式重复与遗留覆盖**

- `ActorsView.vue:1572-1604` 存在第二套「定版预览 view-actors」样式块，再次声明 `.profile`、`.pf-avatar`、`.pf-name`、`.pf-zh`、`.av-title`、`.works`，覆盖了前半套样式（`ActorsView.vue:1102-1144`）。最终生效值为 `--bg-1` 背景、`--r-m` 圆角、64px 头像、20px 姓名、13px 中文名。
- 后半套样式使用 20px / 13px 硬编码（`ActorsView.vue:1587-1600`），没有使用字号令牌，且与前半套意图冲突，是后续改样式的直接风险点。

**页面层级与文案**

- 一级列表没有任何页面主标题：进入页签后直接是吸顶工具栏（`ActorsView.vue:855-867`），缺少「收藏演员」这一视觉与读屏入口；预览反而有「收藏演员 · 8 位」章节标题（`stage.html:1923`）。
- 二级档案姓名出现两次：顶部 `av-title`（`ActorsView.vue:698`）与档案卡 `pf-name`（`ActorsView.vue:727`）；中文名被拆成 13px 灰字 `.pf-zh`（`ActorsView.vue:1140-1144`）。后端实体已返回 `aliases`（`tests/python/test_actor_page_total.py:69-74`），模板完全没有展示别名。
- 档案字段是典型的小字注释：`dt` 11px（`--fs-caption2`，`ActorsView.vue:1156-1159`）、`dd` 13px（`ActorsView.vue:1160-1166`）；`作品` 数值直接取 `worksTotal || '—'`（`ActorsView.vue:730`），没有单位，也没有说明总数口径。
- 筛选状态说明 `filter-note` 为 13px 灰字（`ActorsView.vue:1219-1223`），并且「清除筛选」按钮只出现在标签行内（`ActorsView.vue:748-750`），移动端标签行是横向滚动并带渐隐遮罩（`ActorsView.vue:1224-1243`），按钮可能被滚出可视区。
- 作品区标题永远写「代表作品」（`ActorsView.vue:755`），筛选后没有把标题与计数切换为筛选结果口径。

**话题标签筛选**

- 桌面端 `.pf-tags` 被限制为右对齐、最大宽度 52%（`ActorsView.vue:1167-1174`），标签数量多时被迫挤压；移动端改成单行横向滚动（`ActorsView.vue:1228-1238`），用户容易看不到被隐藏的标签与清除入口。
- 标签视觉高度 24px、字号 11px（`ActorsView.vue:1175-1188`），只靠 `::after` 在触屏上补到 44px（`ActorsView.vue:1244-1261`）；桌面端视觉与点击目标都偏小。
- 筛选无结果空态只写「换个标签，或点『清除筛选』看全部」，但空态块里没有清除按钮（`ActorsView.vue:766-771`）；用户需要回到上方标签行找入口。

**演员卡与网格**

- 演员卡只有头像与姓名（`ActorsView.vue:873-901`），姓名 12px（`var(--fs-caption1)`，`ActorsView.vue:1344-1352`），没有第二行信息；与预览的「姓名 + 作品数」结构不一致。
- 取消收藏是无文字的小叉按钮，24px 视觉尺寸，默认 `opacity: 0`，仅悬停 / 聚焦 / 触屏显示（`ActorsView.vue:1355-1394`），可发现性差；点击立即删除，没有确认与撤销路径。
- 网格使用 `auto-fill, minmax(96px, 1fr)`，480 以下强行 3 列，768 起 `minmax(108px)`（`ActorsView.vue:1302-1309`、`ActorsView.vue:1551-1571`）。桌面 1440 内容宽约 1352px 时可排出约 11 列，头像过小，与全站海报 6 列封顶的节奏不匹配；320 宽度 3 列时卡片仅约 88px。

**触屏命中区与控件尺寸**

- 返回按钮与收藏按钮视觉高 36px、文字 13px（`ActorsView.vue:1036-1070`），仅在 `(pointer: coarse)` 下用伪元素扩到 44px（`ActorsView.vue:1082-1099`）；桌面端仍低于 44px。
- 挑选弹层分类按钮桌面 32px（`ActorsView.vue:1429-1461`），加号按钮 32px（`ActorsView.vue:1494-1524`），分页按钮 32px 且没有触屏放大规则（`ActorsView.vue:1533-1545`）；分页信息 13px 灰字（`ActorsView.vue:1546-1549`），加号是无文字图标。
- 全局按钮 / 输入框默认 12px（`frontend/src/styles/app.css:600-616`、`app.css:753-762`），演员页的控件需要局部提升到 14px 以上，否则继续出现小字。

**挑选弹层的问题**

- 搜索只在当前页做本地过滤（`ActorsView.vue:56-63`），空态却写「没有匹配『q』的演员」（`ActorsView.vue:943`），会让用户误以为全库搜索都没有；翻页才可能找到。
- 加载失败时 `loadRank` 把 `pickerRows` 置空（`ActorsView.vue:270-273`），模板回落到「演员榜里的人都已收藏。」（`ActorsView.vue:944`），把网络错误显示成空数据。弹层没有独立的错误态与重试按钮。
- 已收藏提示只在 `pickerShown` 为空时显示（`ActorsView.vue:940-942`）；如果搜索词同时命中已收藏与未收藏演员，已收藏提示消失。
- `role="tablist"` 的分类按钮（`ActorsView.vue:908-920`）没有方向键切换与 roving tabindex，全部进入 Tab 序列；分页按钮缺少当前页 / 总页数的完整语义。

**作品史、空态与状态表达**

- 作品空态把「源站没有作品」与「站点暂时不可达」写在同一句（`ActorsView.vue:766-771`），但请求失败已经走 `errbar`（`ActorsView.vue:762-765`），成功但空数据时误导用户。
- 加载态只有一行「正在加载… / 正在加载作品史…」（`ActorsView.vue:759-761`、`ActorsView.vue:838-840`），没有骨架；列表搜索无结果空态没有「清空搜索」按钮（`ActorsView.vue:869-872`）。
- 作品墙 `PosterCard` 使用正确且与全站一致（`ActorsView.vue:772-821`），下载 / 订阅悬浮操作 26×24 视觉尺寸并在触屏用 `::after` 扩到 44px（`frontend/src/styles/poster.css:353-364`、`poster.css:436-443`）；这一部分保留。

## 2. 信息架构（两级结构不变）

### 2.1 一级：收藏列表

自上而下顺序固定：

1. **页面头部**：`h1`「收藏演员」24px；右侧同行显示数量「共 N 位」16px；主操作「添加演员」按钮，打开挑选弹层 `Sheet`。
2. **吸顶工具栏**：只保留搜索框与清空按钮。复用 `.sticky-bar`（`app.css:580-590`）的贴顶、安全区、玻璃底与通栏留白；搜索框带图标、可见标签与 `aria-label`，输入 16px，高度 44px。
3. **内容区**按状态切换：
   - 加载：演员卡骨架网格，`aria-busy="true"`，保留 44px 行高以上的正常字号状态文本供读屏。
   - 错误：`errbar` 错误条，16px 文案说明「收藏列表加载失败」，提供「重试」按钮（44px）。
   - 收藏为空：`h2`「还没有收藏演员」18px + 16px 正文「在演员榜挑人，或在影片详情点演员头像收藏。」+ 主按钮「从演员榜挑选」。
   - 搜索无结果：`h2`「没有匹配的演员」18px + 16px 正文「换一个日文名或中文名试试。」+ 按钮「清空搜索」。
   - 有结果：演员卡网格。
4. **演员卡结构**（每张卡三个可独立操作的部分，互不嵌套）：
   - 整卡打开按钮：圆形头像、主姓名 16px、第二行 14px（作品数或替代信息，见 3.3）。
   - 取消收藏按钮：独立文字按钮「取消收藏」14px，常显；点击调用 `confirmDialog`（`frontend/src/components/confirm.js:29-46`）确认后调用 `DELETE /api/favs?name=`。
   - 不把取消按钮嵌套在打开按钮内部，避免 `<button>` 嵌套导致的键盘与读屏问题；与 `PosterCard` 的「同级按钮」做法一致（`frontend/src/components/PosterCard.vue:250-286`）。
5. **收藏数据键与归一**：继续以 `name` 作为收藏主键（`ActorsView.vue:316-325`）；显示名统一走 `displayName()`（`ActorsView.vue:217-219`）；头像统一走 `avatarOf()` / `avatarSrc()`，`avatar` 与 `avatar_url` 都收（`ActorsView.vue:229-243`）。新增卡片严格只读这两个入口。

### 2.2 二级：作品史

1. **吸顶页头**：返回按钮「返回」+ 标题「作品史」+ 右侧收藏切换按钮（`已收藏` / `收藏`，`aria-pressed`）。复用 `.sticky-bar` 玻璃底与 `--z-sticky`。焦点管理见第 4 节。
2. **档案卡**：头像、主姓名、别名行、资料字段行、热门题材筛选行（见 3.4），全部放在一张 `--r-l` 卡片中。
3. **筛选状态栏**：仅在 `activeTag` 非空时出现；正常字号正文 + 「清除筛选」按钮，紧接在档案卡下方（见 3.4）。状态文案包含题材名与当前显示数量。
4. **作品区标题行**：`h2` 默认「代表作品」；有筛选时切换为「筛选结果」。右侧 14px 计数「共 N 部」或「已显示 N 部」。
5. **作品墙**：`div.works.archive-grid` + `PosterCard`，props 与现状一致：`tag="div"`、`:movie`、`:cover="m.cover || m.cover_url"`、首 6 张 `eager`、首张 `priority`、`:show-badges="false"`、`:badge-items="posterBadgeItems(m)"`、`:promo="posterPromo(m)"`、`title-fallback`、`:date`、`:show-duration="false"`、`:aria-label`、`@tap="openFilm(m)"`（`ActorsView.vue:772-821`）。`#acts` 内保留下载与订阅两个同级按钮。
6. **分页与自动加载**：保留滚动阈值 240、`worksSeq` 丢弃过期响应、只对未筛选请求更新 `worksTotal`（`ActorsView.vue:407-499`、`ActorsView.vue:505-528`）。底部「加载更多作品（已显示 N 部）」按钮为 44px 触屏高度 / 14px 文字；加载中显示 spinner 与「加载中…」。
7. **作品状态**：
   - 首屏加载：`.works.archive-grid` 位置渲染 6 个海报骨架，不改变布局高度节奏。
   - 首屏错误：错误条 16px 文案 + 「重试」按钮。
   - 无作品：`h2`「暂无作品记录」+ 16px 正文「javdb 上没有这位演员的作品记录。」；不再合并「站点不可达」。
   - 筛选无结果：`h2`「没有匹配的作品」+ 16px 正文「当前题材下没有作品，清除筛选可查看全部。」+ 按钮「清除筛选」。
   - 后续页加载失败：保留已有作品，底部错误条 + 「重试」按钮，不自动重复请求（保留现有 `worksError` 防重逻辑）。
8. **数据回填**：保留实体回填（`picked` 并入 `entity`、`avatar_url`、`zh`、`jid`，`ActorsView.vue:451-482`）与老收藏补 `jid` 的逻辑；回填后的 `aliases` 直接用于别名行。

### 2.3 挑选弹层（Sheet）

1. 标题「从演员榜挑选」，使用现有 `Sheet`（`frontend/src/components/Sheet.vue`）的底部抽屉 / 桌面居中、ESC、遮罩点击、焦点圈定、背景 inert、离场动画与系统返回层。
2. 顶部三分类页签：有码 / 无码 / 欧美，`role="tablist"` + `role="tab"` + `aria-selected`，支持左右方向键、Home / End 与 roving tabindex。
3. 可见标签「搜索本页演员」14px + 输入框（placeholder 示例「输入日文或中文名」，输入 16px，高度 44px）。本地过滤只覆盖当前页，空态文案明确写「本页」并提示翻页。
4. 内容区：
   - 加载：骨架 / 加载行，`aria-busy="true"`。
   - 错误：独立错误态 16px 文案 + 「重试」按钮，不再把错误显示成空数据（新增 `pickerError`）。
   - 空态：有已收藏命中时先显示 16px 已收藏提示「已收藏：…」；无命中时写「本页没有匹配『q』的演员，翻页可继续查找。」；无搜索词且无数据时写「这一页的演员都已收藏。」
   - 列表：演员挑选卡网格（头像、姓名 16px、「收藏 / 已收藏」文字按钮）。
5. 底部固定分页：上一页 / 第 N 页 / 共 M 页 / 下一页；按钮 44px，页码文本 14px；加载中禁用。
6. 添加动作：保留 `POST /api/favs` 参数归一（原始头像地址，不传代理后的地址，`ActorsView.vue:290-310`）；成功后按钮切「已收藏」并禁用，toast 提示。

### 2.4 数据与状态不变项

- `favs` 无作品数字段是契约事实；一级卡片第二行的取值优先级与降级在 3.3 明确。
- `worksTotal` 只认源站总数，筛选与翻页不改写（保留 `ActorsView.vue:446-450`）。
- 热门标签优先用接口 `hot_tags`，没有时退回作品自带标签（`ActorsView.vue:95-110`）；源站标签码由接口过滤，前端码由本地过滤（`ActorsView.vue:118-125`）。
- 系统返回层：保留 `useBackLayer(pickerOpen)`（`ActorsView.vue:247`）与 `pushBackLayer(actorBack)` / `popBackLayer`（`ActorsView.vue:393-405`）；`tests/python/test_optimizations.py:880-891` 依赖 `pushBackLayer`、`popBackLayer`、`watch(` 与 `actorBack`，必须保留这些标识。
- 图片代理：保留 `avatarOf()` 中 `imgUrl(a?.avatar || a?.avatar_url || '')` 与 `:cover="m.cover || m.cover_url"`，满足 `tests/python/test_optimizations.py:1059-1086` 的代理断言。


## 3. 视觉重做方案

### 3.1 令牌与尺寸

全部沿用 `frontend/src/styles/app.css:30-177`，不新增设计体系，不写硬编码色值。

- 背景：`--bg-0` `#0a0a0b`、`--bg-1` `#111112`、`--bg-2` `#19191a`、`--bg-3` `#202021`、`--bg-4` `#29292a`；浅色主题由对应令牌块反转。
- 文字：`--tx-1` `#ffffff`、`--tx-2` `#d4d4d8`、`--tx-3` `#a1a1aa`；文案只用前两级。
- 强调：`--verd` `#e3b341`、`--ac-dim`、`--ac-line`、`--ac-ring`；语义色 `--ok` `#7cbf8e`、`--err-text` `#e07a80`、`--info` `#7aa7c7`。
- 发丝线：`--bd`、`--bd-2`。
- 圆角：`--r-s` 4、`--r-m` 8、`--r-l` 10、`--r-xl` 12、`--r-full` 999 px；卡片 `--r-l`、控件 `--r-m`、弹层 `--r-xl`。
- 间距：4 的倍数，常用 4 / 8 / 12 / 16 / 20 / 24 / 28 / 32 px。
- 主区留白：`--main-pad` 与 `--view-pad`，手机 0 + 16，768 起 20 + 16，1024 起 28 + 16；内容最大 1440 居中（`app.css:1329-1378`、`app.css:1784-1792`）。
- 层级与动效：`--z-sticky` 100、`--z-sheet` 210、`--z-toast` 9999（`app.css:34-43`）；`--t-fast` 0.2s、`--t-view` 0.24s，减弱动效时关闭位移。
- 触屏命中区：`--touch-min` 44px（`app.css:150`）。

### 3.2 字号与「禁止小字注释」落地

本页页面自己输出的文字最低 14px，只用 `--fs-subhead`（14px）、`--fs-headline` / `--fs-body`（16px）、`--fs-title3`（18px）、`--fs-title2`（20px）、`--fs-title1`（24px）。本页 scoped 样式禁止 `--fs-footnote`（13px）、`--fs-caption1`（12px）、`--fs-caption2`（11px）及任何小于 14px 的硬编码字号。

说明文字用 `--tx-2`，主文字用 `--tx-1`；`--tx-3` / `--tx-4` 只用于装饰图标。全局按钮、输入框默认 12px（`app.css:607`、`app.css:761`），本页用局部 class 提到 14 / 16px，不改全局组件。海报卡内部文字属于全站海报口径，随 `PosterCard` 保持原样；本页新增说明按下表合并进正常字号正文或控件标签。

| 原位置 | 原表现 | 新表现 |
|---|---|---|
| 档案中文名 `.pf-zh` | 13px 灰字副行 | 「别名：…」16px `--tx-2` 正文行，合并原名与 `aliases` |
| 资料字段 `dt` / `dd` | 11px 标签 + 13px 值 | 标签 14px `--tx-2`，值 18px 等宽数字 `--tx-1`，单位 14px `--tx-2` |
| 筛选说明 `.filter-note` | 13px 灰字旁白 | 筛选状态栏 14px 正文 + 「清除筛选」按钮 |
| 列表数量 `.av-count` | 13px 灰字 | 页面头部「共 N 位」16px `--tx-2` |
| 演员卡第二行 | 预览 11px 灰字 | 14px `--tx-2` 信息行 |
| 挑选弹层提示 `.pk-note` | 13px 灰字居中 | 16px `--tx-2` 正文块 |
| 分页信息 `.pk-page-info` | 13px 灰字 | 14px `--tx-2` 页码文本 |
| 取消收藏控件 | 24px 无文字小叉 | 「取消收藏」14px 文字按钮 |
| 标题括号补充、灰色小标签、免责声明、警告条 | 辅助文案 | 删除；必要信息写成 16px 正文或控件自己的可见标签 |

### 3.3 演员卡（一级）

```
┌─────────────────────┐
│     （ 圆形头像 ）    │   64 / 72 / 84 px
│     演员姓名          │   16px / 600，单行省略
│     128 部作品        │   14px --tx-2，单行省略
├─────────────────────┤
│       取消收藏        │   14px --tx-2，常显
└─────────────────────┘
```

- 卡面：`--bg-1` 底、1px `--bd` 边、`--r-l` 圆角、padding 10px（480 起 12px）；无投影；悬停边框 `--bd-2`；聚焦 2px `--ac-ring` 焦点环并切 `--verd` 边。
- 头像：圆形，直径 64px（≤479）、72px（480–1023）、84px（≥1024）；`--bg-3` 底、1px `--bd-2` 边、`object-fit: cover`；失败退回首字 24px / 600 `--tx-2`。保留 `avatarOf` / `avatarSrc` 与 `badAvatar` 兜底。
- 姓名：`displayName(a)`，16px / 600 `--tx-1`，单行省略，`title` 留全名。
- 第二行：14px `--tx-2`，优先级如下。第一，收藏记录带 `works_total` / `works_count` / `total` 数字时显示「N 部作品」。第二，`zh` 与 `name` 不同时显示原名 `name`。第三，兜底显示「查看作品史」。当前 `favs` 契约（`conn.py:679-690`、`compat.py:1001-1007`）走第二档或第三档，不编造数字。
- 取消收藏：卡底独立按钮，占满宽度，顶部 1px `--bd` 分隔；文字 14px `--tx-2`；视觉高 36px，触屏 44px；悬停、聚焦文字转 `--err-text`；始终可见，不做悬停才显。
- 骨架：与真实卡片同尺寸的 `--bg-2` 块加圆形占位，脉动只在允许减弱动效之外启用。

### 3.4 档案卡（二级）

```
┌──────────────────────────────────────────────────┐
│  （96px）   演员主姓名                            24px  │
│   avatar    别名：原名、别名一、别名二              16px  │
│             作品总数 128 部   年龄 27 岁   ...          │
│  ──────────────────────────────────────────────  │
│  热门题材  [剧情] [都市] [悬疑] [清除筛选]              │
└──────────────────────────────────────────────────┘
```

- 卡面：`--bg-1` 底、1px `--bd` 边、`--r-l` 圆角；padding 20px（≥1024）/ 16px（480–1023）/ 14px（≤479）；下边距 16px。
- 顶部布局：`display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 16px`（移动 12px），头像与姓名顶部对齐。
- 头像：圆形，直径 96px / 80px / 64px；`--bg-3` 底、1px `--bd-2` 边；失败退回首字 28px / 600 `--tx-2`。
- 姓名：`h2`，取 `displayName(picked)`，24px / 600（≤479 可降 20px），`--tx-1`，允许两行换行，`overflow-wrap: anywhere`，不做单行截断。
- 别名行：16px `--tx-2`，行高 1.5；把与主名不同的 `picked.name`、`picked.zh`、`picked.aliases` 去重后用「、」连接，前缀「别名：」；没有别名时整行不渲染。数据来源见 `tests/python/test_actor_page_total.py:69-74`。
- 资料字段：`dl`，顺序为 作品总数、年龄、身高、罩杯；`dt` 14px `--tx-2`，`dd` 18px `--font-code` `--tx-1`，单位 14px `--tx-2`；桌面横向排列 `gap: 12px 24px`，手机两列网格；未知字段不渲染，作品总数始终显示，无值时显示「—」。
- 热门题材：资料字段下方以 1px `--bd` 分隔；行首可见标签「热门题材」14px `--tx-2`；标签按钮高 36px、触屏 44px，padding 0 14px，`--r-full` 圆角，14px 字，`--bg-3` 底、`--bd-2` 边、`--tx-1` 字；选中态 `--ac-dim` 底、`--ac-line` 边、`--verd` 字；「清除筛选」按钮同样 36 / 44px 高、14px 字，透明底加 `--bd-2` 边；整行 `flex-wrap: wrap`，取消旧的最大宽度限制与横向滚动、渐隐遮罩。
- 筛选状态栏：`activeTag` 非空时显示在档案卡下方；`--bg-2` 底、`--bd` 边、`--r-m` 圆角、padding 10px 12px；正文 14px `--tx-2`「正在筛选：剧情 · 已显示 12 部」；右侧「清除筛选」按钮 14px，桌面视觉 36px、触屏 44px。
- 区块标题行：`h2` 18px / 600 `--tx-1`，右侧计数 14px `--tx-2`；默认「代表作品」，筛选时标题「筛选结果」，计数改为「已显示 N 部」。

### 3.5 作品墙与状态

- 直接使用全局 `.archive-grid`（`app.css:541-577`）与 `PosterCard`；页内只保留 `.works { margin-top: 0 }`，不为演员页另写列数。
- 卡片 props 与 `#acts` 悬浮操作保持现状（`ActorsView.vue:772-821`）：下载、订阅按钮继续 26×24 视觉尺寸，触屏由 `poster.css:436-443` 扩到 44px，悬停或聚焦显现、触屏常显的规则不改。
- 加载更多：按钮最小高 36px、触屏 44px、14px 字；居中，上边距 18px；文案「加载更多作品（已显示 N 部）」，加载中显示 spinner 与「加载中…」。
- 骨架：6 个与海报同宽高比（377 / 538）的 `--bg-2` 块，放进 `.archive-grid`，避免加载完成后布局跳动。
- 首屏错误：错误条 16px 正文加「重试」按钮；后续页错误保留已有作品，在底部显示错误条与「重试」，不自动重复请求。
- 空态一：无作品，`h2` 18px「暂无作品记录」，16px 正文「javdb 上没有这位演员的作品记录。」，不再合并「站点暂时不可达」。
- 空态二：筛选无结果，`h2` 18px「没有匹配的作品」，16px 正文「当前题材下没有作品，清除筛选可查看全部。」，下方提供「清除筛选」按钮，44px 触屏高。

### 3.6 挑选弹层

- 外框、遮罩、焦点与动效沿用 `Sheet` 与 `.sheet`：手机底部抽屉占满宽度，顶部 `--r-xl` 圆角，最大高 92dvh；768 起居中 `min(680px, 88vw)`，1024 起 `min(760px, 82vw)`，最大高 86dvh（`app.css:1335-1346`、`app.css:1376-1378`）；内容区 padding 14px 16px 加安全区（`app.css:1316-1323`）。
- 分类行：三等分按钮，高 36px、触屏 44px，14px 字，`--r-full`；选中态 `--ac-dim` 底、`--ac-line` 边、`--verd` 字；角色 `tablist`、`tab`、`aria-selected`。
- 搜索区：可见标签「搜索本页演员」14px `--tx-2`；输入框高 44px、16px 字、`--r-m`；placeholder 仅作示例「输入日文或中文名」。
- 已收藏提示：搜索词命中已收藏演员时显示，16px `--tx-2`，`--bg-2` 底、`--bd` 边、`--r-m` 圆角、padding 10px 12px；内容「已收藏：姓名」，不再只在结果为空时显示。
- 挑选卡：不加卡面，只保留头像、姓名与按钮；头像 64px（≤479）/ 72px（≥480）；姓名 16px / 600 单行省略；「收藏」按钮宽 100%、高 36px、触屏 44px、14px 字；已收藏态换「已收藏」并禁用，金色边界与 `--ac-dim` 底，按钮宽度不变。
- 错误态：新增 `pickerError` 状态，加载失败时不再把 `pickerRows` 清空后显示「都已收藏」（`ActorsView.vue:270-273`）；内容区显示 16px 正文「演员榜加载失败」与「重试」按钮 44px。
- 空态：无搜索词且无数据时 16px 正文「这一页的演员都已收藏。」；有搜索词且本页无匹配时 16px 正文「本页没有匹配『q』的演员，翻页可继续查找。」，明确搜索范围只到当前页（`ActorsView.vue:56-63`）。
- 加载态：骨架占位和 `aria-busy="true"`，加载行文字 16px；不出现灰色小字。
- 分页条：顶部 1px `--bd` 分隔；上一页、下一页按钮高 44px、14px 字；中间页码 14px `--tx-2`「第 1 页 / 共 12 页」；加载中禁用按钮。

## 4. 交互与可访问性

### 4.1 焦点与滚动

- 一级列表点开演员时记录 `.app-main.scrollTop` 与触发卡片；进入作品史后把 `.app-main.scrollTop` 置 0，焦点移到作品史 `h1` 或返回按钮。
- 二级返回列表后恢复记录的滚动位置，焦点还给刚才那张演员卡的打开按钮；若该卡因搜索条件已不存在，则聚焦搜索框。
- 筛选切换后若作品区完全离开视口，不强行滚动；筛选状态栏使用 `role="status"` 宣告当前题材与数量。

### 4.2 返回层与弹层

- 保留 `useBackLayer(pickerOpen)`（`ActorsView.vue:247`）与演员层 `pushBackLayer(actorBack)`、`popBackLayer`（`ActorsView.vue:393-405`）；从作品史打开影片详情时，详情层压在演员层之上。
- 系统返回顺序：先关挑选弹层，再退作品史，最后退栏目；不得越过演员层直接切走栏目。
- 保留 `actorBack` 函数名与 `watch(` 调用，满足 `tests/python/test_optimizations.py:880-891`。
- 取消收藏走 `confirmDialog`（`frontend/src/components/confirm.js:29-46`）：标题「取消收藏」，正文「将 X 从收藏演员移除？」，`danger: true`，按钮「取消」「取消收藏」；确认后才发 `DELETE /api/favs?name=`。
- `Sheet` 继续负责 ESC、遮罩点击、焦点圈定、背景 inert 与焦点归还 （`frontend/src/components/Sheet.vue:45-207`）；Esc 仅关最上层弹层或确认框。

### 4.3 键盘导航

- 演员卡打开按钮、取消收藏按钮、标签筛选按钮、删除确认按钮全部使用原生 `button`；Tab 顺序与视觉顺序一致，不使用仅 `div` 可点。
- 删除按钮与打开按钮必须是同级节点，不嵌套按钮（参照 `PosterCard.vue:250-286` 的约束）。
- 挑选弹层分类页签使用 roving tabindex：左右方向键移动并切换，Home / End 到首尾，Enter / Space 激活；标签按钮以 `aria-pressed` 表示选中。
- 搜索框 `type="search"`，按 Esc 清空当前输入；有清空按钮时按钮有 `aria-label="清空搜索"`，高度 44px。
- 作品墙沿用 `PosterCard` 的整卡按钮与下载按钮，均为同级原生按钮并提供可读 `aria-label`（`PosterCard.vue:261-286`、`:322-337`）。
- 全局 `:focus-visible` 在演员页内保留：2px `--ac-ring` 焦点环，兼容深色与浅色主题，不因卡片 overflow 被裁切。

### 4.4 触屏命中区与语义

- 全部可点控件在 `(pointer: coarse)` 下最小 44×44px：返回、收藏切换、清空搜索、取消收藏、题材标签、清除筛选、加载更多、重试、分类页签、收藏按钮、分页、海报悬浮操作。
- 桌面视觉高度可保持 36px，但必须通过自身 `min-height` 或伪元素扩到 44px，且扩大后不与相邻控件重叠；间距至少 8px。
- 页面标题层级：一级 `h1`「收藏演员」；二级 `h1`「作品史」，档案姓名 `h2`，作品区 `h2`「代表作品」或「筛选结果」；不得跳级。
- 图片 `alt`：演员头像使用演员姓名；无头像占位提供「无头像」文本替代；海报卡沿用组件既有 `number || title`。
- 状态语义：加载容器 `aria-busy="true"`；筛选结果条 `role="status"`；错误条 `role="alert"`；收藏切换与标签用 `aria-pressed`；挑选弹层页签用 `aria-selected` 与 `aria-controls`，弹层标题与关闭按钮保持 `Sheet` 既有语义。
- 不依赖颜色单独传意：选中标签同时有金色边与字色，并在无障碍文本中通过 `aria-pressed` 表达；删除确认使用危险样式与明确文字。

## 5. 响应式

断点沿用 `app.css` 的标准档位（≤360、361–479、480–767、768–1023、1024–1279、≥1280），不新增自定义断点；所有网格轨道写死列数，不再使用会随宽度无限增长的 `auto-fill` 演员卡列。

内容宽度按 `.app-main` 与 `.actors-view` 留白计算；下表列出的宽度覆盖任务要求的 11 档。

| 视口 | 内容宽 | 演员卡列数 / 单卡宽 | 作品墙列数 / 单卡宽 | 挑选弹层 |
|---|---|---|---|---|
| 320 | 288 | 2 / 139 | 2 / 139 | 底部抽屉，2 列 / 约 139 |
| 360 | 328 | 2 / 159 | 2 / 159 | 底部抽屉，2 列 / 约 159 |
| 390 | 358 | 3 / 约 112 | 2 / 174 | 底部抽屉，3 列 / 约 112 |
| 480 | 448 | 4 / 约 103 | 3 / 约 143 | 底部抽屉，4 列 / 约 104 |
| 640 | 608 | 4 / 约 143 | 4 / 约 145 | 底部抽屉，4 列 / 约 145 |
| 768 | 696 | 4 / 约 164 | 4 / 约 164 | 居中 680 宽，6 列 / 约 99 |
| 1024 | 936 | 5 / 约 176 | 5 / 约 176 | 居中 760 宽，6 列 / 约 113 |
| 1280 | 1192 | 6 / 约 187 | 6 / 约 187 | 居中 760 宽，6 列 / 约 113 |
| 1440 | 1352 | 6 / 约 214 | 6 / 约 214 | 居中 760 宽，6 列 / 约 113 |
| 1920 | 1352 | 6 / 约 214 | 6 / 约 214 | 居中 760 宽，6 列 / 约 113 |
| 2560 | 1352 | 6 / 约 214 | 6 / 约 214 | 居中 760 宽，6 列 / 约 113 |

- 演员卡网格：≤360 用 `repeat(2, minmax(0, 1fr))` 间距 10；361–479 用 3 列；480–767 用 4 列间距 12；768–1023 用 4 列间距 14；1024–1279 用 5 列；≥1280 用 6 列封顶。320 以下不出现横向溢出，卡片按 `minmax(0, 1fr)` 收缩。
- 作品墙列数完全沿用 `.archive-grid`（`app.css:541-577`）：≤360 为 `minmax(104px, 1fr)`，361–767 为 `minmax(126px, 1fr)`，768 起 4 列，1024 起 `minmax(146px, 1fr)`，1280 / 1440 起 6 列。上表 1024 / 1280 / 1440 列为该规则计算结果。
- 档案卡：≤479 头像 64px、姓名可两行、资料字段两列网格、标签换行；480–1023 头像 80px、padding 16px；≥1024 头像 96px、padding 20px、资料字段横排。
- 挑选弹层：<768 底部抽屉宽 100vw，最大高 92dvh，底部 padding 加 `--safe-b`；768–1023 居中 `min(680px, 88vw)`，最大高 86dvh；≥1024 起 `min(760px, 82vw)`，最大高 86dvh；界面不出现横向滚动。

## 6. 预览同步改法

### 6.1 `docs/preview/stage.html`

- 重写 `viewActors()`（`stage.html:1900-1935`）：删除顶部「作品史 / 收藏列表」页签与 `ui.actorsTab`（`stage.html:1604`、`stage.html:2808`），输出一级和二级两个并列块，默认只显示一级。
  - 一级 `div.actor-level[data-actor-level="list"]`：页面头部「收藏演员」、数量、主按钮「添加演员」（`data-open-sub="actor-pick"`）；吸顶搜索栏；演员卡网格含头像、姓名、第二行信息与「取消收藏」按钮。
  - 二级 `div.actor-level[data-actor-level="works"]`（初始 `hidden`）：吸顶页头含返回、标题、收藏切换；档案卡含头像、姓名、别名行、资料字段、热门题材标签；筛选状态条；标题行「代表作品」；`posterGrid()` 作品墙；底部「加载更多作品」。
  - 两级都以全量 HTML 注入页面节点，不用 `v-if` 重绘；用 `data-actor-level` 与 `hidden` 切换显示，`[hidden] { display: none !important }` 已在 `stage.html:24`。
- 状态：在 `ui` 新增 `actorLevel: "list"`、`actorName`、`actorTag`、`actorQuery`、`actorPickKind: "有码"`、`actorPickPage: 1`；删除 `ui.actorsTab`。
- 事件：`handleAction` 增加 `actor-open`（设 `ui.actorLevel = "works"`、`ui.actorTag = ""`）、`actor-back`（设回 `"list"`）、`actor-tag`、`actor-clear-tag`、`actor-fav-toggle`；这些分支不调用整页 `render()`，改调 `syncActorLevels()` 与 `syncInjectedVisibility()`（`stage.html:2671-2690`），保持「切换显示不重建整页」。
- 新增 `syncActorLevels()`：按 `ui.actorLevel` 给两级的 `hidden` 赋值；同步收藏按钮文字与标签 `aria-pressed`；`syncInjectedVisibility()` 末尾调用它，使页面切换后状态仍一致。
- 挑选弹层注入：在 `INJECT_SUBS`（`stage.html:2540-2549`）末尾、状态节点之前增加 `["actor-pick", "演员挑选弹层", 1]`（按现有条目结构填写）；在 `renderInjectedOverlays`（`stage.html:2560-2629`）增加 `actor-pick` 分支，用 `sheetHtml("actor-pick", "从演员榜挑选", body, { z })` 输出底部抽屉 / 桌面面板，内部含三分类页签、搜索本页演员、已收藏提示、三到六列挑选卡与分页条。
- 原 `entity-sheet` 仅保留给「演员 / 标签实体」详情（`stage.html:2214-2226`）；「添加演员」（原 `stage.html:1931`）和演员卡（原 `stage.html:1903`）改绑两级切换或 `actor-pick`，不再打开 `entity-sheet`。
- 旧「作品史」页签中的「收藏演员」网格段落（`stage.html:1906-1921`）删除，预览不再出现真实页没有的二级内容。
- 样式：更新 `stage.html` 内 `.profile`、`.pf-*`、`.av-grid`、`.av-card`（`stage.html:771-808`）到第 3 节尺寸；所有演员页自有文案字号不低于 14px；新增 `.actor-level`、`.pf-alias`、`.pf-tags`、`.filter-state`、`.actor-picker` 等类；作品墙继续使用原有 `posterGrid` 容器与 `.archive-grid` 列规则，不再为演员页单独写列数。
- `renderAllPages` 与 `injectedSummary`（`stage.html:2655-2659`、`stage.html:2706-2712`）无需改逻辑；新增节点由现有遍历自动计入，并在切换时同步 hidden 状态。

### 6.2 `docs/preview/index.html`

- `PAGES`（`index.html:280-284`）保持 10 个主页面不变；「演员」页仍加载 `stage.html`，两级结构在页内完成。
- `SUB_GROUPS`（`index.html:285-292`）新增分组「演员页」，放入子项 `actor-pick / 演员挑选弹层`；`ALL_SUBS`（`index.html:293-296`）自动汇总，不手写计数。
- 全部注入清单（`index.html:377-405`）与状态条（`index.html:465-470`）继续使用动态计算 `PAGES.length + ALL_SUBS.length`，不写死 42 / 32；新增项会自动显示。
- 轮询 / 加载 iframe（`index.html:505-513`、`index.html:577`、`index.html:600`）逻辑不改，仍是每个 iframe 一次性注入 43 项。

### 6.3 注入计数与文档同步

- 注入总数从 42 变为 43：主页面 10 项不变，子页面 / 浮层 32 项变为 33 项，其中设置子面板仍为 12 项。
- 同步更新 `docs/preview/responsive-audit-report.md` 中所有 42 / 32 的写死数字（`:29`、`:34`、`:38`、`:41`、`:63` 等），新增 `actor-pick` 说明；`docs/preview/index.html` 与 `stage.html` 的动态计数保持自动。
- 预览自检：`injectedSummary` 必须输出 10 个 `[data-injected-page]`、33 个 `[data-injected-sub]`、12 个设置面板；页面切换和演员两级切换后数量不变。
- 挑选弹层在 320、390、768、1024、1440 宽度下不得被 Tab 栏遮住，底部安全区由 `.sheet` 的 padding 保证。

## 7. 改动清单与验收标准

### 7.1 涉及文件

实施阶段预计改动以下文件，本只读轮均未修改：

- `apps/teaching/frontend/src/views/ActorsView.vue`：脚本、模板、scoped 样式重做；删除重复样式块。
- `apps/teaching/docs/preview/stage.html`：`viewActors()` 两级结构、`actor-pick` 注入、演员相关 CSS 与事件。
- `apps/teaching/docs/preview/index.html`：新增「演员页」子组与 `actor-pick` 清单项。
- `apps/teaching/docs/preview/responsive-audit-report.md`：42 / 32 改为 43 / 33 并补充说明。
- `apps/teaching/tests/python/test_actor_redesign.py`：新增源码与预览结构断言。
- `apps/teaching/README.md`：演员功能一句描述可同步为「收藏演员列表、演员档案与作品史、题材筛选、演员榜挑选」。
- 构建产物 `apps/teaching/fnos/app/ui/index.html` 只由 `npm run build` 在实施阶段重新生成，不手改。

不涉及：后端接口与数据库、`frontend/src/styles/app.css` 设计令牌、`poster.css` 海报组件、`Sheet.vue`、`confirm.js`、`VERSION`、`fnos/manifest`、`runtime-manifest.json`。

### 7.2 新增与更新的测试断言

- 保留并通过现有断言：`tests/python/test_optimizations.py` 中 `actorBack` / `watch(` / `pushBackLayer` / `popBackLayer`（`:880-891`）、头像与作品封面代理正则（`:1059-1086`）、全站字号不低于 11px（`:1155-1167`）。
- 新增 `test_actor_redesign.py` 的源码断言：
  - `ActorsView.vue` 只有一个 `##` 之外的样式定义，不含「定版预览 view-actors」，`.profile`、`.pf-avatar`、`.pf-name` 各只声明一次；演员页 scoped 样式中没有小于 14px 的硬编码字号，也不含 `--fs-footnote`、`--fs-caption1`、`--fs-caption2`。
  - 模板包含一级 `h1`「收藏演员」、二级 `h1`「作品史」、`data-actor-level` 等价的两级条件、`aria-pressed`、`role="tablist"`、`role="tab"`、`role="status"`、`role="alert"`、`aria-busy`、`confirmDialog`、`pickerError`、`actorBack`。
  - 演员卡与档案卡使用 `avatarOf` / `avatarSrc` / `displayName`；关键字断言包含「别名：」「取消收藏」「清除筛选」「搜索本页演员」「本页没有匹配」「作品史」「加载更多作品」。
  - 样式包含各断点列数规则与 44px 触屏命中规则；不得再出现 `.pf-tags` 的 `max-width: 52%` 或 `overflow-x: auto`。
  - 预览断言：`stage.html` 含 `data-actor-level="list"`、`data-actor-level="works"`、`actor-pick`，不含 `ui.actorsTab` 与旧「作品史 / 收藏列表」页签；`index.html` 含 `actor-pick` 子项；`responsive-audit-report.md` 不再出现「共 42」「子页面 32」。
  - 注入计数断言：10 个 `[data-injected-page]`、33 个 `[data-injected-sub]`、12 个设置面板，总数 43。
- 既有 `tests/python/test_actor_page_total.py` 的别名返回断言（`:69-74`）保持通过，作为别名行数据依据。

### 7.3 验收标准

- 命令：`cd apps/teaching/frontend && npm test`；`cd apps/teaching/tests/python && env -u PYTHONPATH python3 -m unittest discover -s . -p 'test_*.py'`；实施阶段再执行 `npm run build` 与 `python3 scripts/gen_runtime_manifest.py --app teaching --check`。本只读轮均未执行。
- 11 个宽度（320 / 360 / 390 / 480 / 640 / 768 / 1024 / 1280 / 1440 / 1920 / 2560）无横向滚动，列数与第 5 节表格一致；深色、浅色切换与高对比模式都不出现不可读文字。
- 演员页内无小于 14px 的正文或说明文字、无灰色小字旁白、无标题括号补充、无免责声明或警告条；所有说明都出现在 16px 正文或控件可见标签中。
- 逐项交互：搜索与清空、添加演员、挑选分类与分页、已收藏态、取消收藏确认、作品筛选与清除、自动加载与手动加载、错误重试、返回键逐层回退、焦点回到触发卡片、滚动位置恢复。
- 预览：全部注入清单显示 10 / 33 / 43 与 12 个设置面板；点击演员卡进入作品史、点返回回列表；点「添加演员」打开 `actor-pick` 弹层；所有注入项在页面切换后可显示 / 隐藏且不丢节点。
- 真机核对时再检查 UDS 接口仍返回同一 `favs` 结构、作品墙与发现 / 订阅页海报卡尺寸一致、无新增后端字段依赖。

### 7.4 风险与回退

- `favs` 没有作品数字段是最大数据缺口：卡片第二行用「原名或查看作品史」降级，不发起 N 次演员详情请求，也不展示假数字；若后续产品要求作品数，需另开后端契约变更，不属于本方案。
- 取消收藏增加确认弹窗会多一步操作；如需一步完成，可回退为「立即删除 + 提示」，但需接受误触风险。
- 删除重复样式块会改变现有生效值（背景、圆角、头像 64、姓名 20），可能引起视觉差异；先截图对比再提交，异常时只回退 `ActorsView.vue`。
- 14px 字号下限会增大纵向密度，320 宽度要重点看标签换行和档案卡高度；溢出时减少 padding 与间距，不降字号。
- 预览注入数从 42 变 43 后，文档、清单与测试必须同步；漏改会导致计数不一致，回退预览三文件即可。
- 焦点与滚动恢复依赖 `nextTick` 与 KeepAlive 激活时机；若焦点丢失，退回只恢复滚动位置并聚焦页头，保证键盘可用。
- 所有阶段均无后端、数据库、版本号与清单改动；每阶段可单独回退对应文件，不涉及数据迁移。

## 8. 分阶段实施顺序

- P0 结构与语义基线：删除 `ActorsView.vue:1572-1604` 重复样式块；补页面 `h1`、档案姓名与别名唯一数据源；落实 14px 字号下限（局部 class、不改全局）；增加 `pickerError`；取消收藏改 `confirmDialog`；补 `aria-*`、键盘与焦点 / 滚动恢复。可单独回退 `ActorsView.vue` 与新增测试。
- P1 视觉与响应式：演员卡新稿与 2–6 列网格；档案卡顶部布局、资料字段、标签换行、筛选状态栏；作品区标题 / 骨架 / 空态 / 错误态；挑选弹层重排；触屏 44px 命中区与深 / 浅色复核。可单独回退 `ActorsView.vue`，不影响后端。
- P2 预览与验收：`stage.html` 两级结构与 `actor-pick` 注入；`index.html` 新增子组；`responsive-audit-report.md` 与测试断言同步；跑 11 档宽度与注入计数自检，再进真机验收。可单独回退三个预览文档与测试文件，不影响真实应用。

总顺序 P0 → P1 → P2；P2 依赖 P0 / P1 的最终结构与文案。全部阶段不改数据契约、不升版本、不生成清单。
