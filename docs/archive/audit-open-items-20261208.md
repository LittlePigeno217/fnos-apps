# p115assistant / checkin 未修问题清单

> 来源：[`docs/archive/audit-20260921.md`](archive/audit-20260921.md)（2026-09-21 时点审计）逐条复核结果。
> 复核日期：2026-12-08，复核时版本：p115assistant `1.7.3`、checkin `2.1.6`。
> 只列**仍未修**（A）与**待确认/待决策**（B）的项；**已修复归档**集中在 C 节，按修复时间记录现象/根因/修法/版本与提交/验证方式。
> 更早的已修项仍在归档报告里，不回填本节。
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

## C. 已修复记录（2026-12-08 真机验证）

> 这一节是**已修复项**的归档，与上面的待办清单分开：只记「今天真机验证中实测出来并当场修掉」的坑。
> 这四条都是**真机组合验证中实测出来的，不是代码审查推测**；其中第 1 条曾导致一次真实云端文件被删
> （`成人库/涼森れむ/ABW-339/ABW-339.mp4`，6,432,769,010 B，已从 115 回收站恢复并用单次生成重建 `.strm`）。

### C1. 「放弃并重建」后，本地还没补回来时反向删除会重新武装并删云端

- **现象**：在确认队列点「放弃并重建」后，若本地 `.strm` 尚未被同步补回来，反向删除轮询会把「快照里有、磁盘上没有」重新判成用户删除，并**自动执行**云端删除（真机实测：15:28:04 台账转 `deleted`，云端媒体进回收站）。
- **根因**：dismiss 只撤销台账意图与墓碑，不留任何「等重建」状态；重建完成前任何一次事件/轮询都能重新生成 armed 墓碑，`_processTombstone` 直接调 `deleteFile`。
- **修法**：新增落盘的「待重建」标记（`<DATA>/strm_rebuild_pending.json`，24h 兜底过期）。标记期间允许写回重建，但 `_addTombstone` 拒绝生成墓碑、`_recordDeleteIntent` 不记自动意图、`_processTombstone` 撤掉墓碑并跳过云端删除；重建成功（写回磁盘）后自动清标记；用户显式「删除云端」时清标记并放行。设置页 STRM 区新增「待重建」列表（路径 + 标记时间）。
- **版本与提交**：v1.7.7，`1cce93e`
- **如何验证**：`tests/rebuild-pending.test.js` 6 项（标记持久化与过期、dismiss 后自动推断被拦、标记期间 `strmOnce` 仍能重建并清标记、已有墓碑时 drain **零次 `deleteFile`**、显式确认仍可删）。真机：dismiss 后删测试目录只落 `absent`，云端不再被删。

### C2. 「强制清理孤儿」绕过「本轮有写失败」这道闸

- **现象**：输出目录写失败（EISDIR）时点「强制清理孤儿」，仍删掉本地 3 个 `.strm`，审计记 `forced_fail_writes`。
- **根因**：`trip = reason !== "" && !force`——`force` 把三道闸（写失败 / 比例异常 / 历史波动）一并跳过。
- **修法**：`force` 只允许跳过比例异常与历史波动，写失败永远拦（`forceAccepted = force && reason !== "fail_writes"`）。被拒时审计记 `fail_writes_force_rejected`，日志/历史/任务状态提示「本轮有写操作失败，请先排查后再清理」，并带最多 3 条「文件：原因」样例；`held` 里落 `failures` 与 `force_rejected`。
- **版本与提交**：v1.7.8，`5a02c15`
- **如何验证**：`tests/cleanup-guard.test.js` A11–A13 与 B-new（写失败 + force → 被拒且零删除；比例超限 + force → 放行；波动异常 + force → 放行）。

### C3. 「放弃并重建」不清同路径的查重抑制项，点了放弃仍建不出来

- **现象**：点完「放弃并重建」再去生成，两条都显示「跳过 1」，必须手工到查重页移除抑制项才能建出来。
- **根因**：`_projectionBlocked` 里抑制清单与台账、墓碑是三道独立闸门；dismiss 只撤后两者，抑制项还在。
- **修法**：dismiss 时按路径清掉抑制清单里的对应条目（只动这些路径），返回值新增 `suppression_removed`，提示语补「已一并清除 N 条对应的重复记录」，并写审计 `suppress_remove_dismiss`。
- **版本与提交**：v1.7.9，`9a20c7b`
- **如何验证**：`tests/rebuild-pending.test.js` T7/T8（只清本条、其它路径不动；dismiss 后 `strmOnce` 直接 `added: 1`）。真机：JUR-910、MNGS-080-C 点放弃后无需手工清抑制项即可重建。

### C4. 「对指定目录生成一次」产生的文件，删掉后不删云端

- **现象**：删掉 `strm_once` 生成的 `.strm`，日志报「反向删除跳过 …：映射 `once:<cid>` 不存在」，只落 `unresolved`，云端文件留在原地。
- **根因**：`_deleteTrackedEntry` 只按 `mapping_id` 查配置映射；一次性任务的记录归属临时的 `once:<cid>`，永远查不到。
- **修法**：记录结构补可选字段 `source_path`（映射同步与上传后记账两条路径都写）；删除解析改三级——①配置映射优先（行为不变，`source_cid` 以映射为准）→ ②记录自带坐标（`source_cid` + `source_path` + `cloud_dir`）→ ③都没有才 `unresolved`。旧记录缺 `source_path` 时仍按原逻辑，不报错、不猜、不误删。
- **版本与提交**：v1.8.0，`14966cf`
- **如何验证**：`tests/delete-intent.test.js` OC1–OC3（once 记录可删 / 旧格式不删 / 映射优先）。真机第五组：上传 3 MB 测试文件 → 生成 `.strm`（pickcode 一致）→ 删 `.strm` 后 **3.2 秒**云端被删、台账转 `deleted`、墓碑清空。

## 复核方法

- 逐条对照当前源码 grep + 行号定位，不改代码。
- 能跑测试验证的（如 UI tag 类名、版本字面量）以源码为准；涉及真机行为的（FC-14、UI-5 的 320px 渲染）标注为待实测，不臆断。
- 审计报告本身已归档，不再回改正文；发现问题请更新本文件。

## E. 已修（2026-12-09，死代码/无效定义批）

第一批只清「不改任何行为」的项，全部在 checkin 应用：

| 编号 | 内容 | 位置 | 处置 |
|---|---|---|---|
| FC-16② | `_lastResults` 只赋值、无读取点 | `server/server.js`（原 `this._lastResults = results;`） | **删除该赋值**；确认无其它引用 |
| FC-16③ | `cfgDirty` 只置位、从不判断 | `ui/index.html`（`let cfgDirty = false;` + 3 处 `cfgDirty = true;`） | **删除声明与全部赋值**；「有更改」提示仍由 `cfgSaveBtn.textContent` 驱动，行为不变 |
| FC-5 | `setVersion()` 已无实际作用（版本一律取源码常量 `DEFAULT_CONFIG.version`） | `server/store.js`（方法）、`server/main.js`（调用点） | **删除方法与调用点**，调用处留注释说明版本单一事实源 |
| UI-2 | `--danger` 未定义但 `.btn-danger:hover` 硬编码 `#ef4444` | `ui/index.html`（`:root` 与暗色块） | **补 `--danger` / `--danger-soft` 定义**（亮色 `#EF4444`、暗色 `#F26C63`），hover 改用变量，不再硬编码 |

自检：`node --check` 三个后端文件 + 页面脚本全部通过；checkin 测试 5 pass / 0 fail；p115assistant 回归 644 pass / 0 fail；manifest `--check` exit 0。

## F. 已修（2026-12-09，三项会改变行为）

| 编号 | 内容 | 处理 | 说明 |
|---|---|---|---|
| FC-3 | `retry_count` 设置项无效（只有回显/校验，运行时无重试） | **实现生效**（保留设置项） | 新增 `Server._runCheckinWithRetry()`：对「执行失败」按 `retry_count` 重试，**最多 3 次**（钳制，避免把站点惹到限流），退避间隔 3s / 8s / 15s；**人机验证/验证码/限流/风控/429 类错误不重试**；已签到/跳过分支不重试。`runOnce` 与 `runAccount` 两个执行点都接入。UI 说明同步改成「实际最多重试 3 次，间隔 3s/8s/15s，人机验证/限流类错误不重试」 |
| FC-9 | `main.js` 不解析 `--socket` / `--data` / `--log` | **实现** | 新增 `server/argv.js`（`parseArgv` / `resolvePaths`），支持 `--k=v` 与 `--k v`；优先级 **CLI > 环境变量（CHECKIN_DATA_DIR / CHECKIN_SOCKET）> 默认路径**；`--log` 解析为绝对路径，默认 `<数据目录>/app.log`；日志读取/清空改为统一走 `LOG_PATH` |
| FC-10 | 全局运行锁让单账号运行直接被拒 | **改为排队** | 新增可排队锁 `_acquireRunLock(timeoutMs)` / `_releaseRunLock()`（FIFO，锁直接移交，避免惊群）；`runAccount` 在批量/测试占用时**排队等待最多 60 秒**，仍占用才返回「已排队等待 60 秒仍被占用」；`runOnce` 与 `testLogin` 保持原「忙则拒绝」语义不变 |
| FC-15 | 手动签到是否也发通知 | **不动** | 等用户决定 |

测试：新增 `tests/argv-and-lock.test.js`（A1–A7：argv 两种写法/路径优先级/排队移交/排队超时/重试生效/`retry_count=0` 与验证码不重试/上限钳到 3）；
checkin 全量 **12 pass / 0 fail**（原 5 + 7）；p115assistant 回归 **644 pass / 0 fail**；manifest `--check` exit 0（14 文件）。

## G. 已修（2026-12-09，FC-15 通知来源）

用户决定：**只有自动签到发通知，手动签到不发。**

| 项 | 处理 |
|---|---|
| 来源标记 | `runOnce(sitesArg, opts)` / `runAccount(site, accountId, opts)` 增加显式 `opts.trigger`；`_triggerOf()` 只认 `"manual"`，其余（缺省/非法）一律归一化为 `"auto"`——不靠"是否有界面在调用"猜测 |
| 手动 | `main.js` 路由表（界面入口）显式传 `{ trigger: "manual" }`：`runOnce` 与 `runAccount` 两个入口 |
| 自动 | 定时全量 `api.runOnce()`、补签 `api.runAccount(trg.site, trg.account_id)` 保持不带标记 → 归一化为 `auto`，照常发通知 |
| 通知判定 | 新增 `_shouldNotify(cfg, trigger)`：`this._notifier && cfg.notify_enabled === true && trigger === "auto"` 才发；手动时日志记「手动触发：本次签到不发送通知」 |
| 不变 | 签到记录、history、失败集、余额/持有快照、日志写入全部照旧，只是不发通知 |

测试：新增 `tests/notify-trigger.test.js`（N1–N5：自动发/手动不发/通知关闭或未配置不发/来源归一化/路由表与定时调用点的静态核对）；
checkin 全量 **17 pass / 0 fail**（12 + 5）；p115assistant 回归 **644 pass / 0 fail**；manifest `--check` exit 0（14 文件）。

## H. 已修（2026-12-09，前端可达性 + 窄屏顶栏）

| 编号 | 处理 |
|---|---|
| UI-7（可达性） | ①三个弹窗 `#loginModal` / `#siteModal` / `#addModal` 补 `role="dialog" aria-modal="true"` 与 `aria-labelledby`（登录弹窗用 `aria-label`）；②新增 `bindModalA11y()`：**Esc 关闭**（document 级，焦点不在弹层内也能关）+ **Tab/Shift+Tab 焦点陷阱**（首尾循环，不跑到背后页面），与 p115 助手同一套做法；③`#toastBox` 加 `role="status" aria-live="assertive"`，每条 toast 动态 `role="alert"`，读屏立即播报；④导航按钮补 `aria-label`（站点签到/运行设置/运行日志/签到历史），三个开关（总开关/飞书通知/全局代理）补 `aria-label` |
| UI-5（≤340px 顶栏溢出） | `.topbar` 加 `flex-wrap: wrap; row-gap: 8px`，标题可省略、chip `max-width:100%` 且文本 `ellipsis`；`@media (max-width:340px)` 下顶栏改**竖排**（标题在上、chip 占满一行并允许换行），不再横向溢出 |

测试：新增 `tests/ui-a11y.test.js`（U1–U5：role/aria-modal、焦点陷阱与 Esc、toast 播报、aria-label、≤340px 规则）；
checkin 全量 **22 pass / 0 fail**（17 + 5）；p115assistant 回归 **644 pass / 0 fail**；manifest `--check` exit 0（14 文件）。

## I. 已修（2026-12-09，空账号反馈 + 纯 Cookie 账号命名）

| 编号 | 问题 | 处理 |
|---|---|---|
| FC-14 | 空站点/空账号保存后消失且无反馈（静默写入空条目 → 卡片不显示） | ①**后端兜底**：`store.saveConfig` 对「新建账号且凭据字段全空」直接抛 `账号信息不能为空（<字段列表> 至少填写一项）`，由 `Server.saveConfig` 转成标准失败信封，前端原样显示；已有账号的增量更新（只带 `id/enabled`）不受影响。②**前端预检**：编辑页新建账号无凭据时不发请求，就地红字 + toast「账号信息不能为空（至少填写一个凭据字段）」；Cookie 添加页提示文案统一成同一句。③保存成功后若该站点账号数为 0，toast 明说「已保存，该站点还没有账号」 |
| FC-16① | 纯 Cookie 登录时多个账号全叫「Cookie」 | `sites.js` 新增 `cookieTag()`（cookie 的 sha1 前 4 位 → `Cookie·a1b2`）与 `accountLabelOf()`：**备注 > 用户名（脱敏）> Cookie 指纹**；`right_forum`（username/cookie）与 `ypojie`（email/password）两个 adapter 的 `getAccountLabel` 统一走它，纯 Cookie 多账号不再同名，且同一份 cookie 标签稳定 |

测试：新增 `tests/empty-and-labels.test.js`（E1–E3：空账号报错且不落盘、有凭据正常保存、已有账号增量更新不误判；L1–L4：Cookie 指纹可区分且稳定、备注/用户名优先级、ypojie 同规则、页面兜底文案存在）；
checkin 全量 **29 pass / 0 fail**（22 + 7）；p115assistant 回归 **651 pass / 0 fail**；manifest `--check` exit 0（14 文件）。
