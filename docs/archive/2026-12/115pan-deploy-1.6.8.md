# 115 网盘助手 1.6.8 部署单（清理三道安全阀 + 强制放行 API）

> **改两个文件**：`server/server.js`（主体）与 `server/main.js`（**只加一行路由**）。
> `server.js`：10 个 hunk，`+257 / −7`（含解释性注释与两个新方法）；`main.js`：`+1`。
> 交付物：`generated/115pan-fix-1.6.8.patch`（server.js，正/反向已验证）、`generated/115pan-fix-1.6.8-mainjs.patch`（main.js 那一行）、`generated/115pan-1.6.8-checksums.txt`、`tests/cleanup-guard.test.js`（13 条断言）。
> **没做的**：不加配置键、不动 UI、不碰 `index.html`。B 节（`export_dir` 验证）按主持人要求**暂缓**，不在本单范围。

---

## 0. 这一版改了什么

| # | 改点 | 为什么 |
| --- | --- | --- |
| **V1** | 本轮 `counts.errors > 0` → **整轮跳过清理** | 连 `.strm` 都写不进去，说明云端列表/写入异常，"没写出来"与"云端已删"无法区分 |
| **V2** | 候选数 `> 10` **且** `候选/(expected+候选) > 2%` → 不删 | 3013 库下 ≈ 60 个；整季（40）不拦、整剧（200）拦 |
| **V3** | 最近 3 次候选数的 **CV > 1.0 且均值 ≥3** → 不删 | 兜"单次不算多、但和过去比很反常"的尖峰（如 0/0/60） |
| 状态 | 新文件 `<DATA>/strm_cleanup_guard.json`（按映射记忆最近 3 次 + 被拦原因 + 强制计数） | 跨轮记忆；损坏时留档并按空处理（fail-open） |
| 暴露 | `strm_status.cleanup_guard` 只读字段（阈值 + 每映射窗口/verdict/held/强制次数） | 前端/脚本能看到"为什么没删" |
| 逃生口 | `POST /api/strm_cleanup_force {mapping_id?}` | 整轮放行（不是逐条确认），带审计与 24h 计数 |

**最重要的一条设计约束（已写进代码注释）**：清理被拦时**绝不能**把这些条目塞进 `pending_confirm` / `tombstones`——那个队列是"本地没了→确认删**云端**"，而清理要删的是**本地** `.strm`，方向相反。复用会让用户点"确认"就删云端文件。

---

## 1. 文件清单与门禁

| # | 相对路径 | 绝对路径 | 期望 sha256 | 期望 size | 权限/属主 |
| --- | --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `6121a4ec513f8831782a7d88681bd2e23964cc6597715dac039459ccd8c022d6` | `282847` | `root:root` `744` |
| 2 | `server/main.js` | `/vol1/@appcenter/p115assistant/server/main.js` | `e382de94010bed46a47c02a039add90bddce4c2306d5ed3c6b2538a9acc2dd39` | `33344` | `root:root` `744` |

**门禁（现场必须仍是 1.6.7）**：

| 文件 | 1.6.7 的 sha256 | 1.6.7 的 size |
| --- | --- | --- |
| `server/server.js` | `d17d64cf8951c110bf894332f99671fe300b17a6c8dab8b0ed424aa078ae8b29` | `271034` |
| `server/main.js` | `d7232506789076fef385ca82b7286dd1a0d40fb0d38f72fc975d0682bfec40a2` | `33247` |

> 两个都要对上；任一不符 → 停，先确认 1.6.7 是否完整上线。

### 1.1 助手

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.8
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
rloggrep(){ cat "$DATA_DIR/run-log.ndjson" 2>/dev/null | jq -r 'select((.x//"")|test($kw)) | "\(.t) \(.y) \(.x)"' --arg kw "$1" 2>/dev/null; }
```

---

## 2. 前置校验

```bash
CK=/path/to/115pan-1.6.8-checksums.txt

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/main.js" | tee "$EVID/pre-sha.txt"
#   期望分别等于 §1 表里"1.6.7"两行

stat -c '%n size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js" "$APP_DIR/server/main.js"
#   期望 271034 / 33247，root:root 744

# 其余 14 个文件与 1.6.8 清单一致（清单里 server.js/main.js 两行会 FAILED，属正常，先过滤）
cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -vE '^(server/server\.js|server/main\.js)' | grep -v ': OK$'
#   期望：无输出

get strm_job | jq -c '.data.job | {state,queue}'; get upload_status | jq -c '.data | {active,pending}'
#   期望：空闲
```

---

## 3. 备份 + 投递 + 三段校验

```bash
TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-$TS"; mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js" "$BAK/server/server.js"
cp -a "$APP_DIR/server/main.js"   "$BAK/server/main.js"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/server/server.js" "$BAK/server/main.js" | tee "$BAK/SOURCE.sha256"
echo "$BAK" | tee /tmp/115-bak-168.txt

# 投递（两个文件一起）
cp -a /path/to/server.js "$APP_DIR/server/server.js"
cp -a /path/to/main.js   "$APP_DIR/server/main.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/main.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/main.js"
node --check "$APP_DIR/server/server.js" && node --check "$APP_DIR/server/main.js" && echo "SYNTAX-OK"

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/main.js"
#   期望：6121a4ec… / e382de94…
cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -c ': OK$'
#   期望：16（全 OK）
```

---

## 4. 重启（docker）

```bash
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli stop p115assistant; sleep 2; /usr/trim/bin/appcenter-cli start p115assistant'

sleep 60
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/main.js"   # 期望仍是 6121a4ec… / e382de94…
```

只读存档 config + 写 current.json：

```bash
mkdir -p "$BAK/after"
cp -a "$DATA_DIR/p115assistant_config.json" "$BAK/after/p115assistant_config.json"
sha256sum "$DATA_DIR/p115assistant_config.json" | tee "$BAK/after/p115assistant_config.sha256"

cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.6.8", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["server/server.js", "server/main.js"], "source": "manual-install" }
EOF
get get_config | jq -r '.data.function_version'   # 期望 1.6.8
```

---

## 5. 验收（按顺序做，前两步零风险）

### 5.1 只读冒烟：阈值与状态字段到位

```bash
get strm_status | jq '.data.cleanup_guard.thresholds' | tee "$EVID/guard-thresholds.json"
#   期望：{"abs_floor":10,"ratio_max":0.02,"cv_max":1,"cv_min_mean":3,"window":3}
```

### 5.2 路由冒烟（**安全**）：新 API 存在且不会误触发

```bash
post strm_cleanup_force '{"mapping_id":"__no_such_mapping__"}' | tee "$EVID/force-smoke.json"
#   期望：{"success":false,"message":"没有已启用的配对"}  ← 说明路由+方法都通了，且没有真的发起同步
get strm_job | jq -c '.data.job'   # 期望仍为空/未变
```

### 5.3 正常同步 → `pass` 且窗口累积

在**隔离映射**（如 `p9-iso`）上跑一次，不碰生产：

```bash
post strm_sync '{"mapping_id":"p9-iso"}' >/dev/null; sleep 30
get strm_status | jq '.data.cleanup_guard.mappings["p9-iso"]'
#   期望：{window:[{removed:0|n, ...}], last_verdict:"pass", held:null, forced_count_24h:0}
rloggrep '清理被安全阀拦下' | tail -3    # 期望：空
```

### 5.4 触发阀门 → **一个文件都不删** + 可见

在隔离目录里放 20 个"手工 `.strm`"（无账本记录、mtime 3 小时前），让候选远超阈值：

```bash
MEDIA=/vol1/1000/媒体库; ISO=$MEDIA/_iso_p9
mkdir -p "$ISO/_guard_probe"
i=1; while [ "$i" -le 20 ]; do
  printf 'http://127.0.0.1:1/x\n' > "$ISO/_guard_probe/g$i.strm"
  touch -d '3 hours ago' "$ISO/_guard_probe/g$i.strm"
  i=$((i+1))
done
ls "$ISO/_guard_probe" | wc -l | tee "$EVID/guard-probe-before.txt"      # 期望 20

post strm_sync '{"mapping_id":"p9-iso"}' >/dev/null; sleep 30
ls "$ISO/_guard_probe" | wc -l | tee "$EVID/guard-probe-after.txt"       # 期望仍是 20（被拦）
get strm_status | jq '.data.cleanup_guard.mappings["p9-iso"].held' | tee "$EVID/guard-held.json"
#   期望：count=20、reason="ratio"、sample 最多 20 条、ratio≈1.0
rloggrep '清理被安全阀拦下' | tail -2      # 期望：有 WARN（含候选数与比例）
```

> 这一步同时验证了"**不会擅自删除**"和"**状态里看得见**"。

### 5.5 强制放行 → 真的删掉 + 计数 +1

```bash
post strm_cleanup_force '{"mapping_id":"p9-iso"}' | tee "$EVID/force-run.json"
#   期望：{"success":true,...}（返回 job 信息）
sleep 40
ls "$ISO/_guard_probe" | wc -l          # 期望 0（这次删了）
get strm_status | jq '.data.cleanup_guard.mappings["p9-iso"] | {last_verdict, forced_count_24h}'
#   期望：last_verdict="forced_ratio"（或 forced），forced_count_24h=1
rloggrep '强制放行清理' | tail -2        # 期望：有 WARN，含"候选 20 个（100.00%），本应因 ratio 被拦"
```

### 5.6 **阶段 8/9 真实数据副本重放**（主持人要求）

> 目的：用真机历史数据（比合成数据更能暴露"边界"）确认 1.6.8 的删除结果与 1.6.7 一致。
> **只在副本上做**；原始 `_iso_p8` / `_iso_p9` 不要动。

```bash
MEDIA=/vol1/1000/媒体库
SRC8=$MEDIA/_iso_p8; SRC9=$MEDIA/_iso_p9
DST=$MEDIA/_iso_replay168
mkdir -p "$DST"
[ -d "$SRC8" ] && cp -a "$SRC8/." "$DST/p8/" 2>/dev/null
[ -d "$SRC9" ] && cp -a "$SRC9/." "$DST/p9/" 2>/dev/null
find "$DST" -name '*.strm' | wc -l | tee "$EVID/replay-strm-before.txt"

# 建一条只读的临时映射指向副本（source 仍用测试目录 cid，保证 expectedByRel 非空）
post save_strm_mapping "$(jq -nc --arg cid "3515773356727076347" --arg td "$DST" \
  '{id:"replay168",name:"回放-1.6.8",source_cid:$cid,source_name:"/媒体库/已整理/测试触发链",target_dir:$td,enabled:true}')" \
  | tee "$EVID/replay-map.json"
post strm_sync '{"mapping_id":"replay168"}' >/dev/null; sleep 60
get strm_job | jq '.data.job | {state,removed,cleanup_skipped,errors}' | tee "$EVID/replay-job.json"
find "$DST" -name '*.strm' | wc -l | tee "$EVID/replay-strm-after.txt"
get strm_status | jq '.data.cleanup_guard.mappings["replay168"]' | tee "$EVID/replay-guard.json"
rloggrep '删除失效 STRM' | tail -20 > "$EVID/replay-deleted.txt"
```

**比对口径**（人工核对，写进报告）：

1. `replay-job.json` 里的 `removed` 是否等于 `before - after`；
2. `replay-deleted.txt` 里每一条是否都满足"不在本轮 expectedByRel、不属于别的映射、mtime 早于 5 秒"（这三条就是 1.6.7 的判据，逐条对一遍）；
3. 服务阀是否触发（`replay-guard.json` 的 `last_verdict`）：
   - 触发 → 说明这批历史数据本身就超阈值（很可能，因为 `_iso_p8/_p9` 里有 `_p8src` 副本与 `.old` 残留），**文件应一个都没删**；
   - 未触发 → 文件被删，且删除清单应与口径 2 完全吻合；
4. **两种结果都算通过**，只要"删了的都符合判据、没删的都是被拦"，并记录 `intents` 是否新增（不应有 `source=watch-unresolved`）。

**收尾（重要）**：`replay168` 是临时映射，用完按 8–12 卡附录 A「三件套」（停机 → 删映射 → 清该 mapping 的 records 键与 intents → 起服 → 15s 复核）收拾；`$DST` 目录**保留不删**（避免孤儿 records）。

---

## 6. 回滚

**判红**：正常同步后 `cleanup_guard.mappings[<id>]` 缺失或 `last_verdict` 恒为 `fail_writes`（说明判据写错）；**未被拦却一个文件都不删**；被拦后强制放行仍不删；`strm_cleanup_force` 返回 500。

```bash
BAK=$(cat /tmp/115-bak-168.txt)
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant

cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
cp -a "$BAK/server/main.js"   "$APP_DIR/server/main.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/main.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/main.js"
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/main.js"   # 期望回到 d17d64cf… / d7232506…
cp -a "$BAK/current.json" "$DATA_DIR/patches/current.json" 2>/dev/null || true
# 可选：删掉 1.6.8 新增的状态文件（不删也不影响回滚后的行为，1.6.7 不读它）
# rm -f "$DATA_DIR/strm_cleanup_guard.json"

docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

也可在仓库里反向打补丁：`patch -R -p1 < generated/115pan-fix-1.6.8.patch` + 手工删掉 main.js 的那一行路由。**必须重启**。

---

## 7. 测试结果（本地已跑）

```
node --check server.js / main.js                     OK
tests/cleanup-guard.test.js（新增 1.6.8 专项）        13 pass / 0 fail
  A1 候选 ≤10 → 不因比例触发
  A2 比例恰好 2.00% → 放行（严格大于）
  A3 比例 2.03% → V2 拦
  A4 有写失败 → 即使只删 2 个也拦（V1）
  A5 0/0/5 → 不触发（均值 1.67 < 3）
  A6 0/0/60 → V3 拦（V2 只有 1.96%）
  A7 强制放行 → 不拦但保留"本应被拦"的原因 + 24h 计数
  A8 状态文件损坏 → 留档 + 按空继续（V3 无历史可依 → 放行）
  A9 触发时写 held（数量/比例/原因/样例≤20）
  B1 触发 → 20 个文件一个都不删
  B2 强制 → 全部删掉，且每个删除都登记了 noteSelfUnlink/noteSelfCleaned
  B3 未触发 → 删除顺序/计数/grace 跳过数与 1.6.7 参照实现**逐条一致**
  B4 阶段 8/9 形状重放（.old 目录 + 有/无账本记录）→ 两版删除结果一致、侧车不碰
其余 9 个套件：cleanup-guard 13/0、config-whitelist 5/0、d13 10/0、delete-intent 18/1（存量 T6）、
p0-cid-cache 11/0、resolve-failure 6/0、shadow-integration 5/0、shadow-unit 19/0、state-machine 9/0、watcher-inode 7/0
```

`delete-intent` 的 `T6 _processTombstone` 是**存量失败**（1.6.3 根目录守卫引起），把 `server.js` 换回 1.6.7 原件跑同一用例同样 `18/1`。**看到红不要停手。**

---

## 8. 与 1.6.7 的唯一行为差异（写清楚，别当 bug）

**取消路径**：`walkRemove` 改成"先收集候选 → 判阀 → 再删"后，若在**收集阶段**就被取消（`strm_cancel`），1.6.7 会删掉"已遍历到"的那部分候选，1.6.8 **一个都不删**（更保守，且不会留下半删状态）。其余情况（正常完成、阀门触发、强制放行）行为与 1.6.7 逐条一致（有 B3/B4 两条测试锁住）。

---

## 9. 流程约束

1. **不 push、不发布远端 `main`**：先在 NAS 真机校验，通过后由用户决定。
2. 部署后处于"本地哈希 ≠ 远端清单"状态 → **期间不要点「检查功能更新」**。
3. B 节（`export_dir` 走 cookie web API）**本单不做**，等 1.6.8 稳定后单独安排。

---

## 10. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间（本地/UTC） | |
| 投递前 sha256（server.js / main.js） | 应然 `d17d64cf…` / `d7232506…` / 实测： |
| 投递后 sha256（server.js / main.js） | 应然 `6121a4ec…` / `e382de94…` / 实测： |
| `sha256sum -c` 16/16 OK | |
| 重启方式 / 60s 后哈希未变 | |
| 5.1 阈值字段 | |
| 5.2 路由冒烟（应返回"没有已启用的配对"） | |
| 5.3 正常同步 `last_verdict=pass` | |
| 5.4 触发阀门：20 个仍在 + held.count=20 + WARN | |
| 5.5 强制放行：删光 + forced_count_24h=1 | |
| 5.6 副本重放：removed / 是否触发阀门 / 删除清单核对 / intents 是否新增 | |
| 回滚？ | 否 / 是（原因：） |
