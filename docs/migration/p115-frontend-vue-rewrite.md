# p115assistant 前端 Vue3 组件化重构记录

日期：2026-12-19
范围：仅 `apps/p115assistant/frontend/` 源码与产物 `fnos/app/ui/index.html`；后端 `fnos/app/server/`、`VERSION` 语义、单文件产物形态均未改。

## 1. 重构结论

- 删除 `frontend/src/legacy.js`（原 5076 行，顶层函数挂 333 个到 `window`，含 `data-on*` 还原 hack、内联 `onclick/oninput`、字符串拼 HTML + `innerHTML` 主界面渲染）。
- `App.vue` 改为纯 Vue3 `<script setup>` 外壳（原 1068 行 DOM 模板 + `data-on*` 属性全部重写为组件与 `@click/@change/@input/@keydown` 绑定）。
- 接口调用全部收敛到 `src/api.js`（59 个 action 名称、参数、GET/POST 与原 `legacy.js` 逐一对应，脚本比对无缺无多）。
- 状态全部使用 `ref/reactive/computed`；计时器、轮询、Promise 弹窗、选择器、主题、SDK 初始化全部保留。
- `src/styles/app.css` 2199 行未改动，继续复用原有类名、变量与关键 `id`（`#tab-*`、`#lv2Root`、`#driveTable`、`#strmList`、`#uiDialog` 等）以保证视觉一致。
- 单文件构建产物形态不变：`vite build && node scripts/inline-build.mjs` → `fnos/app/ui/index.html`（无 assets 外链）。

## 2. 文件树与职责

```
apps/p115assistant/frontend/src/
├── main.js                       # 挂载 Vue；@trimjs/web-app 初始化 window.TrimApp/window.trimApp 并派发 trimapp-ready
├── api.js                        # call()/friendlyError()、全部 action 封装、错误条 errorBars/retry 注册
├── App.vue                       # 应用外壳：侧边导航、TopBar、各 view、全局弹窗、boot 与页签切换副作用
├── styles/
│   └── app.css                   # 原样式（未修改）
├── utils/
│   └── format.js                 # 体积/时间/客户端/STRM 状态/查重格式化与纯函数（批次推荐、去重分组等）
├── composables/
│   ├── useAppState.js            # activeTab、TITLES、gotoSettingsUpload
│   ├── useTheme.js               # 主题偏好 localStorage 键 p115.theme、跟随系统监听、data-theme 写入
│   ├── useToast.js               # toast 队列
│   ├── useDialog.js              # 自绘口令确认框 / 名称输入框的 Promise 控制与状态
│   ├── useValidation.js          # 6 个字段即时校验与 fieldHints
│   ├── useDirty.js               # 设置页 5 个区块脏状态、保存全部提示与 body.has-savebar
│   ├── useAuth.js                # 账号状态、账号信息派生、退出登录
│   ├── useStatusCapsule.js       # 顶栏状态胶囊（8s 轮询 watcher_status/upload_status）
│   ├── useQrLogin.js             # 扫码登录弹窗、二维码渲染、check_login 3s 轮询
│   ├── useDrive.js               # 网盘导航栈/面包屑/目录列表/取链/重命名/新建/删除预览
│   ├── usePickers.js             # 本地目录（browse_local）与 115 目录（dirs_only）选择器
│   ├── useUpload.js              # 上传状态、失败清单、主操作/取消、watcher_status 10s 轮询、风控条
│   ├── useMappings.js            # 上传配对草稿/回滚/提交、配对摘要与状态
│   ├── useSignin.js              # 签到状态/记录/时段/自动签到配置保存
│   ├── useStrm.js                # STRM 配对 CRUD、同步概览、后台任务轮询/取消、临时生成一次
│   ├── useStrmDelete.js          # 联动删网盘开关、待处理队列、5s 状态轮询、待处理弹窗动作
│   ├── useSettings.js            # 运行/通知/上传/STRM 配置读写、保存全部、恢复默认、热更、清理开关
│   ├── useLogs.js                # 可见日志页（logs_list 2s 轮询、筛选/搜索/导出/清空）+ 旧 records 轮询
│   └── useDup.js                 # 查重报告/单条删除/云盘结果轮询/队列轮询/失效与排除清单/批量整理/全局批量
├── components/
│   ├── TopBar.vue                # 标题、状态胶囊、账号菜单
│   ├── ToastHost.vue             # 提示条
│   ├── ErrorBar.vue              # 统一错误条（重试）
│   ├── ConfirmDialog.vue         # 口令确认 / 提示 / 目录删除预览弹窗（#uiDialog）
│   ├── NameDialog.vue            # 新建文件夹 / 重命名名称弹窗（#nameDialog）
│   ├── QrLoginDialog.vue         # 115 扫码登录弹窗
│   ├── TargetPickerDialog.vue    # 选择 115 目录
│   ├── SrcPickerDialog.vue       # 选择本地目录
│   ├── StrmPendingDialog.vue     # STRM 待处理弹窗
│   ├── StrmCard.vue              # STRM 配对卡片
│   ├── MappingManager.vue        # 设置页上传配对管理表
│   ├── MappingRow.vue            # 上传配对行（就地改名、启停、目录选择、删除）
│   └── dup/
│       ├── DupFileRow.vue        # 查重文件行（删除/重试/结果反馈）
│       ├── DupDetailDialog.vue   # 单组重复文件详情
│       ├── DupBatchDialog.vue    # 单组批量整理
│       └── DupGlobalDialog.vue   # 全局批量处理
└── views/
    ├── DriveView.vue             # 网盘
    ├── UploadView.vue            # 上传
    ├── SigninView.vue            # 签到
    ├── StrmView.vue              # STRM
    ├── SettingsView.vue          # 设置
    ├── RecordsView.vue           # 日志（可见的 lv2 日志流）
    └── DupView.vue               # 查重
```

组件均不超过约 520 行（最大 `SettingsView.vue` 520 行）；逻辑按域收敛在 `composables/`。

## 3. 旧函数 → 新组件 / 模块对照表

| 旧 `legacy.js` 函数 / 逻辑 | 新位置 | 说明 |
|---|---|---|
| `restoreLegacyEventAttrs`（`data-on*` hack） | 已删除 | 全部改为 Vue 模板事件绑定 |
| `call` / `refreshAuth` / `friendlyError` | `src/api.js` | 请求头、网络失败文案、`__net` 附加信息保持一致 |
| 全部 action 调用（59 个） | `src/api.js` 的 `api.*` | action 名、query 参数、POST body、GET/POST 完全一致 |
| `window.TrimApp` / `window.trimApp` / `trimapp-ready` | `src/main.js` | SDK 初始化与派发事件保留 |
| `openPhraseDialog` / `bindPhraseDialog` / `closePhraseDialog` / `setPhraseDialogPreview` / `syncPhraseDialogState` / `submitPhraseDialog` / `confirmAction` / `confirmDanger` / `showNotice` | `useDialog.js` + `ConfirmDialog.vue` | 口令即时校验、目录预览 loading/ok/error、焦点/陷阱/Esc/遮罩行为保留；预览改为数据渲染，无 `innerHTML` |
| `openNameDialog` / `bindNameDialog` / `submitNameDialog` / `closeNameDialog` / `validateDiskName` | `useDialog.js` + `NameDialog.vue` + `utils/format.validateDiskName` | 校验文案逐字保留 |
| `showToast` | `useToast.js` + `ToastHost.vue` | 2.6s 自动消失 |
| `showErrorBar` / `hideErrorBar` / `retryErrorBar` / `ERR_RETRY` | `api.js`（`errorBars`、`registerRetry`）+ `ErrorBar.vue` + `App.vue` 注册 | 隐藏页签时降级 toast 与原逻辑一致 |
| `themeMql` / `themePref` / `resolveTheme` / `applyTheme` / `setThemePref` / `initTheme` | `useTheme.js` + `SettingsView.vue` | `index.html` 的 `themeBoot` 首帧脚本保持不变 |
| `renderAccount` / `authStateOf` / `applyAuthStatus` / `acctLogin` / `acctLogout` / `setAuth` / `clientTypeName` / `clientTypeHint` / `toggleAcctMenu` / `closeAcct` | `useAuth.js` + `TopBar.vue` + `utils/format.js` | 头像/标签/客户端徽标/提示文案一致 |
| `updateStatusCapsule` | `useStatusCapsule.js` + `TopBar.vue` | 监听/上传/风控胶囊，8s 轮询 |
| `openQr` / `fetchQr` / `pollLogin` / `closeQr` / `renderQrCanvas` / `showQrErr` / `hideQrErr` | `useQrLogin.js` + `QrLoginDialog.vue` | 两次重试（间隔 1.5s）、3s 轮询、二维码渲染失败提示一致 |
| `boot` | `App.vue` `onMounted` | 首屏顺序：主题 → 网盘 → status → 设置 → 胶囊 → 轮询/监听/被动刷新 |
| 页签点击处理 | `App.vue` `watch(activeTab)` | 离开 STRM 停任务轮询；上传/设置/STRM/签到/查重/日志进入时的加载与轮询全部保留 |
| `refreshDrive` / `crumbSegments` / `renderDriveCrumb` / `gotoCrumb` / `bindDriveCrumb` / `fetchLink` / `closeLinkResult` / `copyLinkResult` / `enterDir` / `goUp` / `loadDirPreview` / `deleteItem` / `renameRow` / `diskMkdirFlow` / `fmtMtime` / `fmtSize` | `useDrive.js` + `DriveView.vue` | 面包屑折叠/展开、空目录/错误重试、删除预览逐项一致 |
| `openSrcPicker` / `closeSrcPicker` / `loadSrcDirs` / `srcClick` / `srcGoUp` / `srcConfirm`；`openTargetPicker` / `closeTargetPicker` / `loadTargetDirs` / `targetDirClick` / `targetGoUp` / `targetConfirm` | `usePickers.js` + `SrcPickerDialog.vue` / `TargetPickerDialog.vue` | 两套选择器的空态、已选文案、上级禁用逻辑一致 |
| `sweep` / `uploadStatus` / `bumpStat` / `toggleFailures` / `jumpToUploadFailures` / `refreshUploadFailures` / `retryUploadFailure` / `dismissUploadFailure` / `retryAllFailures` / `updateMainAction` / `onUploadMainAction` / `cancelTask` | `useUpload.js` + `UploadView.vue` | 主按钮 idle/busy 切换、取消中、失败明细展开保持、数字脉冲/闪烁动画保留 |
| `refreshWatchStatus` / `startWatchPolling` | `useUpload.js` | 序号防乱序、10s 轮询、风控条文案一致 |
| `loadMappings` / `markMappingDraft` / `rollbackMappingDraft` / `discardMappingChanges` / `commitMappingDraft` / `mappingTargetTitle` / `mappingRowEl` / `renderMappingCards` / `renderTaskRows` / `refreshMappingStatusCells` / `addMappingCard` | `useMappings.js` + `MappingManager.vue` + `MappingRow.vue` + `UploadView.vue` | 草稿只改内存、保存时先删后存、新行自动进入改名、放弃回滚保留 |
| `loadSettings` / `loadAppSettings` / `loadExtensions` / `markDirty` / `clearDirty` / `updateDirtySummary` / `saveAllCfg` / `saveRunCfg` / `saveNotifyCfg` / `saveAppCfg` / `saveUploadCfg` / `saveStrmCfg` / `restoreDefaultExtensions` / `testNotify` / `toggleCleanupAfterHotfix` / `dirsOverlap` / `uploadDeleteSourceOverlap` | `useSettings.js` + `useDirty.js` + `SettingsView.vue` | 5 区块脏状态、保存全部汇总/失败、覆盖目录拦截、默认扩展名一致 |
| `validateField` / `setFieldHint` / `bindLiveValidation` / `EXT_LIST_ERROR` | `useValidation.js` + 各 view | 6 个字段失焦校验、错误提示与 `aria-invalid` |
| `hotfixMiniClick` / `hotfixMiniCheck` / `hotfixMiniApply` | `useSettings.js` + `SettingsView.vue` | 检查/应用确认/重启倒计时刷新保留 |
| `checkinNow` / `refreshSigninStatus` / `refreshSigninRange` / `toggleSigninCfg` / `saveSigninCfg` | `useSignin.js` + `SigninView.vue` | 今日状态、最近 5 条、跳过/失败徽标、保存时间文案一致 |
| `loadStrmMappings` / `saveStrmBase` / `refreshStrmPage` / `strmCardEl` / `refreshStrmCard` / `saveStrmCard` / `addStrmCard` / `strmStateInfo` / `fmtRelativeTime` / `fmtStrmDuration` / `renderStrmOverview` / `toggleStrmOverview` / `strmJobSummary` / `renderStrmJob` / `pollStrmJob` / `finishStrmJob` / `cancelStrmJob` / `runStrmSync` / `resumeStrmJob` / `stopStrmJobPoll` | `useStrm.js` + `StrmView.vue` + `StrmCard.vue` + `utils/format.js` | 进度文案/百分比、排队提示、取消/完成/刷新逻辑逐条对应 |
| `toggleOnceCard` / `pickOnce` / `renderOnceCards` / `runStrmOnce` | `useStrm.js` + `StrmView.vue` | 一次性任务台保留 |
| `onStrmReverseToggle` / `openStrmPending` / `closeStrmPending` / `strmPendingAct` / `strmPendingRetryQueued` / `strmPendingForceCleanup` / `refreshStrmDeleteStatus` / `startStrmDeletePoll` / `stopStrmDeletePoll` | `useStrmDelete.js` + `StrmPendingDialog.vue` + `SettingsView.vue` | 5s 轮询、待处理条目、确认文案一致 |
| 日志页 v2 内联 IIFE（`fetchLogs` / `filtered` / `render` / `setSeg` / 导出 / 清空 / 自动滚动） | `useLogs.js` + `RecordsView.vue` | 2s 轮询、级别/来源/类型/搜索筛选、1500 条缓冲、DEBUG 不进「全部」、导出文件名一致 |
| 旧隐藏日志流函数（`pollLog` / `logItemsFromResponse` / `mergeLogItems` / `buildLogUnits` / `renderLogStream` / `applyLogCompact` / `loadEarlierLogs` / `clearLogs` 等） | `useLogs.js` 中保留 `records?scope=log&limit=2000` 轮询；隐藏 DOM 未重建 | 旧实现中 `lv2` 初始化时已将 `.records-stack` 设为 `display:none`，该界面在现版本不可见；详见风险项 |
| `loadRetransfer` / `loadProjectionCompare` / `switchProjection` / `rollbackProjection` | `useStrm.js` 保留只读接口调用（`retransfer_journal` / `strm_state_compare`）；其余封装在 `api.js` | 旧 `App.vue` 中也没有对应投影/重传卡片 DOM，现版本只保留原调用时机 |
| 查重：`loadDupPage` / `runDupScan` / `clearDupHistory` / `runDupSingleDelete` / `setDupCloudResult` / `startDupCloudPoll` / `stopDupCloudPolls` / `loadDupQueue` / `startDupQueuePoll` / `stopDupQueuePoll` / `dismissDupOrphans` / `onDupSuppressToggle` / `clearDupSuppress` / `removeDupSuppressEntry` / `openDupGroupDialog` / `closeDupGroupDialog` / `renderDupReport` / `dupRenderFile` / `renderDupOrphanLedger` / `renderDupSuppress` / `renderDupSuppressList` | `useDup.js` + `DupView.vue` + `components/dup/*` + `utils/format.js` | 报告/单条删除/网盘状态轮询/队列 2s 轮询/失效记录/排除清单/云盘状态反馈文案一致 |
| 查重批量：`DUP_BATCH_STRATEGIES` / `dupBatchRecommend` / `dupBatchReason` / `dupBatchSelectedPaths` / `dupBatchRender` / `dupBatchUpdateMetric` / `dupBatchToggle` / `dupBatchRecompute` / `dupBatchScopeChanged` / `dupBatchValidate` / `openDupBatchDialog` / `closeDupBatchDialog` / `dupBatchExecute` / `dupBatchCodeText` | `useDup.js` + `utils/format.js` + `DupBatchDialog.vue` | 保留策略、推荐理由、范围/口令校验、结果行与 toast 一致 |
| 全局批量：`dupGlobalPlanFor` / `dupGlobalSummaryCalc` / `openDupGlobalDialog` / `closeDupGlobalDialog` / `dupGlobalRender` / `dupGlobalExpand` / `dupGlobalSetKeep` / `dupGlobalSetFilter` / `dupGlobalUpdateSummary` / `dupGlobalUpdateDanger` / `dupGlobalToggle` / `dupGlobalSelectAll` / `dupGlobalSelectClear` / `dupGlobalTrimToLimit` / `dupGlobalScopeChanged` / `dupGlobalValidate` / `dupGlobalExecute` | `useDup.js` + `utils/format.js` + `DupGlobalDialog.vue` | 50 条上限、超出上限标记、筛选、设为保留、范围与口令校验一致 |
| 其他工具：`fmtSize` / `fmtRelativeTime` / `fmtStrmDuration` / `fmtDupSize` / `fmtDupWhen` / `fmtDupTime` / `esc` / `escAttr` / `escapeHtml` / `escjs` / `histDateKey` 等 | `utils/format.js` / 模板自动转义 | Vue 文本插值自动转义；不再需要手工拼 HTML 转义 |

## 4. 行为对齐清单（逐页）

图例：✅ 已实现并已在无头浏览器冒烟自查；⬜ 原界面未包含/不可达，已记录风险。

### 4.1 全局外壳 / 顶栏
- ✅ 侧边导航 7 个页签（网盘/上传/STRM/签到/日志/查重/设置），标题与图标一致
- ✅ 顶栏面包屑「115网盘助手 / 当前页」与 `TITLES` 对应
- ✅ 状态胶囊：监听中 / 上传 N+M / 风控暂停 X分；8s 轮询
- ✅ 账号菜单：头像、标签、客户端徽标、登录/切换账号、退出登录确认与提示，点击外部/Esc 关闭
- ✅ 主题三档切换、`localStorage p115.theme`、跟随系统监听、首帧 `themeBoot` 保留
- ✅ 全局 toast 与统一错误条重试
- ✅ `@trimjs/web-app`：`window.TrimApp`、`window.trimApp`、`trimapp-ready` 事件
- ✅ 离开 STRM 停任务/删除轮询、页面隐藏停查重队列、visibilitychange/focus 被动刷新

### 4.2 网盘页
- ✅ 上级/面包屑（超过 4 级省略号展开、点击层级跳转）、刷新、新建文件夹、扫码登录按钮条件显示
- ✅ 表格字段：名称/图标/大小/修改时间/操作；目录行单击或 Enter/Space 进入
- ✅ 取链卡片（再点关闭、复制、成功聚焦选中）、重命名、删除预览与确认、空态/加载失败重试
- ✅ 请求：`disk_list` / `link` / `disk_rename` / `disk_mkdir` / `disk_delete`

### 4.3 上传页
- ✅ 统计带（进行中/待处理/风险/监听状态）、主按钮 idle/busy 切换与取消任务确认
- ✅ 失败清单摘要/展开/重试/忽略/全部重试、失败跳转徽标
- ✅ 风控条（limited / 非 conservative 档位提示）
- ✅ 任务概览表（名称/目标/状态：未保存/已停用/监听中/启动中/未监听 + 待稳定 title）
- ✅ 配对摘要与「去设置页管理配对」
- ✅ 请求：`upload_status` / `watcher_status` / `upload_failures` / `upload_failures_retry` / `upload_failures_dismiss` / `upload_sweep` / `task_cancel` / `upload_mappings`

### 4.4 签到页
- ✅ 今日签到状态、时段徽标、立即签到（busy 态）、最近签到时间/结果、自动签到开关提示
- ✅ 自动签到设置折叠区（启用、时段输入、失焦校验、保存、保存时间）
- ✅ 最近 5 条签到记录表（时间/详情/结果徽标）与空态
- ✅ 请求：`history?type=checkin&limit=100` / `checkin_now` / `get_config` / `save_config`

### 4.5 STRM 页
- ✅ 配对列表（名称就地保存、启停、选 115/输出目录、删除统计与确认）、空态、添加配对
- ✅ 同步概览（上次同步/用时/结果/错误数/新增更新删除跳过、明细展开）、空态
- ✅ 生成全部（提交中/排队/进度/中止/终态 toast/错误条）、刷新、说明与配对计数
- ✅ 临时生成一次（选择两目录、校验提示、确认、结果着色/toast/错误条）
- ✅ 进入页恢复后台任务、`strm_status` / `strm_mappings` / `strm_job` / `strm_sync` / `strm_cancel` / `strm_once` / `delete_strm_mapping` / `strm_mapping_stats`
- ⬜ 旧版投影切换/重传记录卡片在旧 `App.vue` 中即无 DOM；只读请求 `strm_state_compare` / `retransfer_journal` 仍按原时机调用

### 4.6 设置页
- ✅ 运行组：主题即时切换、应用启用、播放代理端口（校验/回车保存）、保存运行
- ✅ 通知组：飞书通知、Webhook（密码框/留空不改/校验）、签到通知、发送测试通知、保存通知、错误条
- ✅ 上传组：附属文件、上传节奏、访问频率、媒体/附属扩展名（校验）、身份冲突、配对管理表（增删改/启停/选择目录/放弃改动）、恢复默认、保存上传
- ✅ STRM 组：播放地址（校验/实际地址/外网提示）、上传后生成/删源、只生成新增、复制字幕海报、错误条、保存 STRM
- ✅ 删除与清理：联动删网盘开关（开启确认/失败回滚/仅记录状态/描述/待处理入口/上次处理）、热更后自动清理备份
- ✅ 关于：版本、检查/应用功能更新、状态提示
- ✅ 底部保存栏：未保存区块数、保存全部（逐区 silent 保存、失败汇总）、`body.has-savebar`
- ✅ 所有字段失焦校验与回车提交
- ✅ 请求：`get_config` / `save_config` / `strm_mappings` / `strm_status` / `strm_delete_status` / `strm_delete_resolve` / `strm_reverse_retry` / `strm_cleanup_force` / `check_hotfix` / `apply_hotfix` / `test_notify`

### 4.7 日志页（可见的 lv2 日志流）
- ✅ 三段筛选（运行/操作、级别、来源）、搜索防抖 150ms 与清除按钮
- ✅ 概览四卡（后端 total / 运行 / 操作 / 警告错误，DEBUG 不计入）
- ✅ 暂停/继续（LIVE 徽标）、导出 `.log`、清空确认（`logs_clear`）
- ✅ 自动滚动开关、滚动到底恢复跟随、空态/筛选空态/清除筛选、降级提示
- ✅ 空态与筛选条件文案、底部说明文案逐字一致
- ✅ 2s 增量拉取、1500 条缓冲、latestId 回退重置
- ✅ 旧隐藏日志页的 `records?scope=log&limit=2000` 4s 轮询按原条件保留（仅日志页签可见时）

### 4.8 查重页
- ✅ 开始扫描（骨架/错误条）、批量处理入口禁用联动、清空查重历史（预览确认）、错误条
- ✅ 失效记录折叠区（数量/样本文案/删除失效记录）
- ✅ 重复组卡片（名称、备注、文件数、已删数）与空态/无重复空态
- ✅ 单组详情弹窗（文件行、网盘位置、大小/时间、删除/重试、反馈、批量整理、关闭/遮罩/Esc/焦点恢复）
- ✅ 单条删除（先读 `get_config` 拼文案、执行、本地删除后移出分组、cloud pending 1s×6/6s 轮询）
- ✅ 今日/跨年时间显示、体积显示、网盘状态 ✔/—
- ✅ 批量整理弹窗（策略选择、推荐保留/理由、范围、云盘开关禁用、口令校验、结果行、执行后重载）
- ✅ 全局批量处理（勾选/全选/全不选/只选建议明确、筛选、超限提示、按顺序取前 50、展开、设为保留、范围/危险提示、口令校验、执行后更新报告）
- ✅ 处理队列（2s 轮询、活跃/历史行、失败保留上次列表与提示、页面隐藏停止）
- ✅ 请求：`dup_report` / `dup_scan` / `dup_clear_preview` / `dup_clear_history` / `dup_execute` / `dup_cloud_status` / `dup_queue` / `dup_orphan_prune` / `dup_suppress*`
- ⬜ 排除清单 `<details id="dupSuppress">`：旧 `App.vue` 初始带 `hidden`，旧逻辑只有自身展开事件才会取消 hidden，实际不可从 UI 打开；新实现保留同样的初始隐藏与懒加载/搜索/清空/移除逻辑（如需开放，可将其初始 `suppressVisible` 置 `true`）
- ⬜ 单组详情关闭的 120ms 淡出动画改为即时关闭（不影响功能与布局）

## 5. 构建与冒烟验证

### 构建
```bash
cd apps/p115assistant/frontend
npm run build
# vite build + inline-build → ../fnos/app/ui/index.html（单文件，无 assets 目录/外链）
cd ../../..
python3 scripts/gen_runtime_manifest.py --app p115assistant 2.1.0
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
# ✅ runtime-manifest.json 与仓库一致（35 个文件，版本 2.1.0）
```

静态自查：
- `grep -rnE "data-on|onclick=|oninput=|onchange=|ontoggle=|innerHTML|v-html|legacy\.js" frontend/src` → 0 命中
- `grep -rn "window\..* =" frontend/src` → 仅 `main.js` 的 `window.TrimApp` / `window.trimApp`（宿主 SDK 要求）
- 产物 `fnos/app/ui/index.html`：`legacy.js` / `window.call` / `data-onclick` / `onclick=` 均 0 命中；无 `<script src=` / `<link href=` 外链；`themeBoot`、`trimapp-ready` 存在
- 旧/新 action 名称集合脚本比对：无缺失、无多余（59 个）

### 无头浏览器冒烟
环境：系统 Chromium 158 headless + CDP，本地静态 mock 服务器（返回各 action 样例 JSON 并记录请求）。

已执行并自查：
- 页面挂载成功，默认网盘页渲染 2 行，顶栏胶囊/账号信息渲染
- 主题切换亮色并写入 localStorage / `data-theme` / `data-theme-pref`
- 7 个页签逐个切换：标题与可见 pane 正确
- 上传页统计、失败行、任务行、监听文案；STRM 配对/概览/帮助；签到状态与历史；日志筛选/搜索/清空确认；查重卡片/失效提示/详情弹窗/批量整理（含口令校验与结果）；全局批量（勾选/筛选/设为保留/执行结果）；设置字段/配对改名/目录选择回填/放弃改动/脏状态与保存全部；扫码弹窗渲染二维码、切换方式、关闭
- 重命名/删除预览确认框、STRM 待处理弹窗 Esc、上传重试等交互
- 控制台/未捕获异常：0（仅浏览器自动请求 `/favicon.ico` 的 404 资源日志，应用未定义 favicon）

## 6. 未覆盖 / 风险项

1. **旧隐藏日志流界面**：原 `legacy.js` 末尾 lv2 日志初始化时把 `#tab-records > .records-stack` 设为 `display:none`，旧日志流（分组、加载更早、自适应压缩行、Vue 外的 records 渲染）实际上不可见。本次保留可见 lv2 日志页完整功能，并保留 `records?scope=log&limit=2000` 轮询与 `records_count/records_clear` 的 API 封装；若未来要恢复旧日志流界面，需要另行实现。
2. **查重排除清单入口**：如上，旧页面该 `<details>` 初始 hidden 且无解除 hidden 路径；新实现保持同样行为，功能代码完整。若产品意图是可见，需把初始 `suppressVisible` 改为 `true`（一行改动）。
3. **旧版投影对比 / 重传记录卡片**：旧 `App.vue` 已无对应 DOM；只保留 `strm_state_compare` / `retransfer_journal` 原有调用时机，接口封装 `strm_state_switch` / `strm_state_rollback` 也留在 `api.js` 但无 UI 入口。
4. **错误条位置**：旧 `strmErrorBar` 位于设置页 STRM 组内，因此在 STRM 页签出错时会降级为 toast；新实现沿用该行为（`api.js` 中 `strm → settings` 映射）。
5. **细节差异**：单组查重详情关闭的淡出动画、部分按钮焦点恢复、目录选择器 Esc（旧版无、新版补充关闭）等不影响功能与布局的小差异。
6. **真机 WebView 兼容**：构建目标仍为 `es2015` + IIFE + 单文件内联；本次用桌面 Chromium 验证，未在飞牛手机端内置 WebView 真机回归（遵循“不连 NAS”约束）。
7. **后端未改**：未改 `fnos/app/server/`；接口契约按旧前端调用逐项对齐，但实际数据字段兼容性仍以现有后端测试与真机数据为准。
