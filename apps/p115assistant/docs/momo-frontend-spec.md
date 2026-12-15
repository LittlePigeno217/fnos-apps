# Momo 前端设计规范（fnos-apps 全项目唯一界面设计规范）

> 来源：AlickH/Momo（`main` 分支），2026-12-15 读取整理。
> 取自 `frontend/tailwind.config.js`、`frontend/src/index.css`、`frontend/src/components/ui.tsx`、`frontend/src/components/Layout.tsx`、`frontend/src/pages/LogsPage.tsx`。
> 地位：**本文件是 fnos-apps 项目唯一的界面设计规范（权威）**。所有应用——尤其是新开发的应用——界面必须对齐 Momo 风、严格遵循本规范；严禁再新建或引入另外一套设计规范 / UI 风格体系。
> `apps/p115assistant/docs/design-system.md` 只是本规范在 p115assistant 上的落地细则与术语 / 测试契约，不构成第二套规范；新应用不得照它复制出独立规范。

## 1. 设计语言

- 深色优先、桌面端“原生窗口”观感：侧面独立导航栏 + 圆角内容窗口（桌面有细边框和浅阴影，移动端去圆角/边框铺满）；
- 关键词：**克制的信息密度、等宽数据、细分隔线、低对比层次、状态可扫读**。不做装饰性渐变或大色块；
- 视觉层级靠：层级字号（页标题/小标题/正文/辅助）、透明度（muted/50、ink/80）、1px 分隔线、卡片留白，而不是粗边框或大阴影；
- 动效克制：仅 `fade-up 0.35s`（弹窗/入场）、`pulse-soft 2s`（状态点）、hover 过渡 150ms；滚动条细圆角。

## 2. 配色（CSS 变量，rgb 通道供 Tailwind alpha 使用）

| 变量 | 深色 | 浅色 | 含义 |
|---|---|---|---|
| `--bg` | 11 11 11 | 242 242 242 | 页面底色 |
| `--surface` | 28 28 28 | 255 255 255 | 卡片/弹窗表面 |
| `--surface-2` | 35 35 35 | 250 250 250 | 次级表面（输入框/段控件底） |
| `--surface-3` | 42 42 42 | 245 245 245 | 三级表面（关闭态开关底、hover） |
| `--line` | 255 255 255 | 40 40 40 | 分隔线（用低透明度：`line/6`、`line/8`、`line/15`） |
| `--ink` | 230 230 230 | 31 31 31 | 正文 |
| `--muted` | 166 166 166 | 89 89 89 | 辅助文字 |
| `--accent` / `--accent-2` | 22 119 255 / 64 150 255 | 同 | 主色/悬浮色 |
| `--danger` | 255 77 79 | 255 77 79 | 危险 |
| `--warning` | 250 173 20 | 212 136 6 | 警告 |
| `--info` | 22 119 255 | 22 119 255 | 信息 |
| `--success` | 73 170 25 | 82 196 26 | 成功 |

- 边框几乎不写死颜色：统一 `rgb(var(--line)/0.06~0.15)`；
- 徽标底色用语义色 `/10`，边框 `/20`；危险按钮 `danger/10` + `danger/25`；遮罩 `bg-black/45` + `blur(3px)`。

## 3. 字体

- 无衬线：`-apple-system, BlinkMacSystemFont, "SF Pro Display", "PingFang SC", "Microsoft YaHei", sans-serif`；
- 等宽：`"SFMono-Regular", Menlo, Consolas, "Liberation Mono", monospace`（日志时间、消息、快捷键、数据）；
- 字号梯度（Tailwind 默认）：页标题 `text-lg/16px` 级别，卡片标题 `text-sm/13px`，正文 `text-xs/12px` 与 `11px`，辅助 `10–11px`；日志正文 `11.5px`；
- 正文行高 `leading-relaxed`（1.625），数据列用 `tabular-nums`；正文颜色 `ink/80`，辅助 `muted/50`。

## 4. 间距体系

- 基础 4px 栅格；卡片内距 `p-5`（20px），卡头 `px-4 py-2.5`（16/10），窄屏内容 `px-4`（16）；
- 控件间距：`gap-2`（8px）/ `gap-2.5`（10px）；表单行 `space-y-3/4`；
- 自定义 extension：`spacing.4.5 = 1.125rem`、`borderRadius.2.5xl = 1.25rem`；透明度档位 4/6/8/12/15/18/35/45/55/65/78/85/92；
- 不用 12/14px 这类随手数字作为通用间距；页面容器 `max-w-[1480px] mx-auto px-4 py-5 sm:px-5`。

## 5. 组件样式

### 卡片 Card
`.card` = `surface` 底 + `line/8` 1px 边框 + `12px` 圆角 + `0 1px 2px rgba(0,0,0,.35/.06)` 阴影；`.card-solid` 无阴影。默认内距 20px，可 `padded=false` 自管。

### 按钮 Button
- 变体：`primary`（accent 底白字）、`secondary`（surface 底 + line/15 边框，hover 变 accent/45）、`ghost`（透明、hover 底色）、`danger`（danger/10 底 + danger/25 边框 + danger 字）、`outline`；
- 尺寸：`sm h-8 px-3 text-xs`、`md h-9 px-3.5 text-sm`、`lg h-11 px-5`、`icon h-9 w-9`；圆角 `rounded-md`，禁用 `opacity-45` + `pointer-events-none`；
- loading 用旋转 Loader2，文案不变。

### 徽标 Badge / StatusDot / ProgressBar
- Badge：`11px`、`px-1.5 py-0.5`、边框 + 语义色/10 底，tone：neutral/accent/info/warning/danger/success；
- StatusDot：8px 圆点，可选 ping 光环（opacity .4）；
- ProgressBar：轨道 `surface3 h-1.5` 圆角，填充语义色，过渡 500ms。

### Switch
- `<button role="switch" aria-checked>`，**40×22px 药丸**：开 = accent 底+边框；关 = surface3 底 + line/15 边框；
- 滑块 **16px 白圆点**，开 translateX(21px)/关 3px，`transition-colors 200ms`；disabled `opacity-40`。

### 输入框 SearchInput
- `h-9 rounded-lg border-line/10 bg-surface2/80 pl-9 pr-8 text-sm`；左侧搜索图标，右侧有值时的清除按钮；placeholder `muted/60`。

### 弹窗 Modal / ConfirmDialog
- 固定全屏遮罩 `z-[70]`、`bg-black/45` + blur(3px)；面板 `card-solid` + `animate-fade-up` + `shadow-2xl`，尺寸 sm/md/lg = `max-w-md/xl/3xl`；
- 头 `px-5 py-4` + 1px 底边；体 `px-5 py-4`、最大高度 `70vh` 可滚；脚 `px-5 py-3.5` 右对齐按钮；
- Esc 关闭、锁 body 滚动、焦点管理；确认弹窗取消 ghost + 确认 primary/danger（danger 仍是描边低底色，不是实心红）。

### 折叠 details / Segmented
- 页面内「更多」用 `<details>` + `<summary>`（自绘），保持按钮般的行高但不用 `btn` 类；
- Segmented：`inline-flex gap-0.5 rounded-lg border-line/10 bg-surface2/80 p-0.5`，选中项 `bg-surface text-ink shadow-sm`，未选 `muted`。

### 骨架/空态
- 骨架 `.shimmer`（surface2→surface3 渐变流动）；空态居中 `py-16`，图标 48×48 圆角容器 + 标题 13px + 描述 12px + 动作按钮。

## 6. 页面布局与响应式

- 外壳：`.app flex h-screen overflow-hidden bg-bg`；桌面侧边栏固定 208px（`.nav-item h-38px`，选中态 `line/14` 底），右侧 `.native-window`：桌面 `lg:mb-2 lg:ml-[208px] lg:mr-2 lg:h-[calc(100vh-8px)]`；
- 移动端 `< lg`：侧栏变抽屉（`mobileOpen`），内容窗口去边距/圆角，顶栏保留；主区 `scrollbar-thin flex-1 overflow-y-auto`；
- 顶栏 `Topbar`：状态胶囊 + 账号菜单，页面切换时主区 `scrollTo({top:0})`；
- 内容宽度：`max-w-[1480px] mx-auto px-4 py-5 sm:px-5`；底部固定操作区在移动端留出安全区高度；
- 快捷键 `g` 前缀跳转 + `?` 帮助弹窗（Esc 关闭），输入态不触发。

### 日志页（重点参照）
- 日志行 `.log-line`：`grid-template-columns: 76px 58px 44px minmax(0,1fr)`、`gap:10px`、`align-items:start`、`px-2 py-1`、`11.5px leading-relaxed`；
- ≤768px：收成 `62px 46px minmax(0,1fr)` 且 **隐藏来源列**；
- 时间等宽 + `muted/50`，级别 8px 徽标（灰/蓝/黄/红，带底色边框），来源 10px `muted/50`，消息 `mono ink/80 pre-wrap break-words`；
- 列表容器 `bg-bg/40 px-3 py-2 sm:px-4`，`height: calc(100vh - 300px) min-height 360px`，7px 细滚动条；
- 卡头：条数、`LIVE` 状态点/已暂停徽标、自动滚动开关；工具栏：级别/来源分段控件 + 搜索（260px 右对齐）+ 导出/清空；
- 轮询 2s 增量、暂停保留缓冲、上滚自动停跟随、回到底部恢复、空态/骨架/导出当前筛选齐全。

## 7. 与我们应用对照明示（改前端时的核对点）

1. 我们的 `--sp-1..4`（4/8/12/16）对应 Momo 的 4px 栅格；Momo 卡片内距 20px 比我们 16px 略宽；
2. 我们的 `.ui-card` / `.fold` / `.btn-danger` 规范与上面组件语义一致：危险按钮必须是描边+低底色，开关用 40×22 `role=switch`；
3. 日志页列宽/字号/颜色透明度已按 Momo 对齐；移动端三页“顶部空白”要排查外层网格 `align-content` 是否把剩余高度分给顶部条（历史教训）；
4. 弹窗必须挂 `body` 顶层、层级高于遮罩类组件，点遮罩/Esc 可关。
