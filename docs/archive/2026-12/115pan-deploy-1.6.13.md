# 115 网盘助手 1.6.13 部署单（分段计时 · 纯观测 · 默认开）

> **改两个文件**：`server/server.js`（15 hunk `+80/−9`）、`server/store.js`（1 hunk `+2`）。总 diff **`+82 / −9`**。
> `main.js` / `intent-ledger.js` / UI **不动**。
> **这一版不改任何逻辑**：只加计时累加器 + 一条汇总日志；开关（`strm_timing`）关掉时与 1.6.12 **完全一致**（有 T2/T3 两条测试锁住）。
>
> 交付物：`generated/115pan-fix-1.6.13.patch`（正/反向已验证）、`generated/115pan-1.6.13-checksums.txt`、`tests/timing-1613.test.js`（6 条）。

---

## 0. 这一版做了什么

给 `_runStrmMapping` 加**五段计时**，每次映射结束输出**一条**汇总行到 run-log：

```
[STRM][timing] 映射 主库 | 总计 12m26s | 扫描 2m58s/745次/239ms | 写 8m02s/9819个/49ms
              | 侧车stat 1m10s/3120次/22ms | 侧车下载 20s/45次/444ms | 清理 6s/1轮/6000ms | 其他 1m50s
```

| 段 | 计量点 | 代码位置 |
| --- | --- | --- |
| **扫描** | `client.getDirList()` 的等待时间（含分页） | 遍历循环内 |
| **写** | 每个 expected 文件的 `statSync + readFileSync + 比较` | 写循环内，逐文件累加 |
| **侧车stat** | `_copySidecarFile` 里的本地 `statSync` + size 比对 | `_copySidecarFile` |
| **侧车下载** | `client.downloadFile()` 的等待时间 | `_copySidecarFile` |
| **清理** | `walkRemove` 收集 + 安全阀 + 删除 + 固定名收尾 | `if (incremental) { … }` 整块 |

另外给出 `其他` = 总计 − 上面五段之和（记账、侧车匹配、解析等零碎），这样五个数加起来能解释整个耗时。

**开销**：每个文件 2 次 `Date.now()`（9819 文件 ≈ 2 万次 ≈ **1–2 ms**），可忽略。

**开关**：`strm_timing`（bool，**默认开**）。关掉时 `_strmTiming()` 返回 `null`，所有记账点被 `if (timing)` 跳过，输出为零。

---

## 1. 文件清单与门禁

| # | 相对路径 | 绝对路径 | 期望 sha256 | 期望 size |
| --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `841efe5b7f2d1f261563ca4b5cb5b4b81e5ba365b6f1226bdcc20b91ee9c9f0a` | `312326` |
| 2 | `server/store.js` | `/vol1/@appcenter/p115assistant/server/store.js` | `07e041eefe4d888d37992878639bb7fef5c3879cae9dbcca7951ed4ae527aad8` | `18884` |

**门禁（现场按你实际的状态选一条）**：

| 现场实际 | `server.js` | `store.js` |
| --- | --- | --- |
| **已升到 1.6.12** | `be76d4fd49c5ec6722e82cbf84322e373ddd6fefdbeeba9449fe90d15bd75435` / `308443` | `3374b62f5ace4965ba65ff9b60a01e3f53fe9c1c6d39379166466d6d91f97cfe` / `18777` |
| **还停在 1.6.10**（未走 1.6.11/1.6.12 部署单） | `c7dac45c833f164c6e045a3c3baf21a0e5f008a2355281c537d4849e6db5f7c2` / `300049` | `4e305e55ef56e2a6ae3502858fb570b7eb30a6ed9f84c483bca705efdd467455` / `16700` |

> ⚠️ 如果是第二种（1.6.10），**这版不能只投两个文件** —— 1.6.11/1.6.12 的改动都在 `server.js` / `store.js` / `intent-ledger.js` 里。
> 走**远端「应用更新」**最省事（远端已是 1.6.12，会按清单哈希校验后升级），或按 `115pan-deploy-1.6.12.md` + 本单顺序做。

### 1.1 助手

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.13
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
```

---

## 2. 前置校验

```bash
CK=/path/to/115pan-1.6.13-checksums.txt

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js" | tee "$EVID/pre-sha.txt"
#   对照 §1 的门禁表（1.6.12 或 1.6.10 两套）

cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -vE '^server/(server|store)\.js' | grep -v ': OK$'
#   期望：无输出

get get_config | jq -r '.data.function_version'    # 1.6.12 或 1.6.10
get strm_job | jq -c '.data.job | {state}'          # 期望：空闲
```

---

## 3. 备份 + 投递 + 三段校验

```bash
TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-1613-$TS"; mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js" "$BAK/server/server.js"
cp -a "$APP_DIR/server/store.js"  "$BAK/server/store.js"
cp -a "$DATA_DIR/p115assistant_config.json" "$BAK/p115assistant_config.json"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/server/server.js" "$BAK/server/store.js" | tee "$BAK/SOURCE.sha256"
echo "$BAK" | tee /tmp/115-bak-1613.txt

cp -a /path/to/server.js "$APP_DIR/server/server.js"
cp -a /path/to/store.js  "$APP_DIR/server/store.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
node --check "$APP_DIR/server/server.js" && node --check "$APP_DIR/server/store.js" && echo "SYNTAX-OK"

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
#   期望 841efe5b… / 312326 与 07e041ee… / 18884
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
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"   # 期望仍是 841efe5b… / 07e041ee…

cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.6.13", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["server/server.js", "server/store.js"], "source": "manual-install" }
EOF

get get_config | jq -r '.data.function_version'      # 1.6.13
get get_config | jq -r '.data.strm_timing'           # true（默认开）
```

---

## 5. 收集数据（这才是本版的目的）

### 5.1 跑一次**完整**同步（不要用隔离小映射，要生产那套 745 目录 / 9819 文件的）

```bash
BEFORE=$(date +%s)
post strm_sync '{}' >/dev/null
while :; do
  S=$(get strm_job | jq -r '.data.job.state // "idle"')
  [ "$S" = "idle" ] && break
  sleep 10
done
AFTER=$(date +%s)
echo "墙钟总耗时：$((AFTER-BEFORE)) 秒" | tee "$EVID/wallclock.txt"
```

### 5.2 取出汇总行

```bash
grep '分段计时' "$DATA_DIR/run-log.ndjson" | tail -5 | tee "$EVID/timing.ndjson"
```

回给我这一段就行（连同 `wallclock.txt`）。如果 run-log 是 NDJSON，用：

```bash
jq -r 'select((.x//"")|test("分段计时")) | .t + "  " + .x' "$DATA_DIR/run-log.ndjson" | tail -3
```

### 5.3 顺手确认"计数没变"

```bash
get strm_job | jq '.data.job | {state,added,updated,removed,skipped,errors}'
#   期望：与 1.6.12 时代的正常一轮量级一致（skipped 占绝大多数，errors=0）
```

---

## 6. 回滚

**判红**：同步耗时比平时明显变长（>10%）、或 `strm_job` 的计数与历史量级不符、或日志出现 `[STRM] 分段计时输出失败`。

**最轻的回滚：只关开关**（不用换代码）：

```bash
post save_config '{"strm_timing":false}'
```

要退回 1.6.12 代码：

```bash
BAK=$(cat /tmp/115-bak-1613.txt)
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant

cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
cp -a "$BAK/server/store.js"  "$APP_DIR/server/store.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"   # 回到 be76d4fd… / 3374b62f…
cp -a "$BAK/p115assistant_config.json" "$DATA_DIR/p115assistant_config.json"   # 去掉 strm_timing 键

docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

---

## 7. 测试结果（本地已跑）

```
node --check server.js / store.js / main.js / intent-ledger.js     OK
tests/timing-1613.test.js（本版专项）                              6 pass / 0 fail
  T1 开启：输出一条汇总行，七段齐全，扫描 2 次 / 写 1 个
  T2 关闭：不输出 [timing]，且 counts 与开启时 **deepEqual**
  T3 开启/关闭两次跑同一棵树 → 落盘文件集合完全一致
  T4 毫秒格式化（0/999/1500/65000/负数）+ 0 次调用不产生 NaN
  T5 侧车 stat 与下载两段都有次数（并真的下载了字幕）
  T6 strm_timing=false → _strmTiming() 为 null；true/缺省 → 有计时器

全量回归：cleanup-guard 14/0、config-whitelist 5/0、d13 10/0、delete-intent 18/1（存量 T6）、
fix-1611 8/0、fix-1612 10/0、fixed-scrape-cleanup 10/0、p0-cid-cache 11/0、resolve-failure 6/0、
shadow-integration 5/0、shadow-unit 19/0、sidecar-cleanup 12/0、state-machine 9/0、
timing-1613 6/0、watcher-inode 7/0
```

---

## 8. 拿到数据之后怎么判

| 汇总行里谁最大 | 结论 | 下一步 |
| --- | --- | --- |
| **写**（`stat+read` 占比 > 50%） | 导出 + diff 值得做 | 立项 1.7.0：导出整树 + 双树 diff + 账本 pickcode，目标 13 min → 1–2 min |
| **侧车下载**（`dlMs` 占比 > 50%） | 导出只值 20%，不划算 | 先啃 1 QPS：并发/缓存/延迟下载策略 |
| **扫描**（`scanMs` 接近 3 min，占大头） | 导出最直接受益 | 同上，先做"导出 + diff"的扫描侧 |
| **其他** 很大 | 说明耗时在记账/解析等零碎里 | 再单独拆"其他" |

---

## 9. 待修清单（本版只登记，不改）

| # | 项 | 来源 | 备注 |
| --- | --- | --- | --- |
| E1 | **导出产物落在云端根目录**，异常退出会残留 | 导出探路 | 将来做导出时要加"启动时清理根目录里超过 N 小时的目录树产物" |
| E2 | **导出任务不受 `_pacer` 限流池约束** | 导出探路 | 它是 web 侧另一套通道，将来要单独限流/计数 |
| E3 | 导出**看不见同名重传换 pickcode** | pickcode 链路分析 | 做导出时必须配套：每 N 轮全量 + 播放失败回查 |

---

## 10. 流程约束

1. **不 push、不发布远端 `main`**（用户自己推）；NAS 验通过后再推。
2. 部署后"本地哈希 ≠ 远端清单" → **期间不要点「检查功能更新」**。

---

## 11. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间 | |
| 投递前 sha256（server.js / store.js） | 实测： |
| 投递后 sha256 | 应然 `841efe5b…` / `07e041ee…` / 实测： |
| `sha256sum -c` 16/16 | |
| 重启后哈希未变 | |
| `function_version` = 1.6.13 | |
| `strm_timing` 默认 true | |
| 5.1 墙钟总耗时 | |
| 5.2 汇总行（粘贴原文） | |
| 5.3 计数与历史量级一致 | |
| 回滚？ | 否 / 是（原因：） |
