# p115assistant Python/FastAPI + Vue3 —— 真机功能验证报告

> 验证日期：2026-12-19（NAS 本地时间，Asia/Shanghai）
> 分支：`test/python-vue`（本地提交 `b52c742`）；本轮**未修改源码、未提交、未推送、未碰 main 分支**。
> 验证对象：已部署在 NAS 真机的 Python/FastAPI 版（自带 CPython 3.12 + uvicorn --uds）。
> 本轮只做只读验证，唯一写操作为一次幂等的 STRM 增量同步；未重启应用、未产生停机。

## 一、验证环境与方式

### 1.1 环境（只读查得）

- 连接方式：`ssh nas`（免密）；应用状态 `running`，服务未中断。
- 数据目录：`/vol1/@appdata/p115assistant/`（配置、记录、STRM/上传/删除/影子账本、日志）。
- 套接字：`/vol1/@appcenter/p115assistant/app.sock`；302 中转端口 `0.0.0.0:3667`（`relay_port=3667`）。
- 进程：自带运行时 `/vol1/@appcenter/p115assistant/server/runtime/python3.12 -m uvicorn main:app --uds ... --log-level info`，以 `root` 运行；PID 文件 `p115assistant.pid`。
- 应用版本：`2.1.0`；数据目录无新增 `.corrupt-*` 文件；启动后日志无 Traceback / ERROR。

### 1.2 验证方式

- 读写接口均通过 Unix socket：`curl --unix-socket /vol1/@appcenter/p115assistant/app.sock http://localhost/app/p115assistant/action/<name>`。
- 写端点仅执行一次 `POST strm_sync`（增量模式，幂等，body 带 `X-Trim-Userid: 1`）；另做了 4 个**未进入处理器**的防线探测（缺网关头 403、跨站 Origin 403、坏 JSON 400、错误方法 405）。
- 签到：先读 `checkin_state.json` 与签到账本，确认今日（2026-12-19）已签（`lastDate=2026-12-19`，来源 auto），故**未调用** `checkin_now`，只验证查询与调度日志。
- 未执行：上传、任何删除/清理/去重执行、`save_config`、`logout`、热更检查/应用、重启/停服、批量重建。

### 1.3 脱敏说明

- 报告只保留 success/message、字段名、数量、状态码、耗时、行数、主机类型等结论性信息。
- pickcode、播放签名 sign、完整/CDN 直链、cookie、tokens、fnos 密码、feishu webhook、完整签名 URL 均不输出；涉及处只写“存在/长度/已掩码”。
- 日志摘录不抄录具体媒体文件名、目录内容或任何凭据。

## 二、逐项验证结果表

| 项目 | 操作 | 结果 | 证据摘要 |
|---|---|---|---|
| 服务状态/登录态 | GET `status`、`check_login` | 通过 | `authenticated=true`、`auth_mode=open`、`login_client_type=alipaymini`；`check_login` 返回 `status=2`「已登录」。 |
| 配置读取 | GET `get_config` | 通过 | `success=true`，返回 40 个白名单键；`cookie/tokens/fnos_password` 未返回，`feishu_webhook` 已掩码；`enabled/checkin_enabled/watch_enabled/strm_reverse_delete` 均为 true，`relay_port=3667`。 |
| 网盘目录浏览 | GET `dirs_only?cid=0`、`dirs_only?cid=<媒体库>`、`disk_list?cid=<子目录>` | 通过 | 根目录列出 4 个目录；媒体库下返回 5 个子目录；电影库子目录返回文件/目录项（含 id/name/is_dir/size/pickcode 字段，未输出 pickcode）。 |
| STRM 状态 | GET `strm_status` | 通过 | `incremental=true`、`relay_port=3667`、`job=null`、`base_url` 已输出（脱敏）；清理安全阀未触发。 |
| 上传状态 | GET `upload_status` | 通过 | `active=false`、`pending=0`、`dirty.total=0`、风控未限流。 |
| 上传失败清单 | GET `upload_failures` | 通过 | `count=0`、`items=[]`。 |
| 上传配对/冲突 | GET `upload_mappings`、`upload_conflicts` | 通过 | 2 个上传配对；冲突 `count=0`。 |
| 文件监听状态 | GET `watcher_status` | 通过 | `enabled=true`、`running=true`、`watch.interval_ms=30000`，2 个配对均启用；快照文件数 8 / 0，`pending=0`。 |
| 联动删网盘/账本状态 | GET `strm_delete_status` | 通过（有性能问题） | `enabled=true`、`running=true`、`interval_s=10`；`snapshot_count=3014`；删除意图 67 条（deleted 66、absent 1、pending 0）；`watching` 852 个目录全部 `ok=true`。 |
| 影子账本 | GET `shadow_report` | 通过 | 只读观测：`items_total=3013`，`SYNCED=3013`，`weak_anchor=0`，`tombstones=0`，无删除/迁移动作；报告生成于启动后约 9 分钟。 |
| 日志列表/日志尾 | GET `logs_list`、`log_tail` | 通过（参数有缺陷） | `logs_list` 返回日志 v2 条目；`log_tail` 返回 300 行；但 `limit/offset` 未生效（见 P2-2）。 |
| 其他只读接口 | GET `history`、`records_count`、`dup_report`、`strm_state_compare`、`strm_mapping_stats`（无参） | 通过 | 均返回统一信封；`records_count.total=2033`（log 2018/task 15）；`dup_report` 有扫描数据；`strm_state_compare.checked=0`；无参 `strm_mapping_stats` 返回业务错误「请先选择…」（符合预期）。 |
| 302 取链 | GET `link?pickcode=<真实小文件>` | 通过 | `success=true`；返回直链（仅记录 host 类型 115 CDN、长度 221）与 `redirect_url`：路径 `/app/p115assistant/redirect`，含 `pickcode/expires/sign`，sign 为 64 位十六进制，expires 约 7 天后；未打印各项值。 |
| 302 中转端口 3667 | HEAD `http://127.0.0.1:3667/redirect?...`（合法签名/错签名/缺 expires/POST/错误路径）及主 socket 同路径 | 通过 | 合法签名 → 302，Location 指向 115 CDN（仅核对 host）；错签名 → 403；无 expires 旧 v1 → 403；POST → 405；未知路径 → 404 空壳 JSON；主 socket `/app/p115assistant/redirect` → 302；3667 上带 `/app/p115assistant` 前缀 → 404（与旧版“中转仅放行三种 redirect 路径”一致）。 |
| 签到（查询） | 读 `checkin_state.json`、`checkin_ledger.ndjson`，GET `logs_list?q=签到` | 通过 | 今日已签：`lastDate=2026-12-19`、`source=auto`；账本最近一条为本地 06:00 连续 6 天；Python 调度器 06:35 写入「每日签到：今日已签到，跳过」，未重复签到。 |
| STRM 增量同步 | POST `strm_sync {"mode":"incremental"}`（带网关头），前后各做一次 `find` 快照 | 通过 | 排队 job 成功，`state=done`，耗时 1725ms；`dirsScanned=1`、`filesFound=0`、`added/updated/removed/skipped/errors=0`；同步前后 `.strm` 均为 3014 个、目录均为 852 个，快照 diff 0 行，无非预期删除/改写。 |
| 写端点防线 | POST 缺网关头 / 跨站 Origin / 坏 JSON（`save_config` 前的 body 解析阶段）/ 错方法 / 未知动作 | 通过 | 分别 403 / 403 / 400 / 405 / 404；均未进入处理器（未写配置）。 |
| 静态页面 | GET `/app/p115assistant/` | 通过 | 200，442,445 字节单文件前端；静态资源和前缀剥离正常。 |
| 运行日志 | 检查 Python 启动后的 app.log | 通过（有安全/运维问题） | 启动后无 Traceback/ERROR/Exception，无业务 WARN；有端口 3667 和中转启动本日志；周期任务运行中；但存在访问日志泄签名与日志未轮转问题（P1-1/P2-1）。 |
| 资源占用 | `/proc/<pid>` 采样 | 异常 | 线程数 866；RSS 154,805 kB（约 151 MB）；生命周期平均 %CPU 56.7；空闲采样 4 秒内 131 ticks ≈ 32.75% 单核；繁忙时 5 秒 644 ticks ≈ 128.8% 单核。852 个目录监听各占一个轮询线程（P0-1）。 |
| 静态自查 | main.py 路由/鉴权/信封、POST 校验、热更、监听、占位实现 | 见第三、四节 | 74 个 action 方法/处理器名与旧版一致；POST 三防与旧 main.js 语义一致；无 TODO/NotImplemented 占位；发现 `log_tail` 签名不匹配、热更清单版本/格式未适配等。 |

## 三、发现的问题清单

> 严重级别：P0=上线/运行前必须处理；P1=应尽快处理；P2=低风险但建议修复。标注“旧版同存”的为旧 Node 版已存在、非本次迁移新增。

### P0-1 目录监听改为“每目录一个轮询线程”，导致线程爆炸与空闲 CPU 占用过高（迁移引入）

- **现象**：真机进程共 **866 个线程**；读取为空闲状态时仍约 **32.75% 单核 CPU**，繁忙时可达 128% 以上；启动后触发大规模背景扫描时，`[自动检查]` 单轮出现 **4m0s**、文件监听单轮 17–24s（常态 2–4s），影子账本首次生成耗时约 9 分钟（06:34 启动 → 06:43 完成）。852 个监听目录对应 852 个 `strm-watch-poller` 线程。
- **根因**：旧 Node 版 `fs.watch` 是 inotify 事件驱动、单线程事件循环，每目录只是一个轻量句柄。迁移后 `_DirPollWatcher` 为**每个目录**创建独立守护线程，每 0.5s 调一次 `os.scandir` + 逐 `.strm` stat；在 CPython 全局解释器锁（GIL）下 852 个线程每秒约 1700 次目录枚举互相争抢，拖慢事件循环中的 `asyncio.to_thread` 扫描、上传监听、影子账本与 HTTP 处理。
- **涉及文件**：`fnos/app/server/server_strmdelete.py`（`_DirPollWatcher` 约 L221-310、`syncWatchTargets/_openWatcher` L1201-1260）、`fnos/app/server/server_common.py`（`STRM_WATCH_MAX_DIRS=2000` L211）。
- **说明**：`strm_reverse_delete=true` 的用户都会触发；当前真机已实际出现。

### P0-2 热更清单仍指向 main 的 Node 版清单，且无格式/版本护栏（上线前必须处理）

- **现象（静态核对）**：
  - `hotfix.py` 的 `MANIFEST_URL/RAW_BASE` 固定指向 `main` 分支；当前 main 的 `runtime-manifest.json` 仍是 Node 版清单（`server/*.js` + 旧 `www/index.html`）。在 Python 版上点“检查功能更新”会把所有缺失的 JS 当作待更新；点“应用”会向 `server/` 写入一批 `.js` 并把 `www/index.html` 覆盖成旧 Node 前端（破坏当前 Vue 页面）。
  - `checkHotfix` 只比对文件 sha256，没有校验清单是否为 Python 布局（`server/*.py`），也不比较 manifest version 与本地 `VERSION`；`hotfixLastOk` 缓存也没有绑定清单结构/版本。
  - 路径映射本身是对的：`rawRel` 把 `server/x.py → app/server/x.py`、`www/index.html → app/ui/index.html`；`runtime-manifest.json` 实测 34 个文件（33 个 `server/*.py` + `www/index.html`），与 `runtime-files.json` 一致。
  - 重启链路：`/usr/local/bin/appcenter-cli` 在真机存在（软链到 `/usr/trim/bin/appcenter-cli`），进程以 root 运行，`restartApp` 首选路径可用；但只探测 `/usr/local/bin/appcenter-cli`，若该软链缺失才回退 trim-cli，建议同时探测 `/usr/trim/bin/appcenter-cli`。
- **涉及文件**：`fnos/app/server/hotfix.py`（L36-45、L221-226、L262-302、L305-380、L462-500）、`fnos/app/server/server_manage.py`（`_appDir` L1079、`checkHotfix/applyHotfix` L1082-1113）。
- **上线前要求**：main 分支完成 Python 版合并并重新生成 Python 版热更清单之前，该热更入口必须视为不可用；或先在代码里加清单格式与版本护栏。

### P1-1 uvicorn 访问日志把完整查询串写入 app.log（含播放签名与 pickcode）

- **现象**：实测执行 `HEAD /app/p115assistant/redirect?...&sign=...` 与 `GET /action/link?pickcode=...` 后，`app.log` 出现带完整 `expires`/`sign`（64 位）和完整 `pickcode` 的访问日志行（仅发现 1 条本次测试产生的签名行）。签名有效期约 7 天，且属于播放授权凭据；旧 Node 版只记录脱敏后的业务日志（`302 播放 … 编号=前4位***`），不逐请求打印 URL。
- **根因**：`fnos/cmd/main` 启动 uvicorn 未加 `--no-access-log`，uvicorn 默认访问日志把原始 path+query 打到 stdout（被重定向到 `app.log`）。
- **涉及文件**：`fnos/cmd/main`（L82-85）、`fnos/app/server/main.py`。

### P2-1 app.log 没有轮转、也没有统一时间戳（旧版有）

- **现象**：真机 `app.log` 已达 **4,711,050 字节**，接近旧版 5MB 轮转阈值；`fnos/cmd/main` 只是 `>> app.log 2>&1`，无轮转机制，持续增长会无限占用数据盘。日志格式也不统一：业务 `print` 和 uvicorn 访问日志没有旧版每条 ISO 时间戳。
- **根因**：旧 Node `configureLogging` 内置 5MB 轮转（保留 `app.log` + `app.log.1`）并对所有 console 输出加时间戳；Python 版改为 shell 追加重定向后未迁移该逻辑。
- **涉及文件**：`fnos/cmd/main`（L82-85）、`fnos/app/server/main.py`（无日志初始化）。

### P2-2 `log_tail` 的 `limit/offset` 查询参数被忽略（旧版同存）

- **现象（实测）**：`log_tail`、`log_tail?limit=5`、`log_tail?offset=10&limit=5` 三次请求都返回 **300 行**，参数未生效。
- **根因**：`ACTIONS` 将 GET 查询字典整体作为单个实参传给处理器；`server_misc.py` 的 `logTail(self, offset=None, limit=None)` 期望两个位置参数，实际收到 `offset={...}`，`_parse_int(dict)` 得 0，`limit` 保持默认 300。旧 main.js 同样把查询对象当单参传入，因此旧版也存在；Python 的 `_call_handler` 只按参数个数转发，未按参数名适配。
- **涉及文件**：`fnos/app/server/main.py`（`_call_handler` L683-706、GET 分支 L804）、`fnos/app/server/server_misc.py`（`logTail` L1988-2015）。

### P2-3 FileWatcher 定时扫描无并发保护，慢扫描会重叠

- **现象/风险（静态）**：`FileWatcher.start` 用 `setInterval(30s)` 调异步 `_tick`；`_tick` 内部逐个配对 `await self._scanMapping`，没有忙碌互斥。实测单轮两个配对合计可到 20s+（受 P0-1 CPU 争抢放大），若超过 30s，下一轮会与上一轮并发运行同一配对的扫描、快照合并与写盘逻辑；`_syncWatcher` 的 `setImmediate(_kick_tick)` 也会直接触发 `_tick`。上传脏集合与快照文件可能出现重复/交错写入。旧 Node 版也无显式互斥，但 Node 的扫描是事件循环内同步块，重叠概率与交错面不同。
- **涉及文件**：`fnos/app/server/server_watchers.py`（`start` L104-120、`_tick` L186-220）、`fnos/app/server/server_core.py`（`_syncWatcher` 中 `_kick_tick` L1844-1852）。

### P2-4 单个目录监听失败后不会重开；停机清理不完整（旧版同存 + 迁移后放大）

- **现象/风险（静态）**：
  - `_DirPollWatcher._fail` 只把 `info.ok=false`、`watcher=None`，但目录项仍留在 `_watchTargets`；`syncWatchTargets` 对“已存在”的目录直接跳过，导致一次瞬时 `scandir`/挂载抖动后该目录**永久不再监听**，直到应用重启（轮询 10s 的 tick 仍能兜底发现删除，但事件级及时性丢失）。旧 Node fs.watch 的 error 处理同样留在表里，语义相同。
  - `_DirPollWatcher.close` 逐目录 `join(timeout=1.0)`；852 个线程串行关闭，若个别目录挂载卡死，最坏可拖到十几分钟；且 `main.py` lifespan 退出时只调了 `_strmDeleteWatcher.stop()`，未停止 `FileWatcher` 与重试定时器。
- **涉及文件**：`fnos/app/server/server_strmdelete.py`（`_fail` L244-256、`close` L296-306、`syncWatchTargets` L1201-1226）、`fnos/app/server/main.py`（lifespan 退出清理 L648-670）。

### P2-5 `checkin_now` 手动签到开关护栏可被 POST 请求体绕过（旧版同存）

- **现象/风险（静态）**：`checkinNow(self, source="manual")` 通过 `source == "manual"` 判断是否检查 `enabled/checkin_enabled`；但 POST 分支把 JSON body 解析后的 dict 作为第一个位置参数传入，前端实际发送 `{}`（非空对象）时 `source` 变成 `{}`，`== "manual"` 不成立，跳过启用开关检查，且 `_markCheckinSuccess` 会把非 `auto` 都记为 `manual`。Python 与旧 main.js 都是“payload 作为单参传入”，行为一致，属迁移前遗留；本轮今日已签，未实际触发。
- **涉及文件**：`fnos/app/server/main.py`（POST 分发 L788-804）、`fnos/app/server/server_manage.py`（`checkinNow` L1130-1185）。

### 静态自查其他结论（非独立问题，供核对）

- **main.py 路由/鉴权/信封**：74 个 action 的 HTTP 方法与处理器名与 `p115-action-contract.json` 一致；`ok/error` 信封字段 `success/message/data` 与旧版一致；POST 三防（非空 `X-Trim-Userid` + Origin/Referer 同源 + 官方隧道域放行）与旧 `main.js` 语义一致，实测 403/400/405/404 正确；无“过松”放行。
- **POST 校验差异**：Python 在解析 JSON 后若结果非 dict 会置空（与旧 main.js 相同）；重复查询参数取最后一个（旧 `URLSearchParams` 逐项写入对象，同样后写覆盖）；重复请求头 Python 仅 `x-forwarded-for` 合并、其余后值覆盖（旧 Node 多值头会逗号合并，对 Cookie 等有微小差异）。
- **JSON 序列化差异**：`json_response` 使用 `default=str`，旧版 `JSON.stringify` 对 NaN/Infinity 输出 null、对不可序列化对象行为不同；当前业务接口未暴露此类值，属低风险差异。
- **占位/简化实现**：服务端 `server/*.py` 未搜索到 TODO/FIXME/NotImplemented/占位实现；`pass` 仅出现在异常兜底与清理失败忽略处，与旧版一致。
- **`save_config` 固定值**：`strm_delete_poll_seconds=10`、`strm_intent_retention_days=90` 在解析前被强制覆盖；与旧版逻辑一致（固定值不暴露），但因此非法值校验分支实际上不可达，属旧版遗留。
- **定时任务**：签到调度按 60s tick、在时段 `06:00-09:00` 内按 `checkin_state.json` 跳过今日已签，日志正常；影子账本 `strm_shadow_interval_seconds=0` 时仅启动跑一次，产出了 3013 条 SYNCED 报告；联动删网盘 10s tick 与每日/小时任务均在运行。`_DirPollWatcher` 轮询差异见 P0-1/P2-4：事件改为快照差分，500ms 内创建又删除的瞬态文件会漏报（对 `.strm` 影响很小，且 10s tick 另有全量快照兜底），快照按 (size, mtime_ns, ino) 判变化，不会对未变化文件重复触发。

## 四、每项问题的修复/优化方案

### 修复 P0-1：去掉“每目录一个线程”，改事件驱动或共享单线程轮询

- **涉及文件**：`fnos/app/server/server_strmdelete.py`、`fnos/app/server/server_common.py`（可选新增小工具模块）。
- **改法（推荐，分两步）**：
  1. **上线前最小止血（低风险）**：新增一个共享轮询线程（替代 `_DirPollWatcher` 每目录线程），维护 `dir -> snapshot` 字典，每次循环遍历全部监听目录（可分批，如每批 64 个目录 `time.sleep(0)` 让出 GIL），周期 1s；发现变化后仍走现有 `_dispatch_watch_event(dir, info, "rename", name)` → 300ms 防抖 → `_handleSettledPath`。把 `_watchTargets[dir]` 里的 `watcher` 对象改为共享轮询器的注册句柄，`close()` 只注销，不再 join 每目录线程。
  2. **进一步优化（中风险）**：单线程用 `ctypes` 调用 libc `inotify_init1(IN_NONBLOCK|IN_CLOEXEC)`、`inotify_add_watch(IN_MOVED_FROM|IN_MOVED_TO|IN_DELETE|IN_CREATE)`，把 wd 映射回目录，事件循环用 `select` 读取；处理 `IN_Q_OVERFLOW` 时触发一次全量快照对齐；初始化失败自动退回第 1 步轮询。
- **风险**：轮询周期从 0.5s 放宽到 1s 会增加删除事件识别延迟约 0.5s（对 300ms 防抖 + 10s tick 兜底无功能影响）；inotify 需处理目录重建/移除时的 wd 清理与 inode 校验（复用现有 `info.dev/ino` 校验）；`STRM_WATCH_MAX_DIRS` 保持 2000 不变。
- **验证方式**：本机 pytest 用临时目录模拟删/改名/建目录，断言 intent/tombstone 产出与旧测试一致；真机灰度时对比 `/proc/<pid>/task` 线程数（预期从 866 降到 <30）、空闲 CPU ticks（预期 <5%）、`[自动检查]`/`[文件监听]` 不再常驻“本轮偏慢”，再观察 `strm_delete_status.watching` 仍为 852 且 `ok=true`。

### 修复 P0-2：热更清单适配 Python 版与版本护栏（上线前必做）

- **涉及文件**：`fnos/app/server/hotfix.py`、`fnos/app/server/server_manage.py`、`docs/migration/p115-python-vue-verify.md`（操作提示）。
- **改法**：
  1. 发布顺序：先把 `test/python-vue` 合入 `main` 并运行 `gen_runtime_manifest.py --app p115assistant <新版本>`，确认 `main` 的 `runtime-manifest.json` 已是 Python 布局（`server/*.py` + `www/index.html`），再开放热更；在此之前测试包不要点击“检查功能更新”。
  2. 代码护栏（不依赖发布顺序）：`fetchManifest` 解析后增加结构校验——`files` 中 `server/` 下必须全部以 `.py` 结尾（拒绝 `.js`），`www/` 仅允许清单白名单文件（至少拒绝把旧 Node 页面写入新布局）；`checkHotfix` 读取本地 `version.VERSION`，仅当 `manifest.version > 当前版本` 才返回 `has_update=true`，版本较低/相同直接返回“无需更新/清单版本低于当前版本”；`isVersionLine` 保持每段 ≤9。
  3. `hotfixLastOk` 缓存记录清单 URL/版本/schema 指纹，结构不匹配时不返回陈旧结果。
  4. `restartApp` 的 `appcenter-cli` 候选路径补上 `/usr/trim/bin/appcenter-cli`（当前真机软链存在，属健壮性补强）。
- **风险**：严格 schema 会拒绝未来合法新增的静态资源类型；白名单需与 `runtime-files.json` 保持同一套规则，建议从 `runtime-files.json` 推导允许后缀。版本严格大于可防止误降级。
- **验证方式**：新增 pytest 用例：Node 版清单 fixture 被拒绝；Python 版清单通过；manifest.version 低于/等于 `VERSION` 不返回更新；`rawRel` 映射断言；本轮不调用真机 check/apply，待 main 清单更新后再由真机验证。

### 修复 P1-1：关掉或脱敏 uvicorn 访问日志

- **涉及文件**：`fnos/cmd/main`、`fnos/app/server/main.py`。
- **改法**：`fnos/cmd/main` 启动参数加 `--no-access-log`（保留业务日志与 uvicorn 错误日志）；如仍需请求观测，在 `main.py` 加轻量中间件，只记录 `method + 剥前缀后的路径（不含 query）+ 状态码 + 耗时`，或对 `pickcode/expires/sign/token` 等 query 值统一 `***`。
- **风险**：失去默认访问日志，需要靠业务日志/新增中间件排障；对功能无影响。
- **验证方式**：本地/真机调用 `action/link?pickcode=...` 与 `/redirect?...sign=...` 后 `grep -c 'sign='` 不再增加；用 `curl` 确认接口正常；确认 `action/log_tail` 等日志功能不受影响。

### 修复 P2-1：恢复日志轮转与统一时间戳

- **涉及文件**：`fnos/cmd/main`、`fnos/app/server/main.py`（可新增 `log_rotate.py`）。
- **改法**：在 `cmd/main` 通过环境变量传入日志路径（如 `P115_APP_LOG=$LOG_FILE`）；在 `main.py` lifespan 启动一个每 60s 检查的轻量任务：当 `os.path.getsize(log_path) >= 5*1024*1024` 时，先 `sys.stdout.flush()/sys.stderr.flush()`，把 `app.log` 重命名为 `app.log.1`（覆盖旧 `.1`，与旧版保留 2 个文件一致），再以追加方式重新 `open` 并对 fd 1/2 做 `os.dup2`，保证后续 `print`/uvicorn 输出继续写入新文件。日志格式可通过给 uvicorn 加 `--log-config` 或替换根 logger formatter 统一为 `%(asctime)s ...`；若只想最小改动，可先加轮转、不强行改 print 格式。
- **风险**：`dup2` 需注意 flush 与多线程同时写（在任务线程执行时做 `flush` 和短暂停，风险低）；重命名期间极短窗口丢日志可接受。备选方案是改由 Python `RotatingFileHandler` 接管全部输出（改动更大，需把 print 重定向到 logging）。
- **验证方式**：本地把阈值调小（如 10KB）触发轮转后检查 `app.log`/`app.log.1` 大小与后续新日志落盘；确认 uvicorn 与业务日志仍可见。

### 修复 P2-2：`log_tail` 接受查询字典参数

- **涉及文件**：`fnos/app/server/server_misc.py`（`logTail`）、可选 `fnos/app/server/main.py`。
- **改法**：`logTail(self, offset=None, limit=None)` 开头兼容字典入参：`if isinstance(offset, dict): params = offset; offset = params.get("offset"); limit = params.get("limit")`；或统一在 `_call_handler` 依据参数名绑定（只对多参数处理器，风险更大）。保持对直接位置调用（测试/内部调用）兼容。
- **风险**：低；需回归确认旧调用 `logTail(offset, limit)` 与 GET 查询两种形态都正确。
- **验证方式**：pytest 加参数化用例；真机验证 `?limit=5` 返回 5 行、`?offset=10&limit=5` 返回偏移后的 5 行、不传参仍是 300 行。

### 修复 P2-3：FileWatcher 增加防重入与完成后再排下一轮

- **涉及文件**：`fnos/app/server/server_watchers.py`、`fnos/app/server/server_core.py`。
- **改法**：给 `FileWatcher` 加 `_tickBusy` 布尔量（或 asyncio.Lock）覆盖 setInterval 与 `_kick_tick` 两个入口：进入 `_tick` 时 busy 则直接返回；结束时在 `finally` 清除。更稳妥的是把 `_tick` 改为完成后 `setTimeout(_tick, interval)` 链式调度（与影子账本一致），避免固定节拍堆叠。
- **风险**：慢扫描时下一轮会被延后（符合预期），不会遗漏（慢扫描本身已覆盖新变化；下一轮会补齐）；`pruneSnapshots`/状态重置保持幂等。
- **验证方式**：pytest 在 mock 慢扫描（sleep > 间隔）场景断言 `_tick` 不重入；真机观察 `watcher_status`/上传快照在扫描耗时 >30s 时无重复日志、无异常写入。

### 修复 P2-4：监听失败可自动重开 + 停机清理完整

- **涉及文件**：`fnos/app/server/server_strmdelete.py`、`fnos/app/server/main.py`。
- **改法**：
  - `syncWatchTargets` 遍历期望目录时，若 `dir` 已在表但 `info.ok is False` 或 `info.watcher is None`，先 `_closeWatcher(dir, info)` 再重新 `_openWatcher(dir)`；失败日志做 60s 节流，避免每 10s 刷屏。
  - 配合 P0-1 后若仍保留多线程实现，`close` 改为“先全部置 stop_event，再按总 deadline join”；若改共享轮询/inotify 则只需注销注册，天然无此问题。
  - `main.py` lifespan 的 `finally` 增加停止 `FileWatcher`（`api._fileWatcher.stop()`）和清除 `_watchRetryTimer`，避免关闭阶段仍扫描/写盘。
- **风险**：低；注意重开失败别影响 `_watchTargets` 其他目录。
- **验证方式**：本机用临时目录模拟目录暂时不可读再恢复，断言 watcher 自动重建并持续产出事件；本地停服测试确认退出时无残留定时器写日志。

### 修复 P2-5：`checkinNow` 忽略非字符串 source

- **涉及文件**：`fnos/app/server/server_manage.py`（`checkinNow`）。
- **改法**：方法开头 `if not isinstance(source, str): source = "manual"`（或从 dict 取合法 `source`，仅 `"auto"`/`"manual"` 有效）；这样 POST `{}` 会被视为 manual，重新走 `enabled/checkin_enabled` 校验；调度器的 `checkinNow("auto")` 不受影响。
- **风险**：低；若有客户端依赖传自定义 source 绕过开关（不应存在），会被拒绝。
- **验证方式**：本地测试 `checkin_enabled=false` 时 POST `{}` 返回“自动签到已关闭…”；POST 无 body 与调度器 auto 路径仍正常；真机今日已签，修复后可在下次测试环境验证。

## 五、未覆盖与建议下一步

### 未覆盖项（如实记录）

- **未触发任何真实写业务**：上传执行、网盘删除/本地删除、清理安全阀执行、查重执行/去重、自动删除执行、`save_config`、`logout`、批量重建均未执行；因此这些路径只做了静态核对与旧测试覆盖，未在真机跑通。
- **签到只验证了“今日已签”分支**：因 `checkin_state.lastDate=2026-12-19`，未调用 `checkin_now`，未验证真实 115 签到接口与账本新增写入；Python 版的自动调度“今日已签跳过”已确认正常。
- **热更检查/应用未实测**（清单仍指向 main Node 版，按要求禁止）：仅静态核对路径映射、版本判定、重启链路；`trim-cli` 会话登录与 `appcenter-cli` 重启未实际执行。
- **`stream` 本地流代理未实测**：按要求只验证 `/redirect` 302 与 3667 中转，未拉取流代理（避免大流量），`stream` 端点的 Range/HEAD 透传仅做静态代码检查。
- **STRM 增量同步只覆盖“0 变更”路径**：未做全量/大批量重建；新增/修改/删除文件的真机联动路径依赖旧测试与 static 核对，建议后续用独立测试配对（非主媒体库）验证。
- **未重启服务、未验证停机/启动平滑性**（保持真机持续运行）：仅检查了当前进程中无 Traceback/ERROR 与初始化日志；Python 版 stop/start 的耗时、信号清理、socket 处理待后续计划验证。
- **未重复跑 pytest**：本轮沿用 `p115-python-vue-result.md` 记录的 72 条用例结果，未在本次会话重跑；修复上述问题后应补跑并新增回归用例。
- **旧版 Node 对照**：除代码对比外，未在同机同时运行 Node 版抓取长期 CPU/内存对照数据（换装已完成），因此 CPU 回归结论基于 Python 版实测与代码根因分析。

### 建议下一步（按优先级）

1. **立即**：上真机前先修复 P0-1（线程/轮询）与 P0-2（热更清单/护栏）；至少在 main 清单变为 Python 版前保持热更入口不可用。P1-1 访问日志去敏可同时做（改 `cmd/main` 一行参数即可，风险极低）。
2. **随后**：补 P2-1 日志轮转、P2-2 `log_tail` 参数适配、P2-3 扫描互斥、P2-4 监听重开/停机清理、P2-5 签到 source 规范化；每项配本机 pytest 与 1 次真机只读复测。
3. **上线验证清单**：重启应用一次（记录停机时间）确认日志无 Traceback、socket 正常、watcher/删除/影子账本恢复；在不动主媒体库的前提下，用独立测试目录验证 STRM 增量新增/删除、单目录监听事件、302 中转与 stream 代理；观察 24 小时 CPU/内存/线程数与 `app.log` 轮转。
4. **告警与观测**：建议在 `watcher_status` 或运行日志里补充 `/proc` 观测指标（线程数、RSS、tick 耗时）以便发现同类退化；`strm_delete_status.watching` 的 `ok` 变化应进入日志告警（配合 P2-4）。

## 六、修复记录（已完成）

> 修复日期：2026-12-19；分支：`test/python-vue`（未改 `apps/teaching`、未改 main、未提交/未推送/未连 NAS）。
> 测试命令（apps/p115assistant 下）：
> `RT="$PWD/fnos/app/server/runtime"; LD_LIBRARY_PATH="$RT/lib" PYTHONPATH="$RT/lib/python3.12:$RT/site-packages:$HOME/.local/lib/python3.12/site-packages" /usr/bin/python3.12 -m pytest -q tests/python`
> 结果：**90 passed**（原有 72 条 + 新增 18 条回归用例 `tests/python/test_regression_fixes.py`）。

| 项目 | 改动内容 | 对应测试 |
|---|---|---|
| P0-1 监听线程爆炸 | `server_strmdelete.py`：删除每目录一个线程的 `_DirPollWatcher`，新增 `_SharedDirPoller` 共享单轮询线程（`strm-watch-poller`，周期 1s，维护 dir→snapshot，每批 64 目录 `sleep(0)` 让出 GIL），`_openWatcher` 返回 `_DirWatchHandle` 注册句柄，`close()` 仅注销；沿用 `_dispatch_watch_event` → 300ms 防抖 → `_handleSettledPath`。61 个目录仅 1 个轮询线程。 | `SharedDirPollerTests.test_single_poller_thread_for_many_dirs`、`test_shared_poller_dispatches_change` |
| P0-2 热更清单护栏 | `hotfix.py`：新增 `validateManifestLayout`/`MANIFEST_SCHEMA`/`MANIFEST_LAYOUT`，`fetchManifest` 拒绝 Node 版清单（`server/` 仅允许 `.py`、必须含 `server/main.py`，`www/` 仅允许静态资源后缀白名单）；`checkHotfix`/`applyHotfix` 读取本地 `VERSION`/`server/version.py`/`version.py`，仅当 `manifest.version > 当前版本` 才视为可更新（低于/相同返回 `has_update=false` 与提示）；`hotfixLastOk` 改为携带 URL/版本/schema 指纹，指纹不匹配不返回陈旧结果；`restartApp` 增加 `/usr/trim/bin/appcenter-cli` 候选。本轮未调用真实检查/应用。 | `HotfixGuardTests.test_node_manifest_rejected`、`test_python_manifest_passes_and_raw_rel`、`test_check_hotfix_rejects_same_or_lower_version`、`test_check_hotfix_higher_version_detects_changes`、`test_hotfix_cache_fingerprint_guards_stale`、`test_restart_app_detects_trim_bin_candidate` |
| P1-1 访问日志脱敏 | `fnos/cmd/main`：uvicorn 启动参数增加 `--no-access-log`（保留业务日志与 uvicorn 错误日志），不再把 `/redirect?...sign=`、`/action/link?pickcode=` 写入 `app.log`。 | `AccessLogAndRotationTests.test_cmd_main_disables_access_log` |
| P2-1 日志轮转与时间戳 | 新增 `server/log_rotate.py`；`cmd/main` 导出 `P115_APP_LOG`；`main.py` lifespan 设置 `TimestampStream` 统一 `print`/uvicorn 日志为 ISO 本地时间戳，并启动每 60s 检查任务，超过 5MB 时 `app.log → app.log.1`（覆盖旧 `.1`，只保留 2 个文件），flush 后 `dup2` 重定向 fd 1/2 到新文件。 | `AccessLogAndRotationTests.test_rotate_keeps_app_log_and_backup`、`test_timestamp_stream_and_settings` |
| P2-2 `log_tail` 参数 | `server_misc.py`：`logTail` 开头兼容字典入参（`limit`/`offset` 从查询字典提取），同时保留位置/关键字调用兼容。 | `LogTailParamTests.test_log_tail_dict_and_positional`、`test_log_tail_http_query_params` |
| P2-3 FileWatcher 防重入 | `server_watchers.py`：增加 `_tickBusy` 互斥；`start()` 改为 `_scheduleNext(0)` 链式 `setTimeout` 调度（本轮完成后才排下一轮），`_tick` 重入直接返回，`stop` 清除定时器。 | `FileWatcherGuardTests.test_tick_not_reentrant`、`test_stop_clears_chained_timer` |
| P2-4 监听失败重开与停机清理 | `server_strmdelete.py`：轮询失败标记 `ok=false/watcher=None` 并保留目录项，错误日志 60s 节流；`syncWatchTargets` 对 `ok!=True` 或 `watcher is None` 的目录先关闭再自动 `_openWatcher`；`main.py` 新增 `_shutdown_components(api)`，lifespan 退出时停止 `_strmDeleteWatcher`、`FileWatcher` 并清除 `_watchRetryTimer`。 | `WatcherReopenAndShutdownTests.test_failed_dir_reopened_by_sync`、`test_shutdown_cleanup_stops_watchers_and_timer` |
| P2-5 签到 source 规范化 | `server_manage.py`：`checkinNow` 开头将非字符串/非 `auto`/`manual` 的 `source` 规范为 `manual`，POST `{}` 重新走 `enabled/checkin_enabled` 开关校验，`_markCheckinSuccess` 记录 `manual`。 | `CheckinSourceTests.test_dict_source_respects_switch_and_marks_manual` |

- 构建与清单：已重新生成 `runtime-manifest.json`（`python3 scripts/gen_runtime_manifest.py --app p115assistant 2.1.0`），`--check` 通过，`./scripts/update.sh p115assistant` 构建成功。
- 约束遵守：74 个 action 契约/数据类型/接口信封未变；未修改 `apps/teaching` 与 `main` 分支；未 git commit/push；未连接 NAS。
