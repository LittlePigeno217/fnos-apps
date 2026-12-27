# STRM 配置保存/读取异常修复报告

## 一、根因

### 1. 播放地址：自动地址被误当手动值写回（主因）
- 原 `useStrm.js:81`：`strmBaseUrl.value = d.manual_base_url || d.base_url || ""`。
- 未配置手动地址时，后端 `strm_status` 返回自动地址；前端把它填进输入框。
- 用户只改开关后保存，`useSettings.js:271` 会把自动地址当 `strm_base_url` 提交，手动配置被意外写死。
- 清空地址保存后，`saveStrmCfg` 调 `saveStrmBase()` 又把自动地址填回输入框，表现为清空/修改保存不了。
- 修复：输入框只回显 `manual_base_url`，自动地址仅由提示行 `strmRelayHint` 展示。

### 2. 固定检查间隔不一致：保存写 10 秒，启动恢复 60 秒
- `server_core.py:774,858` 把 `strm_delete_poll_seconds` 写死为 `10`。
- 启动迁移 `server_core.py:385-390`、默认值 `store.py:50`、常量 `server_common.py:155`、监听初始值 `server_strmdelete.py:440` 均为 `60`。
- 真机日志出现保存时“联动删网盘检查间隔: 60 → 10”，每次保存都静默改配置、每次重启又改回 60；且前端读不到这两个固定键（不在 `PUBLIC_CONFIG_FIELDS`）。
- 修复：统一固定为 60 秒 / 90 天，与启动迁移和注释一致。

### 3. 保存后回显与脏标记（次因）
- 原 `useSettings.js:290-295` 保存后只更新 `cfgSnapshot` 两个字段，且 `saveStrmBase()` 未等待；现补全字段并 `await saveStrmBase()`。
- 原 `StrmView.vue:330-332` 输入播放地址未标记脏区；现输入即 `markDirty('strm')`。

## 二、strm_delete_status 超时结论（非同源，未改）
- 真机只读探测：`GET /action/strm_status` 3ms 返回 200；`GET /action/strm_delete_status` 15s 超时（HTTP 000）。
- 原因：`server_manage.py:1633` 在状态接口内同步执行 `await self._enrichConfirmCloud(...)`；`server_strmdelete.py:2273` 的 `pendingConfirmList(50)` 最多捞 50 条 pending 台账条目；`server_manage.py:1647` 逐条调用 `_confirmCloudStat`，内部在 `server_manage.py:1706,1723` 串行 `await client.getDirList(cid)`。
- 真机台账文件现有 66 条 pending（另有 217 条 deleted），一轮最多对 50 条做上百次 115 列目录请求；单次请求超时 20s（`client.py:77`），导致接口 30~120s 超时。
- 结论：这是状态接口同步做网盘实况补全且待确认条目多导致的独立性能问题，与配置保存/读取（`save_config`/`get_config`/STRM 表单）无关；`strm_status` 不做网盘补全所以正常。
- 按要求未改任何 strm_delete 代码；后续建议单独修（状态接口不同步查网盘，或限制条数/短超时/后台异步补全）。

## 三、改动文件
- `apps/p115assistant/fnos/app/server/server_core.py:774,858`：固定检查间隔 `10 → 60`。
- `apps/p115assistant/frontend/src/composables/useStrm.js:79-86`：`saveStrmBase` 只回显 `manual_base_url`。
- `apps/p115assistant/frontend/src/composables/useSettings.js:289-298`：保存后更新 STRM 快照并 `await saveStrmBase()`。
- `apps/p115assistant/frontend/src/views/StrmView.vue:330-333`：播放地址输入即标记 `strm` 脏区。
- `apps/p115assistant/tests/python/test_server_domains.py:76`：新增 STRM 保存/读回、固定值 60/90、清空手动地址回归。
- `apps/p115assistant/frontend/tests/strm-config.test.mjs`：新增前端回归（Node + Vite SSR + mock API，无网络）。

## 四、测试结果
- 后端全量（`apps/p115assistant` 下）：`PYTHONPATH=fnos/app/server/runtime/site-packages:fnos/app/server python3 -m pytest tests/python -q` → 105 passed, 2 failed；2 个为基线已有失败（未修无关项）：
  1. `tests/python/test_main_http.py:50 HttpContractTests.test_contract_matrix_exact`（ACTIONS 契约矩阵不匹配）
  2. `tests/python/test_regression_fixes.py:202 HotfixGuardTests.test_restart_app_detects_trim_bin_candidate`（`res["ok"]` 为 False）
- 前端新增测试：`cd frontend && node --test tests/strm-config.test.mjs` → 1 passed。
- 前端编译检查（临时目录，已清理）：`npx vite build --outDir /tmp/p115-ui-build-check --emptyOutDir` → 成功。

## 五、未解决项与说明
- 未部署、未重启、未修改 NAS 运行文件；未调用删网盘/删 STRM 写接口。
- 按允许范围未重建仓库内 `fnos/app/ui/index.html`，上线前需重新构建前端产物。
- `strm_delete_status` 超时为独立问题，见第二节，未改代码。
- 基线 2 个失败保持原状。
