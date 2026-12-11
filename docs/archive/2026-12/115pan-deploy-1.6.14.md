# 115 网盘助手 1.6.14 部署单（拆开"其他"那 3m13s · 仍是纯观测）

> **只改一个文件**：`server/server.js`（10 hunk `+90/−1`）。`store.js` / `main.js` / `intent-ledger.js` / UI **一律不动**，**0 个新配置键**。
> 沿用 1.6.13 的开关 `strm_timing`（默认开）：关掉时**连明细计数器一起停**，零输出零开销。
>
> 交付物：`generated/115pan-fix-1.6.14.patch`（正/反向已验证）、`generated/115pan-1.6.14-checksums.txt`、`tests/timing-1613.test.js`（扩到 9 条）。

---

## 0. 这一版做了什么

1.6.13 只分到"其他 3m13s"就停了。这一版把"其他"继续拆成 **6 项明细**，并且在**发生处**计数（不是靠调用栈），因此能抓到来自**别的对象/定时器**的阻塞工作。

| 明细项 | 计量对象 | 代码位置 |
| --- | --- | --- |
| **账本读** | `store.getStrmRecords()`（`records.json` parse） | `_getStrmRecords()` |
| **账本写** | `store.saveStrmRecords()`（stringify + 落盘） | `_saveStrmRecords()` |
| **快照读** | `strm_watch_snapshot.json` parse | `StrmDeleteWatcher._ensureSnapshot()` |
| **快照写** | 快照 stringify + 落盘 | `StrmDeleteWatcher._saveSnapshot()` |
| **侧车匹配** | `mediaBaseByDir` 构建 + `isScrapeSidecar` 过滤 | `_runStrmMapping` 内那一块 |
| **日志** | `run-log.ndjson` 每行 append | `_persistLog()` |
| **内容解析** | 读 `.strm` 后 `new URL(...)` 取 pickcode/expires | `_strmContentFresh()` |

**为什么要在"发生处"计数**：快照读写和日志落盘经常发生在 `_strmDeleteWatcher` 的 tick 里，**同步阻塞事件循环**，直接抬高整轮同步的墙钟时间，但它们不在任何一段的调用栈里。所以用全局计数器（`PERF`）+ 映射开始/结束取差值。

**归属说明（避免重复计）**：

- `内容解析` **⊂ 写段**（读文件在写段里，解析紧随其后）→ 只作定位，**不参与求差**；
- `日志` 可能与其它段重叠（各段里都会 `recordLog`）→ 同样只作定位，**不参与求差**；
- 新增 `其他未归类 = 总计 − 五段 − (账本读+写) − (快照读+写) − 侧车匹配`。

输出变成**两行**：

```
[STRM][timing] 映射 主库 | 总计 14m01s | 扫描 7m50s/840次/560ms | 写 711ms/3092个/0ms |
              侧车stat 658ms/5420次/0ms | 侧车下载 2m56s/178次/989ms | 清理 307ms/1轮/307ms | 其他 3m13s
[STRM][timing] 明细 映射 主库 | 账本读 1.2s/4次 | 账本写 900ms/2次 | 快照读 0ms/0次 |
              快照写 5.1s/38次 | 侧车匹配 120ms/1次 | 日志 340ms/1200次 | 内容解析 210ms/3092次(⊂写) | 其他未归类 1m20s
```

**开销**：只在粗粒度操作上各加 2 次 `Date.now()`（一轮约几十到一两千次），另加 7 个整型累加 → **< 5 ms**，可忽略。

---

## 1. 文件清单与门禁

| # | 相对路径 | 期望 sha256 | 期望 size |
| --- | --- | --- | --- |
| 1 | `server/server.js` | `89480b66daac8d4e48b06d5f14f934a44a0bca74050a2dc660b318a0572f56b0` | `316857` |

**门禁**：

| 现场实际 | `server.js` 期望值 |
| --- | --- |
| 已升 **1.6.13** | `841efe5b7f2d1f261563ca4b5cb5b4b81e5ba365b6f1226bdcc20b91ee9c9f0a` / `312326` |
| 还停 **1.6.12** | `be76d4fd49c5ec6722e82cbf84322e373ddd6fefdbeeba9449fe90d15bd75435` / `308443` |

> 若还是 1.6.12 → 先按 `115pan-deploy-1.6.13.md` 上 1.6.13（它只改 server.js + store.js），再上本版；两版都只动这两类文件，不会互相干扰。
> `store.js` 本版**不动**：应为 `07e041eefe4d888d37992878639bb7fef5c3879cae9dbcca7951ed4ae527aad8` / `18884`（1.6.13 的版本）。

### 1.1 助手

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.14
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
```

---

## 2. 前置校验

```bash
CK=/path/to/115pan-1.6.14-checksums.txt

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js" | tee "$EVID/pre-sha.txt"
#   对照 §1 门禁表；store.js 应为 07e041ee… / 18884

cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -vE '^server/server\.js' | grep -v ': OK$'
#   期望：无输出

get get_config | jq '{function_version, strm_timing}'    # 期望 1.6.13 / true
get strm_job | jq -c '.data.job | {state}'                # 期望：空闲
```

---

## 3. 备份 + 投递 + 校验

```bash
TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-1614-$TS"; mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js" "$BAK/server/server.js"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/server/server.js" | tee "$BAK/SOURCE.sha256"
echo "$BAK" | tee /tmp/115-bak-1614.txt

cp -a /path/to/server.js "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"
chmod 744 "$APP_DIR/server/server.js"
node --check "$APP_DIR/server/server.js" && echo "SYNTAX-OK"

sha256sum "$APP_DIR/server/server.js"          # 期望 89480b66… / 316857
cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -c ': OK$'    # 期望 16
```

---

## 4. 重启

```bash
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli stop p115assistant; sleep 2; /usr/trim/bin/appcenter-cli start p115assistant'

sleep 60
sha256sum "$APP_DIR/server/server.js"      # 期望仍是 89480b66…

cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.6.14", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["server/server.js"], "source": "manual-install" }
EOF

get get_config | jq -r '.data.function_version'    # 1.6.14
```

---

## 5. 收集数据

### 5.1 再跑一次**完整**同步（要生产那套 840 目录 / 1 万文件的）

```bash
BEFORE=$(date +%s)
post strm_sync '{}' >/dev/null
while :; do
  S=$(get strm_job | jq -r '.data.job.state // "idle"')
  [ "$S" = "idle" ] && break
  sleep 10
done
echo "墙钟：$(( $(date +%s) - BEFORE )) 秒" | tee "$EVID/wallclock.txt"
```

### 5.2 把两行原文取出来

```bash
jq -r 'select((.x//"")|test("分段计时|其他明细")) | .t + "  " + .x' "$DATA_DIR/run-log.ndjson" | tail -4 | tee "$EVID/timing-1614.txt"
```

**把这两行原样回给我**，我按 §7 的表给你判定。

### 5.3 确认计数没变

```bash
get strm_job | jq '.data.job | {state,dirsScanned,filesFound,added,updated,removed,skipped,errors,scrapes,scrapes_skipped}'
#   期望：与上一轮（1.6.13 那次）量级一致
```

---

## 6. 回滚

**判红**：出现 `[STRM][timing] 明细` 时同步明显变慢（>10%）、或 `strm_job` 计数异常、或日志出现 `其他明细` 相关异常。

最轻回滚（只关开关，不换代码）：

```bash
post save_config '{"strm_timing":false}'
```

退回 1.6.13 代码：

```bash
BAK=$(cat /tmp/115-bak-1614.txt)
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant

cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"; chmod 744 "$APP_DIR/server/server.js"
sha256sum "$APP_DIR/server/server.js"     # 回到 841efe5b… / 312326

docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

---

## 7. 数据回来怎么判

| 明细里谁最大 | 含义 | 下一步 |
| --- | --- | --- |
| **快照写**（`snapWriteMs` 大、次数几十） | 2.4 MB 快照被反复 stringify + 落盘，**同步阻塞**事件循环 → 直接吃墙钟 | 立刻优化：快照改成"脏了才写 + 节流（≥30s）+ 增量落盘"；这是**与导出无关的独立收益** |
| **账本读/写**（`records` 3 MB parse/stringify 多次） | 每轮读了 4 次、写了 2 次 → 每次几百 ms | 改成"读一次 + 结尾写一次"，或落盘节流 |
| **日志**（`logN` 上千） | `run-log` 逐条 append（每行一次 `appendFileSync`） | 改批量缓冲写（例如 200ms 合并一次） |
| **侧车匹配**（`matchMs` 大） | `Array.from(bases).some(isScrapeSidecar)` 是 O(媒体 × 侧车) | 改成"先给每个 dir 建 Set 索引，再单次查表" |
| **其他未归类** 仍然很大 | 说明还有没找到的阻塞点 | 再拆（比如 `_intentSweep`、`_shadow` 记账、`_browseCache` 深拷贝） |

---

## 8. 测试结果（本地已跑）

```
node --check server.js                       OK
tests/timing-1613.test.js（扩到 9 条）        9 pass / 0 fail
  T1 开启：一条汇总行，七段齐全，扫描 2 次 / 写 1 个
  T2 关闭：**一条 [timing] 都不输出**，且 counts 与开启时 deepEqual
  T3 开关切换：落盘文件集合完全一致
  T4 毫秒格式化 + 0 次调用不产生 NaN
  T5 侧车 stat / 下载两段都有次数
  T6 strm_timing=false → _strmTiming() 为 null
  T7【新】明细行六项 + 其他未归类都在，且无 NaN
  T8【新】账本读/写次数 ≥1（与实际调用一致）
  T9【新】内容解析次数 == 写段文件数（parse ⊂ 写，不重复计）

全量回归：cleanup-guard 14/0、config-whitelist 5/0、d13 10/0、delete-intent 18/1（存量 T6）、
fix-1611 8/0、fix-1612 10/0、fixed-scrape-cleanup 10/0、p0-cid-cache 11/0、resolve-failure 6/0、
shadow-integration 5/0、shadow-unit 19/0、sidecar-cleanup 12/0、state-machine 9/0、
timing-1613 9/0、watcher-inode 7/0
```

---

## 9. 流程约束

1. **不 push、不发布远端 `main`**（用户自己推）。
2. 部署后"本地哈希 ≠ 远端清单" → **期间不要点「检查功能更新」**。

---

## 10. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间 | |
| 投递前 sha256（server.js） | 实测： |
| 投递后 sha256 | 应然 `89480b66…` / `316857` / 实测： |
| `sha256sum -c` 16/16 | |
| 重启后哈希未变 | |
| `function_version` = 1.6.14 | |
| 5.1 墙钟 | |
| 5.2 汇总行 + 明细行（原文） | |
| 5.3 计数与上轮一致 | |
| 回滚？ | 否 / 是（原因：） |
