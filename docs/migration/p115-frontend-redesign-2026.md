# p115assistant 前端视觉与交互重构记录（2026）

日期：2026-12-19
范围：`apps/p115assistant/frontend/src/` 的展示层与样式、构建产物 `apps/p115assistant/fnos/app/ui/index.html`、`runtime-manifest.json`。
约束落实：未改 `fnos/app/server/`，未改 `src/api.js` / `composables/` 的数据逻辑与接口契约，未改 `main` 分支，未 commit / push，未连接 NAS。

---

## 1. 设计方向与理由

### 方向：「片库工作台 · Media Vault Console」

把「115 网盘助手」当成一套运行在 NAS 上的个人片库调度台，而不是普通蓝色后台：

- **色彩**：深墨松绿（`#0A1312` / 卡片 `#111F1D`）+ 薄荷信号色（`#2FD1B0` / 文字 `#7BEDD7`）+ 琥珀警示（`#F0B24A`）+ 珊瑚危险（`#FF6B63`）。亮色主题反过来用盐雾白（`#EDF3F1`）+ 深松绿（`#0C7A68`），不是简单反色。
- **辨识点（Signature）**：
  1. 顶部「指挥台」品牌标（片库索引图标 + `MEDIA VAULT CONSOLE` 等宽小字）+ 横向圆角导航坞；手机端改为底部 7 项固定导航坞，单手可达。
  2. 运行状态做成信号胶囊：监听中带脉冲点与绿底、上传计数、风控红底；状态胶囊直接承接原有 `capsule` 数据。
  3. **日志页是常暗终端**：亮色主题下日志控制台仍保持深色显示器，作为整套界面的视觉锚点和阅读稳定性保障。
- **字体**：标题/数字用 `--font-display`（Avenir Next / DIN Alternate / Bahnschrift → 系统中文字体回退），数据与微标签用等宽 `--font-mono`，正文用系统 UI 字体栈；不加载任何外部字体，适合 offline 单文件 WebView。
- **信息层次**：页面说明左侧竖线强调；卡片统一 16px 圆角、细描边、低阴影；表头用等宽小号大写字距；设置行改为「左说明 / 右控件」两列对齐；危险操作保持描边淡底而非实心红块。
- **动效**：只保留有语义的轻动效（状态脉冲、上传数值 tick、进度条、弹窗淡入上浮），全部在 `prefers-reduced-motion: reduce` 下关闭。

### 为什么不是旧样式微调

旧版是 Momo 体系（深灰底 `#0B0B0B` + 品牌蓝 `#1677FF` + 左侧 232px 栏 + 纵向侧栏导航）。本次同时改掉了：

- 导航形态：左侧栏 → 顶部横向导航坞 / 手机底部坞；
- 色彩体系：蓝色 → 墨松绿 + 薄荷 + 琥珀；
- 构建层次：从「卡片堆叠」改为「指挥台 + 页头说明条 + 分区卡片 + 信号化数据条」；
- 日志页：亮色下仍为暗终端；
- 弹窗：手机端改为底部抽屉（bottom sheet），关闭按钮 / 触控热区统一放大；
- 设置页：居中限宽单列 + 右对齐控件 + 底部悬浮保存条。

---

## 2. 设计令牌

### 2.1 色彩令牌（节选，完整定义见 `src/styles/app.css`）

| 令牌 | 暗色（默认 `:root`） | 亮色（`html[data-theme="light"]`） | 用途 |
|---|---|---|---|
| `--bg` | `#0A1312` | `#EDF3F1` | 页面底色 |
| `--card` | `#111F1D` | `#FFFFFF` | 卡片 |
| `--sidebar` | `#0D1918` | `#FFFFFF` | 顶栏 |
| `--surface` | `#172A27` | `#F2F7F5` | 输入框、次级容器 |
| `--surface-active` | `#1F3531` | `#E3EDE9` | 按下/选中 |
| `--ink` | `#E9F2EF` | `#0F211D` | 正文 |
| `--muted` | `#9AB0AA` | `#4D635C` | 次要文字 |
| `--border` | `rgba(226,243,238,.10)` | `rgba(16,34,30,.12)` | 描边 |
| `--primary` | `#2FD1B0`（配深字 `#04241F`） | `#0C7A68`（配白字） | 主按钮 |
| `--accent-text` | `#7BEDD7` | `#0A6557` | 强调文字/链接 |
| `--ok-text` | `#7EE3A9` | `#166B40` | 成功文字 |
| `--warn-text` | `#F6C977` | `#875000` | 警告文字 |
| `--err` | `#FF8A83` | `#B42727` | 危险/错误文字 |
| `--term-bg` | `#081210` | `#0A1513`（保持暗终端） | 日志控制台 |
| `--overlay` | `rgba(3,10,9,.68)` | `rgba(8,22,19,.44)` | 弹窗遮罩 |

派生语义令牌（`--accent-soft/-edge/-edge-strong`、`--ok-glow/-border`、`--warn-tint/-edge`、`--danger-tint*`、`--shadow/-shadow-pop`、`--focus` 等）均已按亮暗主题分别定义；后文对比度实测见 §6。

### 2.2 字阶

| 角色 | 字号 / 字重 | 令牌 |
|---|---|---|
| 页标题 `h1` | 21px / 750 / display | `--font-display` |
| 卡片/区块标题 | 13.5–14px / 700–750 | `--font-display` |
| 正文 | 13–14px | `--font-ui` |
| 次要说明 | 12–12.5px / 1.6 行高 | `--fs-12` |
| 微标签（表头/眉标） | 10–10.5px / 等宽 / `letter-spacing:.08em` | `--font-mono` |
| 数据大数字 | 19–25px / 700 / 等宽 | `--font-mono` |
| 日志 | 12px / 1.65 | `--fs-log` |

### 2.3 间距 / 圆角 / 动效

- 间距：`--sp-1..6` = 4 / 8 / 12 / 16 / 24 / 32px；卡片内边距 `--density-pad`（默认 18px）；表格列内距 10–12px。
- 圆角：`--radius` 16px（卡片/弹窗）、`--radius-sm` 10px（按钮/输入框/小卡）、`--radius-xs` 7px；胶囊 999px。
- 阴影：`--shadow` 轻量；`--shadow-pop` 弹窗/浮层/保存条。
- 动效：`--dur-fast` 160ms、`--dur-base` 220ms、`--ease-out: cubic-bezier(.2,.8,.2,1)`；`prefers-reduced-motion` 下统一关到 0.001ms。
- 密度：保留 `html[data-density="compact|regular|comfortable"]` 令牌兼容。

### 2.4 断点

| 断点 | 行为 |
|---|---|
| `>=1500px` | 网盘表格列宽舒展，内容居中最大 1560px |
| `1100px` | 隐藏顶部面包屑，缩小页边距，网盘隐藏修改时间列 |
| `900px` | 隐藏账号标签与客户端徽标，上传主操作换行，STRM 概览 2+1 网格 |
| `<=767.98px` | 顶栏精简（品牌+状态+头像）；导航改固定底坞；所有按钮/输入/开关触控热区 ≥44px；设置行堆叠；查重/设置配对表卡片化；弹窗改底部抽屉；日志筛选换行 |
| `<=560px` | 进一步压缩页边距、网盘操作列使用短文案、隐藏部分表格列 |
| `pointer: coarse` | 统一把主按钮、表格操作、开关、二维码关闭等到 44px 热区 |

---

## 3. 页面结构前后对比

### 3.1 全局外壳

**之前**：`.app` 两栏网格 `232px + 1fr`；左侧固定侧栏包含 7 个纵向导航按钮；右侧顶部 `TopBar`（面包屑 + 标题 + 状态胶囊 + 账号），内容区下方滚动；手机端侧栏变顶部品牌条 + 固定底部纵向图标的导航。

**之后**：
```
桌面：
┌──────────────────────────────────────────────────────────────┐
│ [品牌标] 115 网盘助手   115网盘助手 / 当前页   [状态胶囊] [账号] │  ← sticky masthead
│ [网盘] [上传] [STRM] [签到] [日志] [查重] [设置]                 │  ← 横向导航坞
├──────────────────────────────────────────────────────────────┤
│  页头说明条（左侧薄荷竖线）                                      │
│  分区卡片 / 表格 / 日志终端 / 设置分组                            │
└──────────────────────────────────────────────────────────────┘
手机：
┌──────────────────────────────────────────┐
│ [品牌] 115 网盘助手   [状态胶囊] [头像]   │  ← 精简顶栏（h1 屏幕阅读器可见）
├──────────────────────────────────────────┤
│ 内容区（页头说明 + 卡片）                  │
└──────────────────────────────────────────┘
│ 网盘  上传  STRM  签到  日志  查重  设置  │  ← 固定底部导航坞（7 项）
```
保留 `#tabs [data-tab]`、`#pageTitle`、`#statusCapsule`、`#acctBtn` 等全部原 id/绑定与 8s 胶囊轮询。

### 3.2 各页结构

| 页面 | 之前 | 之后 |
|---|---|---|
| 网盘 | 页面说明 → 路径工具条卡 → 表格卡（sticky 表头）→ 取链结果浮层 | 结构保留；路径工具条做成 sticky 命令条；文件行有 hover 薄荷底、目录名加粗、操作列右对齐；手机端路径独占一行、按钮同行（上级左 / 刷新/新建右）；取链结果吸底卡片带强调描边 |
| 上传 | 统计条 + 主按钮 → 失败清单卡 → 风险条 → 任务表 → 配对摘要 | 结构保留；统计条改为遥测带（等宽大数字、绿点呼吸、顶部 2px 进度线）；主按钮 44px；失败清单描边淡红；任务表行首语义色条；配对摘要弱化为辅助卡 |
| STRM | 配对列表卡 + 同步概览/操作卡混排 | 配对区增加「配对管理 / N 组配对」区头，配对子卡用 surface 底；配对卡顶部名称输入 + 开关 + 删除靠右；目录行「标签 + 选择按钮 + 路径」；概览四格独立面板；主生成按钮薄荷实心；临时生成一次独立卡 |
| 签到 | 状态卡 + 历史卡 | 状态卡放大为 hero（标题 19px、状态/时段胶囊、立即签到 44px）；统计元信息一排；自动签到设置展开为 surface 内嵌面板；历史表独立卡 |
| 日志 | 单行工具条（含被旧 CSS 隐藏的搜索框）+ 概览卡 + 日志卡 | 工具条改为两行：第一行三段筛选（运行/级别/来源），第二行搜索框 + 暂停/导出/清空；概览四卡；日志区常暗终端（深底、分级徽标、来源维度点、粘性头）；手机端筛选换行无横向滚动 |
| 查重 | 页头操作 + 失效折叠 + 卡片网格 + 队列 | 页头操作与维护折叠同排；重复组卡片网格自动填充（hover 上浮）；处理队列独立卡；弹窗内部列表重排、批量/全局弹窗加宽并修正按钮/范围区样式 |
| 设置 | 宽屏单列卡片（1440 下右侧大空白） | 居中 1180px 单列；分组头带薄荷左标；设置行「说明左 / 控件右」两列对齐；危险区红色描边；底部悬浮保存条（手机端位于导航坞上方 8px） |

---

## 4. 逐页改动清单（文件级）

### 4.1 新增 / 重写

- `frontend/src/styles/app.css`：整份样式重写（3,228 行），新令牌、新外壳、全部组件与响应式规则，无外链资源。
- `frontend/src/App.vue`：模板改为 `masthead`（品牌 + TopBar + 横向 `#tabs`）+ `main#mainContent`；保留 skip-link、全部 dialog/view 挂载与 `onMounted` 初始化、页签 watch、轮询与清理逻辑不变。
- `frontend/src/components/TopBar.vue`：改为 `div.topbar`（避免嵌套 header），保留标题/胶囊/账号菜单 DOM id、点击与 Esc 行为；手机端 h1 以视觉隐藏方式保留给屏幕阅读器。

### 4.2 模板结构调整（不改逻辑）

- `views/StrmView.vue`：增加配对区区头；移除内联样式，改为 `.strm-once-card` / `.strm-once-row` / `.strm-once-label` 等类；临时生成主按钮加 `primary`。
- `views/RecordsView.vue`：工具条改为 `.log-filters` + `.log-search` + `.log-actions` 两行结构；概览/日志卡类名保留；移除内联样式；**显示**了原有搜索输入（旧 CSS 曾将其隐藏），恢复搜索功能可见性。
- `views/SettingsView.vue`：移除内联宽度与字号，改用 `.input-port`、`.setting-control-wide`、`.setting-control-url`、`.setting-field-note`、`.inline-pill`；保留全部字段、校验、保存、恢复默认、热更等绑定。
- `views/DupView.vue`：移除内联样式，改用 `.dup-suppress-*` 类；结构与事件不变。
- `components/ConfirmDialog.vue`、`NameDialog.vue`：移除内联样式，改用 `.dialog-preview*`、`.dialog-field-label`、`.dialog-input`、`.dialog-hint`。
- `components/TargetPickerDialog.vue`、`SrcPickerDialog.vue`：移除内联样式，改用 `.picker-dialog` / `.picker-crumb` / `.picker-list` / `.picker-foot`。
- `components/StrmPendingDialog.vue`：内联 flex 改 `.grow`。
- `components/StrmCard.vue`：移除内联样式，改用 `.strm-card-head` / `.strm-card-name` / `.strm-card-field` / `.strm-field-label` / `.strm-field-value`。
- `components/dup/DupBatchDialog.vue`、`DupGlobalDialog.vue`：移除内联样式，改用 `.dup-result-lines`、`.dup-global-danger/-filter-label/-items/-item/-reason`、`.dialog-input` 等。

### 4.3 仅样式生效（模板未改）

- `views/DriveView.vue`、`views/UploadView.vue`、`views/SigninView.vue`。
- `components/MappingManager.vue`、`MappingRow.vue`、`QrLoginDialog.vue`、`DupDetailDialog.vue`、`DupFileRow.vue`、`ToastHost.vue`、`ErrorBar.vue`。

### 4.4 未改

- `src/api.js`（全部 action 名/方法/参数/错误处理）、`src/composables/*`（数据、轮询、校验、逻辑）、`src/utils/format.js`、`src/main.js`。
- `index.html` 的 `themeBoot` 首帧脚本与 `p115.theme` localStorage 键、`data-theme` / `data-theme-pref` 机制。
- `fnos/app/server/`、`apps/p115assistant/VERSION`（保持 2.1.0）。

---

## 5. 功能对齐核对表

| 功能域 | 核对项 | 状态 |
|---|---|---|
| 全局外壳 | 7 个页签 `#tabs [data-tab]`、标题 `#pageTitle` 对应、`aria-current`、键盘可达 | ✅ |
| 全局外壳 | 状态胶囊（监听 / 上传计数 / 风控）8s 轮询与显隐 | ✅ |
| 全局外壳 | 账号按钮、头像/标签/客户端徽标、登录/切换账号、退出登录确认、外部点击与 Esc 关闭 | ✅ 原绑定保留 |
| 全局外壳 | 主题三档（亮/暗/跟随系统）、localStorage `p115.theme`、系统变化监听、首帧 `themeBoot` | ✅ 实测三种切换 |
| 全局外壳 | Toast、统一错误条重试、`window.TrimApp` / `window.trimApp` / `trimapp-ready` | ✅ 未改 `main.js` |
| 网盘 | 上级/面包屑折叠展开/跳转、刷新、扫码登录条件按钮、新建文件夹 | ✅ |
| 网盘 | 文件表名称/大小/时间/操作、目录行点击与 Enter/Space 进入、空态/加载失败重试 | ✅ id `#driveTable` 等保留 |
| 网盘 | 取链卡片、复制、选中聚焦、重命名、删除确认+目录预览、扫码弹窗 | ✅ 冒烟已点 |
| 上传 | 统计带（进行中/待处理/风险/监听）、主按钮 idle/busy 切换取消确认、取消中态 | ✅ |
| 上传 | 失败清单摘要/展开/重试/忽略/全部重试、失败跳转徽标、风控条、配对摘要跳转 | ✅ 冒烟展开失败表 1 行 |
| 上传 | 任务概览表状态徽标（未保存/已停用/监听中/启动中/未监听） | ✅ |
| STRM | 配对列表（名称就地保存、启停、选择 115/输出目录、删除统计确认）、添加配对、空态 | ✅ 夹具渲染 2 组 |
| STRM | 同步概览四格 + 明细展开、生成全部、刷新、后台任务进度/取消/错误条 | ✅ 进度条与概览样式生效 |
| STRM | 临时生成一次（两目录选择、校验、确认、结果着色）、待处理弹窗 | ✅ 模板/绑定保留 |
| 签到 | 今日状态、时段徽标、立即签到 busy、最近时间/结果、自动签到设置折叠保存、最近 5 条历史 | ✅ |
| 日志 | 三段筛选（运行/操作、级别、来源）、搜索防抖与清除、暂停/继续 LIVE、导出、清空确认 | ✅ 搜索框现已可见 |
| 日志 | 概览四卡、自动滚动开关、滚动到底恢复、空态/筛选空态、2s 轮询 1500 条缓冲、降级提示 | ✅ 冒烟渲染 8 条与重复轮询追加 |
| 日志 | 旧 `records?scope=log&limit=2000` 兼容请求保留 | ✅ 逻辑未改 |
| 查重 | 开始扫描/骨架/错误条、批量处理入口禁用联动、清空历史预览确认 | ✅ |
| 查重 | 失效记录折叠与样本、处理队列 2s 轮询/失败保留、单组详情弹窗与单条删除/重试反馈 | ✅ 冒烟打开详情弹窗 3 行 |
| 查重 | 批量整理弹窗（策略、勾选、范围、口令校验、结果）、全局批量（全选/筛选/取前 50/设为保留/执行） | ✅ 模板/逻辑保留；样式重做 |
| 查重 | 排除清单 `<details>` 保留原初始隐藏行为（旧版亦不可从 UI 打开） | ⬜ 原行为保留 |
| 设置 | 运行（主题即时生效、应用启用、播放端口校验、保存运行） | ✅ |
| 设置 | 通知（飞书、机器人地址密码框留空不改、签到通知、测试通知、保存） | ✅ |
| 设置 | 上传（附属文件、节奏、访问频率、媒体/附属扩展名校验、身份冲突、配对管理增删改/启停/选目录/放弃改动、恢复默认、保存） | ✅ |
| 设置 | STRM（播放地址校验/实际地址/外网提示、上传后生成、删源、只生成新增、复制字幕海报、保存） | ✅ |
| 设置 | 删除与清理（联动删网盘开关+确认+失败回滚、待处理入口、上次处理、热更后清理开关） | ✅ |
| 设置 | 关于（版本、检查/应用热更、状态） | ✅ |
| 设置 | 底部保存栏（未保存区块提示、保存全部、`body.has-savebar` 预留底部空间） | ✅ 冒烟验证显示/保存/隐藏 |
| 弹窗 / 选择器 | 口令确认（焦点陷阱/Esc/遮罩预览）、名称弹窗、115 目录选择器、本地目录选择器、STRM 待处理、查重 3 个弹窗 | ✅ id/焦点逻辑未改 |
| 可访问性 | 键盘焦点可见、skip-link、`aria-*` 保留、触控热区 ≥44px、`prefers-reduced-motion` | ✅ 冒烟实测 |

---

## 6. 验证结果（均为实测）

### 6.1 构建与清单

```text
cd apps/p115assistant/frontend && npm run build
→ vite v5.4.21 build 成功；[inline-build] 内联 1 个 JS → apps/p115assistant/fnos/app/ui/index.html
→ 产物 415,762 字节，单文件；无 <script src=> / <link href=> 外链（grep 0 命中）
→ 含 themeBoot 与 data-theme 机制（themeBoot 1 处）

python3 scripts/gen_runtime_manifest.py --app p115assistant 2.1.0
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
→ ✅ runtime-manifest.json 与仓库一致（35 个文件，版本 2.1.0），退出码 0
```

### 6.2 静态检查

- `grep -rnE "data-on|onclick=|oninput=|onchange=|ontoggle=|innerHTML|v-html|legacy\.js" src` → **0 命中**。
- `grep -rn "window\..* =" src` → 仅 `main.js` 的 `window.TrimApp` / `window.trimApp`（宿主 SDK 要求）。
- 关键 id 保留检查（`tab-*`、`pageTitle`、`tabs`、`lv2Root`、`driveTable`、`strmList`、`uiDialog`、`nameDialog`、`qrOverlay`、`targetOverlay`、`srcOverlay`、`strmPendingDialog`、`dupDetailDialog`、`dupBatchDialog`、`dupGlobalDialog`、`settingsSaveBar`）均存在。
- 未改 `src/api.js`、`src/composables/*`、`src/utils/*`、`src/main.js`、`fnos/app/server/`。
- 对比度实测（WCAG 相对亮度）：

| 配对 | 对比度 | 配对 | 对比度 |
|---|---|---|---|
| 暗色 正文/卡片 | 14.88:1 | 亮色 正文/卡片 | 16.73:1 |
| 暗色 次要/卡片 | 7.41:1 | 亮色 次要/卡片 | 6.45:1 |
| 暗色 强调文字/卡片 | 12.07:1 | 亮色 强调文字/卡片 | 6.97:1 |
| 暗色 错误/卡片 | 7.45:1 | 亮色 错误/卡片 | 6.44:1 |
| 暗色 主按钮字/底 | 8.51:1 | 亮色 主按钮字/底 | 5.25:1 |
| 日志 正文/终端底 | 16.39:1 | 日志 次要/终端底 | 7.72:1 |

均 ≥ 4.5:1。

### 6.3 无头浏览器冒烟

环境：系统 Chromium 158 headless + CDP，本地静态服务（`/app/p115assistant/` 返回单文件产物）+ 本地 mock action 响应（仅位于 `/tmp/p115-redesign-smoke/`，未写入仓库；接口字段按 composable 解析结构构造，包含样例数据与显式空态）。截图保存在 `/tmp/p115-redesign-shots/`（未提交）。

**桌面 1440×900**（深/亮主题，初始 system 解析为暗色，随后手动切换）：

- 7 个页签逐一切换：标题与可见 pane 对应 `drive / upload / link / signin / records / dup / settings`，均渲染成功。
- 横向溢出：每个页签 `documentElement.scrollWidth - clientWidth = 0`，越界元素列表为空 `[]`。
- 主题切换：亮色 → `data-theme=light` / `pref=light` / localStorage=`light`，`bg=rgb(237,243,241)`，卡片 `#FFFFFF`；暗色 → `data-theme=dark` / `pref=dark` / localStorage=`dark`，`bg=rgb(10,19,18)`，卡片 `rgb(17,31,29)`；跟随系统 → `pref=system` / localStorage=`system`，按系统偏好解析为 `light`。三档均正确。
- 弹窗交互：
  - 网盘「新建文件夹」→ `#nameDialog` 可见，输入框自动聚焦；
  - 目录行「删除」→ `#uiDialog` 可见，标题「删除文件夹 · 系列电影合集」，目录预览正常渲染 6 项（`共 6 项：3 个文件 · 3 个子目录`），取消按钮获得焦点；
  - 扫码登录 → `#qrOverlay` 可见，二维码 canvas `display:block`，7 个登录方式按钮与「等待扫码…」提示；
  - 查重卡片 → `#dupDetailDialog` 可见，3 行文件；
  - Esc 关闭名称弹窗：`hidden` 由 false → true。
- 上传页：失败区展开显示 1 行；主按钮因 `active=2` 显示「取消任务」；统计带进行中 2 / 风险 1。
- 查重页：1 张重复组卡、队列元信息「已完成 · 已停止自动刷新」。
- 设置页：切换 `#cfgEnabled` 后保存条出现（`有 1 个区块未保存：运行` / `保存全部更改（1 处）`），`body.has-savebar` 生效；点击保存后弹出 toast「已保存 1 处更改」，保存条隐藏，`body` 类清除。
- 未捕获 JS 错误 / console.error / 错误日志：**0**。

**手机 390×844（@2x）**：

- 7 个页签逐一切换：标题与 pane 正确，底部导航 `position: fixed`。
- 横向溢出：全部页签 `0`，无越界可见元素（`over: []`）。
- 触控目标检查：可见按钮/导航/账号按钮中高度或宽度 < 44px 的数量为 **0**（初始检查发现表格小按钮/日志筛选项/自动滚动开关/设置保存按钮不足 44px，已修正为 44×44 后复测为 0）。
- 手机弹窗：名称弹窗为底部抽屉，卡片宽 370 / 高 236，距视口底部 10px，无横向溢出；亮色主题截图验证通过。
- 设置保存条：位于底部导航上方（保存条底 774，导航顶 782，间距 8px），保存按钮高 44px。
- 未捕获 JS 错误：**0**。

> 说明：mock 服务对多次轮询返回同一批日志，因此日志条数会在轮询中累加，这是测试夹具行为，不代表应用逻辑问题。

---

## 7. 残留风险与未覆盖项

1. **真机 / 真实后端未验证**：按要求未连接 NAS、未调用真实 115 接口；冒烟基于本地 mock 响应。接口参数字段与逻辑未改，但真机数据分布与 WebView 渲染仍建议后续在飞牛浏览器做一次回归。
2. **旧版 WebView 兼容**：构建仍为 `es2015` + IIFE 单文件。新 CSS 使用 `:has()`（仅查重弹窗打开时锁滚动、STRM 任务区空隐藏）与 `color-mix()` 已避免在关键路径使用（主体只使用普通 rgba/var）；不支持 `:has()` 的旧 WebView 会忽略对应规则，不影响布局与功能。未在飞牛手机端内置浏览器真机测试。
3. **字体回退**：`--font-display` 的 Avenir Next / DIN Alternate / Bahnschrift 在 Linux/Android 上通常不存在，会回退到 PingFang / HarmonyOS / 微软雅黑等系统中文字体；版式不依赖特定字体度量之外的外链资源。
4. **手机日志筛选行数**：来源筛选 11 项在 390px 下自动换行（约两行），页面高度相应增加；这是为避免内部横向滚动或隐藏选项做的取舍。
5. **保留的历史行为**：
   - 查重排除清单 `<details>` 仍按原逻辑初始隐藏（旧版即无入口打开）；
   - 旧投影对比 / 重传记录卡片在旧版即无 DOM，只保留原调用时机；
   - 手机端弹窗禁用 `backdrop-filter`（避免部分 WebView 蒙层不渲染），与旧版一致。
6. **日志页旧隐藏日志流**：沿用既有实现，保留 `records?scope=log` 轮询但无可视旧流界面。
7. **未提交**：按要求未 `git commit` / `git push`；新增文档与改动均在工作区。仓库原有的未跟踪文件 `docs/migration/claude-redesign-prompt.txt` 未触碰。

---

## 8. 配色/风格调整（第二版·清爽浅色现代风）

日期：2026-12-19
触发：第一版「深墨松绿 + 薄荷信号色」偏暗、偏终端/黑客感；布局与信息架构经确认保留，仅调整配色与 token 级视觉气质。
范围：主题令牌、主题默认偏好、日志面板配色与少量硬编码颜色；不改布局结构、组件 DOM、数据逻辑与后端。

### 8.1 设计方向

- **默认亮色**：`themeBoot`、`useTheme` 初始偏好由 `system` 改为 `light`（`<html>` 静态标记也带 `data-theme="light"`），设置里的 亮色 / 暗色 / 跟随系统 三档切换保持不变。
- **亮色**：冷调白/浅灰底（`#FFFFFF` / `#F4F6F8` / `#EEF1F4`）+ 深灰黑正文（`#18212B`）+ 深青蓝主色（`#0E5A8A`，配白字）。语义色改为低饱和的克制绿/琥珀/红。
- **暗色**：中性深灰蓝底（`#12161B` / `#171C22` / `#1C232B`）+ 同系深青蓝，不再使用墨绿底与薄荷绿。
- **日志面板跟随主题**：亮色下为白底 + 浅灰表头，暗色下为中性深灰蓝面板；保留等宽字体、分级徽标与清晰层级，不再是常暗终端。
- 布局、圆角、阴影层级、组件结构与全部功能均不变，仅调整颜色值与对应 token。

### 8.2 新旧色板对照

| 令牌 | 第一版暗色（旧默认） | 第二版亮色（新默认） | 第二版暗色 | 用途 |
|---|---|---|---|---|
| `--bg` | `#0A1312` | `#F4F6F8` | `#12161B` | 页面底色 |
| `--card` | `#111F1D` | `#FFFFFF` | `#171C22` | 卡片 |
| `--sidebar` | `#0D1918` | `#FFFFFF` | `#171C22` | 顶栏 |
| `--surface` | `#172A27` | `#F4F6F8` | `#1C232B` | 输入框 / 次级容器 |
| `--surface-3` | `#1F3531` | `#EEF1F4` | `#242D37` | 按下 / 选中 |
| `--ink` | `#E9F2EF` | `#18212B` | `#E5EAF0` | 正文 |
| `--muted` | `#9AB0AA` | `#556170` | `#98A5B4` | 次要文字 |
| `--border` | `rgba(226,243,238,.10)` | `rgba(20,32,48,.12)` | `rgba(226,234,244,.10)` | 描边 |
| `--primary` | `#2FD1B0`（薄荷，配深字） | `#0E5A8A`（配白字） | `#0E5A8A`（配白字） | 主按钮 / 开关 |
| `--primary-hover` | `#55E2C6` | `#12699E` | `#12699E` | 主按钮悬停 |
| `--accent` | `#2FD1B0` | `#0E5A8A` | `#176FA3` | 强调描边 / 焦点 |
| `--accent-text` | `#7BEDD7`（亮色 `#0A6557`） | `#0E5A8A` | `#7CC4EE` | 强调文字 / 链接 |
| `--accent-soft` | `rgba(47,209,176,.14)` | `rgba(14,90,138,.09)` | `rgba(23,111,163,.16)` | 强调淡底 |
| `--ok` / `--ok-text` | `#4ED18A` / `#7EE3A9` | `#2E7D5B` / `#1F6647` | `#4E9E74` / `#7DCB9F` | 成功 |
| `--warn` / `--warn-text` | `#F0B24A` / `#F6C977` | `#9A6414` / `#7A4E0D` | `#C99A4A` / `#E5BE7A` | 警告 |
| `--danger` / `--err` | `#FF6B63` / `#FF8A83` | `#B94040` / `#A33232` | `#C95855` / `#EC9A96` | 危险 / 错误 |
| `--term-bg` | `#081210`（亮色也是 `#0A1513` 常暗） | `#FFFFFF` | `#10151A` | 日志面板 |
| `--log-head` | `#0E1A18`（亮色 `#10201D`） | `#F1F4F7` | `#151B22` | 日志表头 |
| `--log-type` | `#7BEDD7` | `#0E5A8A` | `#7CC4EE` | 日志 INFO |
| `--overlay` | `rgba(3,10,9,.68)` | `rgba(18,28,40,.42)` | `rgba(6,10,15,.68)` | 弹窗遮罩 |

新增日志分级淡底令牌（`--log-debug/-info/-warn/-error-tint`）与主题化阴影令牌（`--shadow-bar` / `--shadow-bar-up`），替换日志开关、滚动条、行分隔、骨架屏等处的硬编码墨绿/薄荷 rgba 值。

### 8.3 改动文件

- `apps/p115assistant/frontend/src/styles/app.css`：`:root` 改为亮色默认令牌，主题覆盖块由 `html[data-theme="light"]` 改为 `html[data-theme="dark"]`；移除 `.app` / `.brand-mark` 的亮色特例；日志面板与开关/滚动条/骨架屏等硬编码色替换为令牌。
- `apps/p115assistant/frontend/src/composables/useTheme.js`：未保存偏好时默认返回 `light`（三档 `THEME_PREFS` 与 localStorage 键 `p115.theme` 不变）。
- `apps/p115assistant/frontend/index.html`：`themeBoot` 默认 `pref = "light"`，静态 `<html>` 标记补 `data-theme="light"`。
- 构建产物：`apps/p115assistant/fnos/app/ui/index.html`、`apps/p115assistant/runtime-manifest.json`。
- 文档：本文件。

### 8.4 对比度实测（WCAG 相对亮度）

| 配对 | 对比度 | 配对 | 对比度 |
|---|---|---|---|
| 亮色 正文/卡片 | 16.26:1 | 暗色 正文/卡片 | 14.16:1 |
| 亮色 次要/卡片 | 6.31:1 | 暗色 次要/卡片 | 6.83:1 |
| 亮色 强调文字/卡片 | 7.37:1 | 暗色 强调文字/卡片 | 8.96:1 |
| 亮色 错误/卡片 | 6.86:1 | 暗色 错误/卡片 | 7.86:1 |
| 亮色 主按钮白字/`#0E5A8A` | 7.37:1 | 暗色 主按钮白字/`#0E5A8A` | 7.37:1 |
| 亮色 占位符/白色输入框 | 4.91:1 | 暗色 占位符/深色输入框 | 4.88:1 |
| 亮色 日志正文/面板 | 16.26:1 | 暗色 日志正文/面板 | 15.17:1 |

均 ≥ 4.5:1。

### 8.5 验证结果

- `npm run build`：vite build 成功，内联 1 个 JS → `apps/p115assistant/fnos/app/ui/index.html`。
- `python3 scripts/gen_runtime_manifest.py --app p115assistant 2.1.0` 生成成功；`--check` 输出「✅ runtime-manifest.json 与仓库一致（35 个文件，版本2.1.0）」，退出码 0。
- 静态检查：`src/` 中已无 `#2FD1B0` / `#7BEDD7` / `#0A1312` / `#111F1D` / `#EDF3F1` 等旧薄荷/墨绿残留；组件内无硬编码主题色。
- 无头 Chromium（系统 Chromium headless + CDP，本地 mock 服务）：
  - 首次访问无 localStorage：`data-theme=light`、`data-theme-pref=light`，body 背景 `rgb(244,246,248)`、文字 `rgb(24,33,43)`，`--primary=#0E5A8A`。
  - 桌面 1440×900 亮/暗两套主题：7 个页签逐一切换，横向溢出均为 0，越界元素 `[]`。
  - 日志页：亮色面板底 `rgb(255,255,255)`、表头 `rgb(241,244,247)`、INFO `rgb(14,90,138)`；暗色面板底 `rgb(16,21,26)`、表头 `rgb(21,27,34)`、INFO `rgb(124,196,238)`；均为等宽时间/徽标与清晰层级。
  - 主题三档切换：亮色 / 暗色 / 跟随系统（本机系统偏好亮色）均正确写入 localStorage 并即时生效。
  - 手机 390×844（@2x）亮/暗：7 个页签横向溢出均为 0；日志页暗色溢出 0。
  - 未捕获 JS 异常 / console.error：0。
- 未改后端、未改 `src/api.js` 与 `src/composables/*` 数据逻辑、未改 `main` 分支、未 commit / push、未连接 NAS。
