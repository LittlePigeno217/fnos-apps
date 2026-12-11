# 115 网盘助手 · 交接文档

> 写于 2026-12-03 傍晚。给下一个会话的主持人看。
> **读这份就能接上，不用翻前面的对话。**

---

## 一、这是什么项目、现在什么状态

### 是什么

一个跑在 **fnOS（飞牛 NAS）** 上的网盘助手应用，名字叫 **p115assistant**。

主要功能：把 115 网盘的目录结构镜像成本地 `.strm` 文件（一种给播放器看的"快捷方式"），这样 Jellyfin/Emby 之类的媒体服务器就能扫到网盘里的片子。

### 装在哪

```
应用目录：/vol1/@appcenter/p115assistant/
   ├── app.sock          ← 应用和外界通信的 socket
   ├── server/           ← 后端代码（server.js / client.js / limiter.js / store.js / main.js / intent-ledger.js）
   ├── ui/index.html     ← 界面（单文件，5000 多行）
   ├── www/index.html    ← 部署到应用的界面（就是 ui/index.html 那份）
   └── config/

数据目录：/vol1/@appdata/p115assistant/
   ├── p115assistant_config.json         ← 配置
   ├── p115assistant_strm_records.json   ← 账本（记录哪些 .strm 生成过）
   ├── strm_delete_intents.json          ← 删除意图台账
   ├── p115assistant_upload_records.json ← 上传记录
   ├── run-log.ndjson                    ← 结构化日志（json 一行一条）
   ├── app.log                           ← stdout 日志（含 timing 行）
   └── patches/                          ← 版本记录 + 备份
```

### 现在的状态

| 项 | 值 |
|---|---|
| **版本** | **1.6.14** |
| **server.js 哈希** | `89480b66daac8d4e48b06d5f14f934a44a0bca74050a2dc660b318a0572f56b0` / **316857 字节** |
| **limiter.js 哈希** | `baeeeae545b3756ea592e43089d30a1d1815b9e5d23ba6f9ff66aa01650597e8` / 5820 字节 |
| **www/index.html 哈希** | `216c221e5663a296b77fac54a89fd48c18318501e3f4f4458ebd1f97b53658a0` / 216919 字节 |
| 进程 pid | 每次重启变，用 `pgrep -f "node.*p115assistant/server/main.js"` 查 |
| `records` / `strmcount` | **3142 / 3142**（一致） |
| `intents` | **0** |

### 怎么启停服务

**这个应用没有启动脚本，是用 fnOS 的 `appcenter-cli` 拉起来的。**

**停**：

```bash
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant
```

**启**：

```bash
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c "/usr/trim/bin/appcenter-cli start p115assistant"
```

**重启（一次搞定）**：

```bash
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c "/usr/trim/bin/appcenter-cli stop p115assistant; sleep 2; /usr/trim/bin/appcenter-cli start p115assistant"
```

### 怎么调接口

**走 unix socket，不用 http 端口**：

```bash
curl -s --unix-socket /vol1/@appcenter/p115assistant/app.sock \
  'http://localhost/api/get_config' -H 'X-Trim-Userid: ops-cli' | jq
```

**常用的几个接口**：

| 接口 | 用途 |
|---|---|
| `GET /api/get_config` | 读配置（含 `function_version`、映射、开关） |
| `GET /api/strm_job` | 读同步任务状态 |
| `POST /api/strm_sync` `{}` | 触发全量同步 |
| `GET /api/strm_delete_status` | 读删除意图台账 |
| `GET /api/upload_status` | 读上传队列 |

**有个现成的工具脚本** `/vol1/p115-test-evidence/p8lib.sh`，里面封装了 `get` / `post` / `rcount` / `icount` / `strmcount` 等函数，**用它比手写 curl 快**：

```bash
. /vol1/p115-test-evidence/p8lib.sh
get get_config | jq -r .data.function_version
```

---

## 二、版本演进史

| 版本 | 改了什么 | 为什么 | 上线了吗 |
|---|---|---|---|
| **1.6.3** | 反向删除（本地删了 → 云端进回收站） | 用户手动删 `.strm` 时希望云端也删 | ✅ |
| **1.6.4** | 删除意图台账 + `dismiss` / `confirm` | 删之前先记账，防误删 | ✅ |
| **1.6.5** | 清理前的三道安全阀（失败跳过 / 比例阈值 / 变异系数） | 一次删太多是灾难 | ✅ |
| **1.6.6** | 浏览缓存 `_browseCache` + 上传流程重构 | 减少 `getDirList` 调用 | ✅ |
| **1.6.7** | 熔断（`guard_degraded`） | 连续失败时停止 | ✅ |
| **1.6.8** | 清理安全阀细化 + 侧车匹配 | 减少误删侧车 | ✅ |
| **1.6.9** | `strm_cleanup_sidecars` 开关（默认关）+ 删媒体时连带删同名侧车 | 用户要求"删干净" | ✅ |
| **1.6.10** | 目录空了才删固定名（`poster.jpg` / `fanart.jpg` 等）+ 递归判定 | 1.6.9 只删"媒体自己的侧车"，目录级固定名没处理 | ✅ |
| **1.6.11** | 配置解密失败不再毁数据（`store.js`）| 解密失败会导致配置被重加密，不可逆 | **❌ 跳过没部署**（后续合并进 1.6.12） |
| **1.6.12** | 配置不再恶化（#16）+ 删映射不留孤儿记录（#17）+ 过期待确认记录转终态（#18） | 三个已知缺陷 | ✅ |
| **1.6.13** | 分段计时（`[STRM][timing]` 日志） | 找到同步慢在哪 | ✅ |
| **1.6.14** | 计时明细拆解（"其他"那 3 分钟到底是谁） | 继续挖 | ✅ **当前版本** |
| **1.6.15** | `limiter.js` 加按通道等待统计 | 想看排队占了多久 | ❌ **已回滚**（会引发同步全 0） |

### 1.6.15 为什么回滚

**现象**：升级后同步 `skipped=0`、`state=done`、`timing` 一行不打。

**但**：回滚到 1.6.14 之后**问题依然存在** —— 说明**不是 1.6.15 引入的**，是 **115 风控触发了既有缺陷**。

**这个既有缺陷就是下面第三块要讲的 P0。**

---

## 三、当前在修的 P0（最重要）

### 现象

**115 风控（访问上限）触发时，同步会"假装成功"。**

具体表现：

```
STTM 同步完成：新增 0，更新 0，删除 0，跳过 0，错误 0     ← 全是 0
state = "done"                                            ← 说"完成"了
timing 两行：没有                                          ← 计时一行不打
```

**但实际**：`dirsScanned` 只有 700 多（正常 900+），**写循环一个文件都没处理**。

**用户看到的是"同步成功"，实际什么都没做。**

### 根因（已经查清）

**115 返回访问上限 → `getDirList` 抛 `U115AccessLimitError` → 一路向上抛 → 跳过收尾流程。**

具体链路：

```
client.js:588  if (this._isAccessLimitMessage(message)) throw new U115AccessLimitError(message);
     ↓
_runStrmMapping 的 catch：
     if (err instanceof U115IncompleteListingError) { ... return this._strmTimingDone(...) }
     throw err;                                    ← U115AccessLimitError 走这里，跳过了 _strmTimingDone
     ↓
_strmExecuteJob 的 catch：
     if (err instanceof U115AccessLimitError) {
       riskMessage = err.message;
       this._riskPause(err.message);
       break;                                       ← totals 保持全 0
     }
     ↓
job.state = cancelled ? "cancelled" : "done";       ← 标成 done
```

**三处问题**：

1. **`_runStrmMapping` 抛异常时没调计时** → timing 缺失，故障被掩盖
2. **`state` 标成 `done`** → 用户以为成功了
3. **`_uploadWorker.cancelled()` 被 STRM 同步引用**（3 处）→ 上传被风控取消时，同步也被连坐

### 第 3 条已实测验证

用 `task_cancel{kind:"upload"}` 在同步跑到一半时触发：

```
task_cancel 路径：dirsScanned=62、skipped=0、state=done、timing 输出了（2 行）
风控路径：        dirsScanned=798、skipped=0、state=done、timing 完全没输出
```

**两条路径都静默失败，但机理不同**：
- `task_cancel` → `_uploadWorker.cancelled()` 返回 true → 循环 `break` → 正常走完 → 计时会打
- 风控 → 抛 `U115AccessLimitError` → 跳过收尾 → 计时缺失

**所以两条都要修。**

### 要改的地方（附行号，基于 1.6.14 的 `server.js`）

#### 改动 1：`_runStrmMapping` 的 catch 加 `U115AccessLimitError` 分支

**位置**：`server.js:5135` 附近（`} catch (err) {` 那块）

```js
} catch (err) {
  if (err instanceof U115IncompleteListingError) {
    ...
    return this._strmTimingDone(mapping, timing, counts);
  }
  // ↓↓↓ 新增这一段
  if (err instanceof U115AccessLimitError) {
    const scanned = timing ? Number(timing.scanN) || 0 : 0;
    this.recordLog(
      `STRM 同步：映射 ${mapping.name} 遭遇 115 访问上限，本轮中断（已扫描 ${scanned} 个目录，未删除任何文件）`,
      "WARN", "STRM"
    );
    counts.risk_interrupted = 1;
    return this._strmTimingDone(mapping, timing, counts);   // ← 关键：计时必须输出
  }
  throw err;
}
```

#### 改动 2：`_strmExecuteJob` 里加一行（**这是上次失败漏掉的那一步**）

**位置**：`server.js:4883` 附近，`const result = await this._runStrmMapping(...)` 之后

```js
const result = await this._runStrmMapping(...);
+ if (result && result.risk_interrupted) job.riskInterrupted = true;   // ← 必须加
for (const key of STRM_COUNT_KEYS) {
  totals[key] += Number(result[key] || 0);
  ...
}
```

**为什么必须加**：改动 1 让 `_runStrmMapping` **不再抛异常而是正常返回**，所以 `_strmExecuteJob` 的 `catch (err)` 分支**永远不执行**，那里面的 `job.riskInterrupted = true` 成了**死代码**。

**改动 3：`_strmExecuteJob` 的 catch 标记 + `state` 改 `risk_paused`**

**位置**：`server.js:4891` 和 `4905`

```js
} catch (err) {
  if (err instanceof U115AccessLimitError) {
    riskMessage = err.message;
+   job.riskInterrupted = true;          // 兜底（改动 2 已覆盖主路径）
    this._riskPause(err.message);
    break;
  }
  ...
}

job.phase = "finalize";
const cancelled = this._strmCancelled();
-job.state = cancelled ? "cancelled" : "done";
-job.message = cancelled ? "STRM 生成已取消" : riskMessage;
+job.state = cancelled ? "cancelled" : (job.riskInterrupted ? "risk_paused" : "done");
+job.message = cancelled
+  ? "STRM 生成已取消"
+  : (job.riskInterrupted
+    ? `因 115 访问上限中断：已扫描 ${Number(job.dirsScanned) || 0} 个目录后停止，本轮未完成（未删除任何文件）`
+    : riskMessage);
```

#### 改动 4：删 3 处 `|| this._uploadWorker.cancelled()`

**位置**：`server.js:5072`（扫描）、`5246`（写）、`5276`（清理）

```diff
- if (this._strmCancelled() || this._uploadWorker.cancelled()) break;
+ if (this._strmCancelled()) break;
```

**注意**：`4029` 和 `4145` 那两处 `_uploadWorker.cancelled()` **不要动** —— 那是上传自己的循环，本来就该检查。

#### 改动 5（UI）：`ui/index.html` 三处

```diff
--- 行 4783
- function strmJobTerminal(state){ return state === "done" || state === "error" || state === "cancelled"; }
+ function strmJobTerminal(state){ return state === "done" || state === "error" || state === "cancelled" || state === "risk_paused"; }

--- 行 4793（strmJobSummary 里，cancelled 判断之后）
+ if (job.state === "risk_paused") return `因 115 访问上限中断：已扫描 ${Number(job.dirsScanned) || 0} 个目录后停止，本轮未完成`;

--- 行 4807（renderStrmJob 的 label 分支）
+ } else if (job && job.state === "risk_paused"){
+   label = `因 115 访问上限中断（已扫描 ${Number(job.dirsScanned) || 0} 个目录）`;
```

**为什么 UI 也要改**：`strmJobTerminal` 不认识 `risk_paused` 的话，前端会**一直轮询不停**，而且卡片会显示"生成完成：新增 0 / 更新 0 / 删除 0 / 跳过 0"——**又骗人一次**。

### 为什么上一版失败了（重要教训）

**上一版把改动 1 和改动 3 都做了，但漏了改动 2。**

结果：

- 改动 1 让异常在 `_runStrmMapping` 内部被捕获、返回
- 改动 3 的 `job.riskInterrupted = true` 在 `catch` 里，**但 catch 永远不触发**
- **两处都改了，但没接上线**

**部署后实测：`dirsScanned=5`（钩子生效），`state=done`、`riskInterrupted=null`。**

**这个缺陷只看代码发现不了**，两处单独看都对。

---

## 四、待办清单

按优先级排。

### P0（同步静默失败，必须先修）

**#26 / #27 / #28 三合一**，就是上面第三块那五个改动。

| 项 | 内容 |
|---|---|
| **改什么** | `server.js` 四处 + `ui/index.html` 三处（见上） |
| **收益** | 风控时用户能看到"因 115 访问上限中断"，而不是被"生成完成 0/0/0"骗 |
| **风险** | 中（改 5 处 + UI 3 处，但都是小改动） |
| **要不要停机** | **要**，改完重启 |

**验证方法**：

由于没法注入环境变量（`appcenter-cli start` 不接受 `-e`），风控也不可控触发，**建议用下面两种之一**：

**A. 加临时钩子（最简单，但要在 10 分钟内撤掉）**

在 `_runStrmMapping` 的 `while (stack.length) {` 循环里（`5078` 附近）加：

```js
      if (timing && timing.scanN >= 5) {
        throw new U115AccessLimitError("测试注入：模拟 115 访问上限");
      }
```

**注意**：这会让**任何同步都失败**，窗口必须极短。验完立刻删。

**B. 写单测**（不碰 NAS，但验不到端到端）

mock 一个会抛 `U115AccessLimitError` 的 client，调 `_runStrmMapping`，断言：
- 返回的 `counts.risk_interrupted === 1`
- `_strmTimingDone` 被调用

**但验不到 `_strmExecuteJob` 里 `job.state` 的赋值** —— 而**上次恰恰就是这一步漏了**。

**所以我推荐 A**，并且**部署前先在 `_strmExecuteJob` 里加一行 `console.log('[TEST] result.risk_interrupted=', result && result.risk_interrupted)`**，确认链路通了再部署。**这是上次失败换来的教训。**

### P1（已经改好但没上线）

**界面换色 1.7.0**

- 文件：`ui/index.html`
- 哈希：`35f50992…` / 218910（**注意：这个文件现在被回滚成 `216c221e…` 了，改动丢失，需要重新做**）
- 内容：底色统一、链接深蓝（`#0958D9`，6.16:1）、按钮三态（默认 `#0958D9` / 悬停 `#1268E8` / 按下 `#0847B0`）、占位符 `#767676`（4.54:1）、日志面板 AntD 风格
- **对比度全部达标**（23 处按实际用色实测）
- 收益：可读性
- 风险：低
- 停机：要

**注意**：这个改动在 `git checkout` 时丢了。**要重新做一遍**（改动清单在上面第三块的"改动 5"附近，但那是 1.7.1 的 UI 改动；1.7.0 的换色改动更多，需要重新查）。

### P2（有方案没执行）

**测试库迁移**

- 方案：`generated/115pan-test-library-plan.md`
- 目标：把测试文件从生产树里移出去
- **现状代价很小**（每次同步多扫 1 个目录 = 600ms），**唯一困扰是网页端碍眼**
- 收益：低
- 风险：**中**（要动 `records` 和 `intents`，会搅乱基线）
- 停机：要
- **建议：等 P0 修完、稳定一段时间再说**

### P3（已知缺陷，不急）

**#16 配置解密失败会重加密**
- 已在 1.6.12 修（`store.js` 里"解密失败保留原密文"）
- 但**验证过"路径已就位"，没验证过"真的坏了会怎样"**（因为现场凭证是好的）

**#17 删映射不清 `records`（留孤儿）**
- 已在 1.6.12 修（扫描时跳过已删映射）
- 已实测：删映射后 40 秒零意图

**#18 过期待确认记录不淘汰**
- 已在 1.6.12 修（转 `absent` 终态）
- 已实测：降级后路径仍被拦重建

**#24 `upload_records` 里有 17 条历史测试遗留的孤儿键**
- `p115-sidecar-TEST-151518` × 8、`p115-verify-*` × 8、`data/p115verify-ossfix` × 1
- 指向的本地路径都不存在了
- **清理时漏掉的**（当时不在批准清单里）
- 下次清理可以一并处理

**#29 `git checkout` 会把 1.6.14 冲刷掉**
- 工作区的 `server.js` **只存在于文件系统，没提交过**
- 任何 `git checkout` / `git restore` / `git stash` 都会把它恢复到仓库 HEAD（1.6.12）
- **这次回滚就踩了**：`git checkout` 把 `server.js` 变成 `be76d4fd…`（1.6.12），后来从 NAS 重新拉的
- **建议：稳定后把当前版本提交一次，或者打个 tag**

---

## 五、几个必须知道的坑

**每一条都是踩出来的，别再踩第二次。**

### 1. `_browseCache` 无 TTL，浏览接口会返回旧数据

上传完文件后立刻调 `disk_list`，**看不到新文件**。要等缓存刷新，或者调一次会刷新的接口（比如 `disk_mkdir`）。

**这次踩过 5 次**（`_p8src`、`p9sub` 取 cid、`_flush_probe`、`p166probe`、`p169csrc`）。

### 2. 删映射不清 `records`，留孤儿

`delete_strm_mapping` **只删映射，不动账本**。删完后 `records` 里那些键还在，成为孤儿。

1.6.12 修的是"扫描时跳过已删除映射"，**不是"删除时清账本"**。所以孤儿仍在，只是不再被推导成意图。

**清理要单独做**（停机改账本）。

### 3. `upload_once` 只能传目录，不能传单文件

想传单个文件，必须把它放进一个目录，然后传目录。

### 4. `upload_delete_source` 是全局开关，开了就删本地源

**这个开关一开，上传成功后会把本地源文件删掉。** 默认关，**永远别在生产上开**。

### 5. `saveUploadMapping` 少传字段会用 `process.cwd()` 兜底

改上传映射时**必须传全所有字段**（`id` / `source` / `target_cid` / `target_path` / `enabled`），漏了就会用一个莫名其妙的默认值。

### 6. `git checkout` 会冲刷未提交的工作区文件

**当前版本（1.6.14）只存在于工作区，没提交过。** 任何 `git checkout` / `git restore` / `git stash` 都会把它变成 1.6.12。

**这次回滚就踩了。**

### 7. 删本地上传源目录前必须等上传队列空闲

`upload_status` 的 `active` 必须是 `false`、`pending` 必须是 `0`。

**否则**：watcher 可能已经扫描到文件、排进队列 → 删目录后上传失败（ENOENT），或者部分成功导致云端残留。

**这次踩过**：删 `link/测试触发链/_p8src` 后 5 秒，日志出现 `ENOENT: stat '_p8src/p8-del.nfo'`，云端残留了一个不完整的 `_p8src` 目录。

### 8. 风控期间跑同步会"假装成功"

见第三块。**看到 `skipped=0` + `state=done` + 没有 timing 行，就是风控了。**

**判断方法**：`grep '风控' run-log.ndjson | tail -5`，看有没有"已达到当前访问上限"。

### 9. `appcenter-cli start` 不接受环境变量

`--help` 没有 `-e` / `--env` 参数，`$A` 下也没有启动脚本。

**想给进程注入环境变量，没门。** 只能用配置文件或者 `strm_sync` 参数。

---

## 六、验证方法论（这次的教训）

### 核心那条

> **同一个异常在两层都有处理逻辑时，上层"吃掉"异常会让下层的兜底变成死代码。**
>
> **这类缺陷单测和代码审阅都很难抓到，必须端到端跑一次。**

**具体到这次**：

- `_runStrmMapping` 捕获 `U115AccessLimitError` 后返回（不抛）
- `_strmExecuteJob` 的 `catch` 里等着接这个异常
- **但异常永远不会到 throw** → catch 永远不执行 → 里面的 `job.riskInterrupted = true` 是死代码

**两处单独看都对，合起来是废的。**

### 由此推出的操作纪律

**1. 部署前先在关键节点打日志，确认链路通**

比如这次，如果在 `_strmExecuteJob` 里加一句：

```js
console.log('[TEST] result.risk_interrupted=', result && result.risk_interrupted);
```

部署后日志里看到 `[TEST] result.risk_interrupted= 1`，就知道链路通了。**没打这一行，就直接部署，结果失败。**

**2. 分工修改时，要明确"谁负责接到谁"**

改两处相关代码时，**明确写出"A 的返回值会被 B 读"**，而不是各改各的。

**3. 验证要分两条路径**

这次两条路径（`task_cancel` vs 风控）表现不同，**如果只验一条，会漏掉另一条**。

**判断依据**：`timing` 有没有输出。

---

## 七、还没做的事

### 1. 界面换色（1.7.0）

**改好了，但没上线，而且改动在回滚时丢了。**

原始改动清单在 `ui/index.html`：
- `--bg` 和 `--sidebar` 统一成 `#F2F2F2`
- `a { color: var(--accent-text) }`（`#0958D9`，6.16:1）
- `.btn.primary` 三态：默认 `--accent-deep`（`#0958D9`）/ 悬停 `--accent-strong`（`#1268E8`）/ 按下 `--accent-active`（`#0847B0`）
- `--placeholder: #767676`（4.54:1）
- 日志面板 `--term-bg: #FAFAFA` + `--log-head: #F5F5F5`
- `var(--accent-strong)` 用于文字的 8 处全改成 `var(--accent-text)`

**当时哈希是 `35f50992…` / 218910。**

**现在 `ui/index.html` 是 `216c221e…` / 216919（原始版），改动丢了。**

### 2. 测试库迁移

**方案在 `generated/115pan-test-library-plan.md`，没执行。**

主要结论：
- 云端 `媒体库/测试库`（与 `已整理` 平级）
- 本地 `_test_strm` / `_test_src`（**必须在 `Strm` 和 `link` 树外**）
- **顺序是"先云端，后本地"**（反过来 watcher 会以为是用户删除）
- 风险：中（要动账本）

### 3. 三个已知代码缺陷

**都已修（1.6.12），但可能需要复核**：

- **#16** 配置解密失败会重加密 → 已修（`store.js` 保留原密文）
- **#17** 删映射留孤儿 → 已修（扫描时跳过已删映射）
- **#18** 待确认记录不淘汰 → 已修（转 `absent` 终态）

**另外还有 #24（17 条孤儿键）和 #29（未提交的工作区）** 是**待处理**。

### 4. 同步耗时优化

**1.6.14 实测一轮全量同步 = 15 分 24 秒**，构成：

```
扫描         8m49s   57%   ← 876 次 getDirList，604ms/次
其他未归类   3m30s   23%   ← 拆不出来，可能是刮削网络等待
侧车下载     3m0s    19%   ← 183 次，986ms/次（1 QPS 硬地板）
写           1.0s    0.1%
清理/stat/账本 ≈1s   0.1%
```

**优化方向**：
- 扫描占 57%，导出整树能省（但导出不含 pickcode，仍需 `getDirList`，**收益未知**）
- 侧车下载 3 分钟是 1 QPS 硬地板，省不了
- 那 3m30s 未归类还没查清

**导出整树的可行性探针已经跑过**（`generated/115pan-safety-valve-and-export.md` B 节），结论：
- cookie 可用（228 字节，4 个字段，`state:true`）
- `export_dir` 跑通，任务 1 秒完成，产物 592 字节 UTF-16LE
- **但产物只有路径+文件名，没有 pickcode**
- **所以能不能省扫描，取决于"生成 .strm 时 pickcode 从哪来"** —— **这个问题还没查**

---

## 八、给新会话的建议

### 1. 一次只做一件事

**这次最大的教训**：一口气改三处 + 部署 + 验证 + 删钩子，**链条太长，中途丢了上下文就接不上了**。

**正确做法**：
- 改一处
- 验证一处
- 再改下一处

### 2. 每件事做完先验证再动下一件

**别**："我先把这些都改好，再一起跑" —— 出问题时不知道是哪一处。

### 3. 部署前先确认"字段能落下去"

**不是"代码看起来对"，是"真的能读出来"。**

具体做法：在关键节点打日志，部署后**先看日志确认链路通**，再跑完整验证。

### 4. 时间窗口要短

**任何"临时让对方失败"的改动（钩子、开关），窗口必须在 10 分钟内。**

**超时就回滚，不要拖。**

### 5. 每个操作前后都要有基线数字

```
改之前：records=X strmcount=Y intents=Z fv=V
改之后：records=X' strmcount=Y' intents=Z' fv=V'
```

**没有基线，出了问题不知道是不是自己搞的。**

### 6. 建议的第一步

**先修 P0（第三块那五个改动），用临时钩子验证，10 分钟内撤掉。**

**修完后**：
- 跑一次正常同步确认没坏
- 把 `server.js` / `limiter.js` / `ui/index.html` 的哈希记进 `current.json` 和 manifest
- **把工作区提交一次**（#29）

**然后才考虑界面换色和测试库迁移。**

---

## 附：常用命令速查

```bash
# 装环境
. /vol1/p115-test-evidence/p8lib.sh

# 看版本
get get_config | jq -r .data.function_version

# 看同步状态
get strm_job | jq -c '.data.job | {state,dirsScanned,skipped,errors}'

# 触发同步
post strm_sync '{}'

# 看账本
echo "records=$(rcount) strmcount=$(strmcount) intents=$(icount)"

# 看风控
grep '风控' /vol1/@appdata/p115assistant/run-log.ndjson | tail -5

# 看计时
grep '\[STRM\]\[timing\]' /vol1/@appdata/p115assistant/run-log.ndjson | tail -2 | jq -r .x

# 看进程
pgrep -f "node.*p115assistant/server/main.js"

# 看文件哈希
sha256sum /vol1/@appcenter/p115assistant/server/server.js
```
