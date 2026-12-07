# p115assistant / checkin 未修问题清单

> 来源：[`docs/archive/audit-20260921.md`](archive/audit-20260921.md)（2026-09-21 时点审计）逐条复核结果。
> 复核日期：2026-12-08，复核时版本：p115assistant `1.7.3`、checkin `2.1.6`。
> 只列**仍未修**与**待确认/待决策**的项；已修项不再出现在本文件，需要看原始描述去归档报告。
> 按风险排序：安全 → 可用性/数据 → 功能错误 → 交互与界面 → 待确认。
> 修完一项就删一条，保持本文件是「当前待办」而非历史记录。

## A. 未修（11 项）

### 1. FC-12 · checkin · 站点凭据明文落盘

- **位置**：`apps/checkin/fnos/app/server/store.js:257`（`save()` 直接 `JSON.stringify(this._cfg)` 写 `checkin_config.json`）；凭据字段见 `store.js:150-190`（`password` / `cookie` / `session`）
- **问题**：账号密码、Cookie、会话 token 全部以明文 JSON 存在应用数据目录，全模块无任何加解密实现（`crypto` 仅用于 hash/HMAC）。
- **为什么算问题**：数据目录可读即等于全部站点口令泄露；备份、导出的配置包同样携带明文。p115assistant 侧已有 Fernet 混淆层，两侧安全水位不一致。
- **建议**：对照 p115 的 `crypto.js` 引入字段级加密（种子放数据目录之外或经 PBKDF2 派生），注意保持「留空 = 保留原值」的合并语义与旧配置自动迁移。

### 2. FP-3 · p115assistant · fnOS 凭据 action 有后端无入口

- **位置**：`apps/p115assistant/fnos/app/server/main.js:92-93`（`fnos_login` / `fnos_forget`）；前端引用数 0
- **问题**：两个写接口挂在 action 表上，但 UI 没有任何登录表单，「清除凭据」按钮在 `fnos_configured` 永不为真时也永不出现。
- **为什么算问题**：不可达的凭据读写接口只是扩大攻击面和维护成本；同时用户若真需要配凭据，流程是死的。
- **建议**：二选一——补 fnOS 登录表单接线；或删除两个 action 与相关 UI 残留，只保留 root + appcenter-cli 重启路径（当前实际就靠这条）。

### 3. FC-11 · checkin · 热更后的 `process.exit(0)` 自杀兜底

- **位置**：`apps/checkin/fnos/app/server/main.js:356`（`setTimeout(() => process.exit(0), 3000)`）
- **问题**：热更应用完成后 3 秒无条件自杀兜底，而同目录 `hotfix.js:240` 明确注明「fnOS 进程退出后不会被自动拉起，严禁自杀方案」。
- **为什么算问题**：一旦 appcenter-cli 重启失败或静默不生效，应用会永久停摆且无自愈，属于「注释与代码互相打脸」的失效路径。
- **建议**：删除自杀兜底，只依赖 appcenter-cli / trim-cli 的重启结果；重启失败时改为记录状态并在 UI 显示「需手动重启」。

### 4. FC-9 · checkin · `main.js` 不解析 `--socket/--data/--log`

- **位置**：`apps/checkin/fnos/cmd/main:60-62`（启动时传三个参数）↔ `apps/checkin/fnos/app/server/main.js`（全文 `process.argv` 0 命中）
- **问题**：cmd 传了 socket / 数据目录 / 日志路径，Node 侧只读环境变量与默认值；当前靠「默认值恰好等于实际路径」对齐。
- **为什么算问题**：一旦 `TRIM_PKGVAR` 指向非默认路径或安装目录变化，配置、日志、socket 会分家：日志页静默变空、配置写错目录，且很难排查。
- **建议**：手写 argv 解析（p115 的 `main.js` 有完整实现可直接对齐），env 作为兜底。

### 5. FC-3 · checkin · `retry_count`（失败重试 1-10）设置无效

- **位置**：`apps/checkin/fnos/app/server/server.js:169`（仅回显）、`apps/checkin/fnos/app/server/store.js:295-300`（仅保存校验）；`runOnce` / `runAccount` 无重试循环
- **问题**：UI 可填「失败重试 3 次」，实际每账号只执行一次，弱网瞬时失败直接记「执行失败」。
- **为什么算问题**：设置项对外承诺了不存在的重试行为，属误导性功能；用户按它调参却得不到效果。
- **建议**：在账号级执行处按 `retry_count` 做有限重试（带退避，且限流/认证错误不重试）；或直接移除该设置项。

### 6. FC-10 · checkin · 全量锁把单账号签到也拒掉

- **位置**：`apps/checkin/fnos/app/server/server.js:427`（`runAccount` 内 `if (this._running) return fail(...)`），与 `runOnce:320` 共用同一把锁
- **问题**：全量/定时签到进行中时，单账号「立即签到」按钮一律返回「签到正在执行中」；两个单账号也不能并行。
- **为什么算问题**：与交互设计稿「单站调用应放开」的意图冲突，用户点按钮只得到拒绝，没有替代路径。
- **建议**：仅全量（`sitesArg == null`）持锁，单账号走并发或按账号粒度加锁。

### 7. FC-15 · checkin · 手动单账号签到也发飞书通知

- **位置**：`apps/checkin/fnos/app/server/server.js:493-497`（`runAccount` 内 `notify_enabled` 即发送「单账号签到通知」）
- **问题**：审计时的抱怨是「手动运行也通知」；现在单账号路径有独立文案，但行为仍在——手动点一次就发一条。
- **为什么算问题**：定时通知之外的手动操作产生额外噪音；且目前看不出是刻意保留还是漏改，行为意图不明确。
- **建议**：明确取舍——要么单账号签到不发通知（静默，仅界面 toast），要么在设置里给「手动签到也通知」开关并默认关闭。

### 8. FP-6 · p115assistant · `disk_mkdir` / `disk_rename` 仍无前端

- **位置**：`apps/p115assistant/fnos/app/server/main.js:60-61`（action 注册）；`apps/p115assistant/fnos/app/ui/index.html` 中 0 调用
- **问题**：磁盘浏览只接了 `disk_list` / `disk_delete`，新建目录与重命名两个 action 无人调用。
- **为什么算问题**：上传目标目录管理是常用操作，缺「新建/重命名」只能去别处操作；同时这两个 action 是暴露但无主的写接口。
- **建议**：在磁盘浏览区补「新建文件夹 / 重命名」入口；若短期不做，先从 action 表摘掉，避免无主写接口。

### 9. UI-7 · checkin · 弹窗无 Esc、toast 无 `role="alert"`、图标按钮缺 aria-label

- **位置**：`apps/checkin/fnos/app/ui/index.html:786`（`toast()` 无 `role`）；全文件 `keydown` / `Escape` 0 命中；`aria-*` 仅 5 处（主导航等），窄屏图标化按钮无 `aria-label`
- **问题**：设计稿要求的「Esc 关闭弹窗」「toast 读屏播报」「移动端图标按钮可读」三项未落地。站点行已改为 `<button>`（`div[onclick]` 为 0），键盘可达性比审计时有改善。
- **为什么算问题**：键盘用户关闭弹窗只能摸到关闭按钮；读屏用户听不到操作结果；移动端图标按钮对读屏是无名控件。
- **建议**：弹窗加 `Esc` 监听与焦点陷阱；toast 容器加 `role="alert"`；图标按钮补 `aria-label`。

### 10. UI-5 · checkin · 窄屏顶栏 chip 可能横向溢出

- **位置**：`apps/checkin/fnos/app/ui/index.html:143-144`（`.topbar` 无 `flex-wrap`，`justify-content: space-between`）；窄屏规则仅改 padding
- **问题**：`≤340px` 档标题与「自动签到已开启」长 chip 同排无换行空间，审计时判为 PLAUSIBLE（静态推断，未实测 320px）。
- **为什么算问题**：极窄屏（分屏/小屏手机）可能出现横向溢出或 chip 被截断，影响首屏可读性。
- **建议**：`.topbar` 加 `flex-wrap: wrap; row-gap: 6px`，或窄屏缩短 chip 文案；改完在 320px 实测一次。

### 11. UI-2 · checkin · `--danger` 变量仍未定义

- **位置**：`apps/checkin/fnos/app/ui/index.html:214`（`.btn-danger:hover` 硬编码 `#ef4444`）；`:root` 变量块（`:25-40`）无 `--danger`，只有 `--err: #DC2626`
- **问题**：危险按钮的红是硬编码，与主题里语义化的 `--err` 两套色值并存，暗色/换肤时不一致。
- **为什么算问题**：纯样式一致性问题，不影响功能；p115 侧已定义 `--danger`（`index.html:30`），两应用规范不齐。
- **建议**：统一改用 `--err`（或补 `--danger` 定义），清掉硬编码红。

## B. 待确认 / 待决策（4 项）

| # | 编号 | 应用 | 问题 | 位置 | 现状与下一步 |
|---|---|---|---|---|---|
| 1 | FC-14 | checkin | 新建站点不填账号直接保存后卡片不显示，用户以为保存失败 | `apps/checkin/fnos/app/ui/index.html:907`（空分组提示）；保存流程无空账号校验 | 代码里未找到「已保存，请添加账号」类提示，但 UI 已大改，需真机复现确认是否仍存在 |
| 2 | FC-16① | checkin | 纯 Cookie 站点多账号全显示为「Cookie」，无法区分 | `apps/checkin/fnos/app/server/sites.js:155-158`（`getAccountLabel`：有 username 用掩码，否则回退 `"Cookie"`） | 有 username 的场景已改善；纯 Cookie 多账号仍同名。待决定：用 `remark` 兜底还是接受现状 |
| 3 | FC-16② | checkin | `_lastResults` 只赋值、无任何读取点（死成员） | `apps/checkin/fnos/app/server/server.js:408` | 确认是死代码，待决定删除或接给状态接口 |
| 4 | FC-5 | checkin | `setVersion()` 已无实际作用（版本一律取源码常量） | `apps/checkin/fnos/app/server/store.js:419`；语义说明见 `store.js:104` | 行为已澄清（热更替换 `store.js` 后版本自然正确），代码冗余。待决定删除或保留兼容 |

## 复核方法

- 逐条对照当前源码 grep + 行号定位，不改代码。
- 能跑测试验证的（如 UI tag 类名、版本字面量）以源码为准；涉及真机行为的（FC-14、UI-5 的 320px 渲染）标注为待实测，不臆断。
- 审计报告本身已归档，不再回改正文；发现问题请更新本文件。
