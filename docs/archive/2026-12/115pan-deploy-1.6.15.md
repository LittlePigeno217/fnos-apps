# 115 网盘助手 1.6.15 部署单（拆那 3m30s：限流等待 / 意图扫描 / 清理 stat）

> **改两个文件**：`server/server.js`（10 hunk `+35/−3`）、`server/limiter.js`（3 hunk `+29/−3`）。总 diff **`+64 / −6`**。
> 仍是**纯观测**：沿用 `strm_timing`（默认开），关掉时连新计数器一起停。
> 交付物：`generated/115pan-fix-1.6.15.patch`（正/反向已验证）、`generated/115pan-1.6.15-checksums.txt`、`tests/timing-1613.test.js`（扩到 12 条）。

---

## 0. 这次要回答的四个问题

| # | 问题 | 本次加的计量 |
| --- | --- | --- |
| 1 | 刮削调用（`download_link`）的网络等待到底多少？ | 已经在 1.6.14 的 `侧车下载` 段里；本次把**等待来源**拆成"pacer 排队"与"实际传输"两半 |
| 2 | `_pacer` 1 QPS 排队算在谁头上？ | **新增按通道的等待统计**：`open:<route>` / `route:<route>` / `page:directory` |
| 3 | `scrapes_skipped=5267` 的判定本身贵不贵？ | 已有 `侧车stat 658ms/5420次` —— 本次只确认它没被漏计（`⊂` 关系写在明细里） |
| 4 | `walkRemove` 的 3118 次 `statSync` 计到哪了？ | **新增 `清理stat`**（⊂ 清理段），单独看它到底吃了多少 |

### 为什么怀疑 3m30s 不是刮削

你算过"183 × 1s ≈ 3 分钟"，但 `侧车下载 3m0s/183次` 已经把那段等待计进去了。
剩下的 3m30s 大概率是**定时器里的阻塞工作**（同步读 3 MB 账本、3000+ 次 `existsSync`）——它们不在任何一段的调用栈里，只能在发生处计数。所以这次给 **意图扫描**（每 30s 一轮）和 **影子账本** 各加了总耗时。

---

## 1. 这一版新增的明细项

明细行从 7 项变成 10 项 + 1 段 pacer：

```
[STRM][timing] 明细 映射 主库 | 账本读 … | 账本写 … | 快照读 … | 快照写 … | 侧车匹配 … |
              日志 … | 内容解析 …(⊂写) | **意图扫描 X/Y次** | **影子账本 X/Y次** | **清理stat X/Y次(⊂清理)** |
              **pacer等待 open:directory 6m12s/745次 + route:directory 3m5s/745次 + page:directory 9m18s/745次**
```

| 新项 | 计量点 | 怎么用 |
| --- | --- | --- |
| **意图扫描** | `_sweepIntents` 整体（读账本 + 3000+ `existsSync` + 台账读写） | 若它有几秒 × 每 30s 一轮 ≈ 3 分钟，就是它 |
| **影子账本** | `_runShadowOnce`（默认每小时一次，首次 8s 后） | 一般很小，用于排除 |
| **清理stat** | `walkCollect` 里每个 `statSync` | 回答"3118 次 stat 到底多少毫秒" |
| **pacer等待** | `RequestPacer.acquire` 的 open 等待 + route 等待、`acquireDirectoryPage` | **关键**：把 `扫描 8m49s` 拆成"排队"与"真活" |

`pacer等待` 的键名含义：

| 键 | 含义 | 默认 `balanced` 配置下的理论等待 |
| --- | --- | --- |
| `open:directory` | 全局 Open 预算（`open_qps=2`） | 每次 ≈ 0.5 s |
| `route:directory` | 目录专用预算（`directory_qps=4`） | 每次 ≈ 0.25 s |
| `page:directory` | 翻页冷却（`directory_page_cooldown=0.75`） | 每次 ≈ 0.75 s |
| `open:download_link` / `route:download_link` | 取链（`download_link_qps=1`） | 每次 ≈ 1 s |
| `route:metadata` | 元数据（`metadata_cooldown=0.5`） | 每次 ≈ 0.5 s |

> 745 次目录翻页 × (0.5 + 0.25 + 0.75) ≈ **18 分钟**，而实测扫描只有 8m49s → 说明这三段等待**部分重叠/被提前预约**，真实占比必须看数。**这就是为什么要量。**

---

## 2. 文件清单与门禁

| # | 相对路径 | 期望 sha256 | 期望 size |
| --- | --- | --- | --- |
| 1 | `server/server.js` | `52c0418052f05285036c6710f1ed8ca54a6989a56d1880ae1c96fcf4b4ab68a3` | `318850` |
| 2 | `server/limiter.js` | `7518c4d49c72b195227c04f3dabd2e4eec216fc5b3d4e1aaf0bd38d17c91aff6` | `6943` |

**门禁（现场应为 1.6.14）**：

| 文件 | 1.6.14 期望值 |
| --- | --- |
| `server/server.js` | `89480b66daac8d4e48b06d5f14f934a44a0bca74050a2dc660b318a0572f56b0` / `316857` |
| `server/limiter.js` | `baeeeae545b3756ea592e43089d30a1d1815b9e5d23ba6f9ff66aa01650597e8` / `5820` |

> 若现场还是 1.6.13（`841efe5b…`）→ 先上 1.6.14 再上本版。

### 2.1 助手

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.15
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
```

---

## 3. 前置校验 + 备份 + 投递

```bash
CK=/path/to/115pan-1.6.15-checksums.txt

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/limiter.js" | tee "$EVID/pre-sha.txt"
#   期望 89480b66… / 316857 与 baeeeae5… / 5820

cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -vE '^server/(server|limiter)\.js' | grep -v ': OK$'
#   期望：无输出

TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-1615-$TS"; mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js" "$BAK/server/server.js"
cp -a "$APP_DIR/server/limiter.js" "$BAK/server/limiter.js"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/server/server.js" "$BAK/server/limiter.js" | tee "$BAK/SOURCE.sha256"
echo "$BAK" | tee /tmp/115-bak-1615.txt

cp -a /path/to/server.js  "$APP_DIR/server/server.js"
cp -a /path/to/limiter.js "$APP_DIR/server/limiter.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/limiter.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/limiter.js"
node --check "$APP_DIR/server/server.js" && node --check "$APP_DIR/server/limiter.js" && echo "SYNTAX-OK"

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/limiter.js"
#   期望 52c04180… / 318850 与 7518c4d4… / 6943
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
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/limiter.js"   # 期望仍是 52c04180… / 7518c4d4…

cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.6.15", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["server/server.js", "server/limiter.js"], "source": "manual-install" }
EOF

get get_config | jq '{function_version, strm_timing}'    # 期望 1.6.15 / true
```

---

## 5. 收集数据

```bash
BEFORE=$(date +%s)
post strm_sync '{}' >/dev/null
while :; do
  S=$(get strm_job | jq -r '.data.job.state // "idle"')
  [ "$S" = "idle" ] && break
  sleep 10
done
echo "墙钟：$(( $(date +%s) - BEFORE )) 秒" | tee "$EVID/wallclock.txt"

jq -r 'select((.x//"")|test("分段计时|其他明细")) | .t + "  " + .x' "$DATA_DIR/run-log.ndjson" | tail -4 | tee "$EVID/timing-1615.txt"
```

**把这两行原样贴回来**即可。同时顺手看一眼：

```bash
get strm_job | jq '.data.job | {state,dirsScanned,filesFound,added,updated,removed,skipped,errors,scrapes,scrapes_skipped}'
get get_config | jq '{rate_limit_profile}'
```

---

## 6. 数据回来怎么判（预判表）

| 明细里的现象 | 结论 | 动作 |
| --- | --- | --- |
| `pacer等待` 总和 ≈ 扫描 8m49s 的 80%+ | 扫描慢在**排队**，不是干活 | 导出整树能省掉绝大部分（1 个任务 vs 745 次排队）→ **导出值得做** |
| `意图扫描` 是 5–8s × ~30 轮 ≈ 2–4 分钟 | **3m30s 就是它** | 立刻优化：sweep 改成"增量 + 抽样"、`existsSync` 用目录遍历一次代替逐文件、或把周期从 30s 拉长到 5min |
| `清理stat` 很大（几秒以上） | `walkRemove` 的 3118 次 stat 确实贵 | 改成"用本轮扫描结果反推"避免全量 stat |
| `影子账本` 很大 | 1 小时一次但很重 | 关掉或降频（`strm_shadow_interval_seconds`） |
| `其他未归类` 仍然 ≥2 分钟 | 还有没找到的阻塞点 | 再拆（如 `_reviveResolveFailedIfRestored`、`_ensureTombstones`、`_browseCache` 深拷贝） |

---

## 7. 回滚

最轻（只关观测）：

```bash
post save_config '{"strm_timing":false}'
```

退代码：

```bash
BAK=$(cat /tmp/115-bak-1615.txt)
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant
cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
cp -a "$BAK/server/limiter.js" "$APP_DIR/server/limiter.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/limiter.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/limiter.js"
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/limiter.js"   # 回到 89480b66… / baeeeae5…
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

---

## 8. 测试结果（本地已跑）

```
node --check server.js / limiter.js / store.js / main.js      OK
tests/timing-1613.test.js（扩到 12 条）                        12 pass / 0 fail
  T1–T6   汇总行七段、关闭零输出、开关不改变 counts、格式化、侧车两段
  T7–T9   明细六项 + 无 NaN、账本读写次数、解析次数 ⊂ 写段
  T10【新】明细新增「意图扫描 / 影子账本 / 清理stat」三项都在
  T11【新】限流等待按通道统计：open:metadata / route:metadata / page:directory 都记到
  T12【新】计时关闭时限流统计也停（快照前后完全一致，零开销）

全量回归：cleanup-guard 14/0、config-whitelist 5/0、d13 10/0、delete-intent 18/1（存量 T6）、
fix-1611 8/0、fix-1612 10/0、fixed-scrape-cleanup 10/0、p0-cid-cache 11/0、resolve-failure 6/0、
shadow-integration 5/0、shadow-unit 19/0、sidecar-cleanup 12/0、state-machine 9/0、
timing-1613 12/0、watcher-inode 7/0
```

---

## 9. 流程约束

1. **不 push**（用户自己推）。
2. 部署后"本地哈希 ≠ 远端清单" → 期间不要点「检查功能更新」。
3. **UI（Momo 配色）那条线按你的要求暂停**，等性能这条走完。

---

## 10. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间 | |
| 投递前 sha256（server.js / limiter.js） | 实测： |
| 投递后 sha256 | 应然 `52c04180…` / `7518c4d4…` / 实测： |
| `sha256sum -c` 16/16 | |
| 重启后哈希未变 | |
| `function_version` = 1.6.15 | |
| 5.1 墙钟 | |
| 5.2 汇总行 + 明细行（原文） | |
| `rate_limit_profile` | |
| 回滚？ | 否 / 是（原因：） |
