# 115 网盘助手 1.6.12 部署单（#18 方案 A：过期 pending → 转终态 `absent` 留痕）

> **改两个文件**：`server/server.js`（3 hunk `+100/−1`）、`server/intent-ledger.js`（1 hunk `+3`）。总 diff **`+103 / −1`**。
> `store.js` / `main.js` / UI / 配置键 **一律不动**。
> 交付物：`generated/115pan-fix-1.6.12.patch`（正/反向已验证）、`generated/115pan-1.6.12-checksums.txt`、`tests/fix-1612.test.js`（10 条）。
>
> **一句话**：把"超期、从没执行过、媒体也不在账本"的 `pending` 删除意图**转成终态 `absent`**（不是删除）。
> 一次动作解决三件事：**仍拦重建**（不会批量解封）、**台账终于有界**（终态可被 `max_entries` 淘汰）、**证据留 ≈2×保留期**（`outcome_at` 起算）。

---

## 0. 判据与动作（部署前先看这一节）

### 五条判据（缺一不可）

| # | 判据 | 为什么 |
| --- | --- | --- |
| ① | `state === "pending"` | 只动待执行 |
| ② | `attempts === 0` | 试过但失败的留着（有诊断价值） |
| ③ | `armed !== true` | 真要执行的不动，哪怕超期 |
| ④ | **该路径已不在 `strm_records` 里** | **关键护栏**：媒体还在账本 = 未来可能重建，这条意图必须保留 |
| ⑤ | `recorded_at < now − strm_intent_retention_days` | **读配置**，改了就跟着变（默认 90 天） |

### 动作

```
markDeleteIntent(path, "absent", { reason: "expired_pending",
                                   expired_from_state: "pending",
                                   expired_from_attempts: 0 })
```

| 收益 | 机制 |
| --- | --- |
| **不解除拦截** | `blocking()`（`intent-ledger.js:133`）与状态无关 → 转 `absent` 后 `_projectionBlocked` **仍返回 true** |
| **台账有界** | 终态条目可被 `strm_intent_max_entries` 溢出淘汰；`pending` 永远不行（这才是无界的根因） |
| **证据 ≈ 2×retention** | `mark()` 置 `outcome_at=now`，还要再过一整个保留期才被既有裁剪规则删除 |
| **可审计** | 逐条日志 + 汇总日志 + `expired_from_*` 保留原始信息 |

---

## 1. 文件清单与门禁

| # | 相对路径 | 绝对路径 | 期望 sha256 | 期望 size |
| --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `be76d4fd49c5ec6722e82cbf84322e373ddd6fefdbeeba9449fe90d15bd75435` | `308443` |
| 2 | `server/intent-ledger.js` | `/vol1/@appcenter/p115assistant/server/intent-ledger.js` | `ffed35659e9e6809f9f1fb9d22cdb7141d658659b900e8c732dbbb97f8d800ab` | `12747` |

**门禁（现场必须仍是 1.6.11）**：

| 文件 | 1.6.11 的 sha256 | 1.6.11 的 size |
| --- | --- | --- |
| `server/server.js` | `9cb99faa6f17c7c5dcaefa08fb68312c8efb3adbf2d35b4347f12be8e7515607` | `303011` |
| `server/intent-ledger.js` | `828d1ac1c1515018f396e35a323c2a865df9a48a72ffd8330ebfde47101582eb` | `12403` |
| `server/store.js`（本版不动） | `3374b62f5ace4965ba65ff9b60a01e3f53fe9c1c6d39379166466d6d91f97cfe` | `18777` |

### 1.1 助手

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.12
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
```

---

## 2. 前置校验（**先备份意图台账**）

```bash
CK=/path/to/115pan-1.6.12-checksums.txt

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/intent-ledger.js" | tee "$EVID/pre-sha.txt"
#   期望 9cb99faa… / 303011 与 828d1ac1… / 12403
sha256sum "$APP_DIR/server/store.js"      # 期望 3374b62f… / 18777（本版不动）

cp -a "$DATA_DIR/strm_delete_intents.json" "$EVID/intents-before.json" 2>/dev/null || echo "台账不存在（正常）"
get strm_delete_status | jq '.data.intent_ledger' | tee "$EVID/ledger-before.json"

cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -vE '^server/(server|intent-ledger)\.js' | grep -v ': OK$'
#   期望：无输出
```

---

## 3. 备份 + 投递 + 三段校验

```bash
TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-1612-$TS"; mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js" "$BAK/server/server.js"
cp -a "$APP_DIR/server/intent-ledger.js" "$BAK/server/intent-ledger.js"
cp -a "$DATA_DIR/strm_delete_intents.json" "$BAK/strm_delete_intents.json" 2>/dev/null || true
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/server/server.js" "$BAK/server/intent-ledger.js" | tee "$BAK/SOURCE.sha256"
echo "$BAK" | tee /tmp/115-bak-1612.txt

cp -a /path/to/server.js        "$APP_DIR/server/server.js"
cp -a /path/to/intent-ledger.js "$APP_DIR/server/intent-ledger.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/intent-ledger.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/intent-ledger.js"
node --check "$APP_DIR/server/server.js" && node --check "$APP_DIR/server/intent-ledger.js" && echo "SYNTAX-OK"

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/intent-ledger.js"
#   期望 be76d4fd… / 308443 与 ffed3565… / 12747
cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -c ': OK$'    # 期望 16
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
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/intent-ledger.js"   # 期望仍是 be76d4fd… / ffed3565…

cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.6.12", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["server/server.js", "server/intent-ledger.js"], "source": "manual-install" }
EOF

get get_config | jq -r '.data.function_version'     # 期望 1.6.12
```

---

## 5. 验收（**5.3 是本版生死线**）

### 5.1 升级后台账没被乱动

```bash
get strm_delete_status | jq '.data.intent_ledger' | tee "$EVID/ledger-after-boot.json"
diff <(jq -S . "$EVID/ledger-before.json") <(jq -S . "$EVID/ledger-after-boot.json")
#   期望：pending 数与 before 相同或略降；pending_expirable 是新字段（之前没有）
```

### 5.2 过期条目被转终态（日志证据）

```bash
sleep 40      # 等一轮意图扫描（默认 30s）
grep -c '过期意图' "$DATA_DIR/run-log.ndjson" 2>/dev/null || true
#   期望：若确实存在超期条目，日志里能看到：
#     [STRM] 过期删除意图转终态 N 条（>90 天、从未执行、媒体已不在账本）
#     [STRM]   过期意图：<绝对路径>（存在 214 天）
get strm_delete_status | jq '.data.intent_ledger' | tee "$EVID/ledger-after-scan.json"
#   期望：pending 下降、absent 上升、pending_expirable 变为 0（或更小）
```

### 5.3 **生死线：转 `absent` 之后仍然拦重建**

随便挑一条刚被降级的路径（日志里有），确认它的 `.strm` **没有被重新生成**：

```bash
P=$(grep '过期意图' "$DATA_DIR/run-log.ndjson" | tail -1 | sed 's/.*过期意图：//; s/（存在.*//')
echo "抽查路径：$P"
ls -l "$P" 2>/dev/null && echo "⚠️ 文件竟被重建 → 立刻回滚" || echo "OK：文件仍不存在（拦截生效）"

# 再触发一次同步，确认不会把这个文件"补"回来
post strm_sync '{"mapping_id":"<该路径所属映射id>"}' >/dev/null; sleep 40
ls -l "$P" 2>/dev/null && echo "⚠️ 同步后被重建 → 立刻回滚" || echo "OK：同步后仍未重建（拦截生效）"
```

> 若平台没有该映射的 id，可跳过 `strm_sync` 这一步，仅靠"文件不存在"判定；
> 但**这一卡必须过**：如果降级后的路径被重建，说明方案退化成"批量解封"，立即执行 §6。

### 5.4 台账有界（可选，观察几天）

```bash
get strm_delete_status | jq '.data.by_state'
#   期望：过几天后 pending 不再单调上涨；条目总数最终被 strm_intent_max_entries（默认 500）压住
```

### 5.5 回归

```bash
get strm_status | jq '.data.cleanup_guard.thresholds'      # 1.6.8 安全阀仍在
get get_config | jq '{strm_cleanup_sidecars, strm_incremental}'
post strm_sync '{"mapping_id":"<隔离映射id>"}' >/dev/null; sleep 30
get strm_job | jq '.data.job | {state,removed,errors}'      # errors 应为 0
```

---

## 6. 回滚

**判红**（任一即回滚）：
- **5.3 不过**（降级后的路径被重建 = 批量解封）；
- 台账出现大量条目被删（而不是转 `absent`）；
- `strm_delete_status` 报错 / `by_state` 结构异常。

```bash
BAK=$(cat /tmp/115-bak-1612.txt)
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant

cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
cp -a "$BAK/server/intent-ledger.js" "$APP_DIR/server/intent-ledger.js"
# 台账若被写坏：
# cp -a "$BAK/strm_delete_intents.json" "$DATA_DIR/strm_delete_intents.json"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/intent-ledger.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/intent-ledger.js"
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/intent-ledger.js"   # 回到 9cb99faa… / 828d1ac1…

docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

> 已经转成 `absent` 的条目**不需要回滚**：1.6.11 也认 `absent`（终态），行为一致（都拦重建）。

---

## 7. 测试结果（本地已跑）

```
node --check server.js / intent-ledger.js / store.js / main.js    OK
tests/fix-1612.test.js（本版专项）                                 10 pass / 0 fail
  E1  五条判据全满足 → 转 absent，且 _projectionBlocked 仍为 true（核心）
  E2  媒体仍在 strm_records → 不转（关键护栏）
  E3  attempts>0 → 不转
  E4  armed===true → 不转
  E5  未超保留期（30 天 < 90 天）→ 不转
  E6  保留期读配置：1 天则转、365 天则不转
  E7  转终态后 outcome_at 已置位，到期可被既有裁剪删除
  E8  摘要 pending_expirable 只读、计数正确、auto_expire=false、expire_mode=to_absent_only
  E9  降级后的条目能被 max_entries 正常淘汰（方案第三个收益）
  E10 降级时保留原始 state/attempts（expired_from_state / expired_from_attempts）

全量回归：cleanup-guard 14/0、config-whitelist 5/0、d13 10/0、delete-intent 18/1（存量 T6）、
fix-1611 8/0、fix-1612 10/0、fixed-scrape-cleanup 10/0、p0-cid-cache 11/0、resolve-failure 6/0、
shadow-integration 5/0、shadow-unit 19/0、sidecar-cleanup 12/0、state-machine 9/0、watcher-inode 7/0
```

---

## 8. 改动清单

| 文件 | 内容 | 规模 |
| --- | --- | --- |
| `server/intent-ledger.js` | `mark()` 透传 `expired_from_state` / `expired_from_attempts` | `+3` |
| `server/server.js` | `_expireStalePendingIntents()`（五判据 + 转 absent + 双层日志）、`_countExpirablePending()`、`_sweepIntents` 接入、摘要加 `expire_mode` / `pending_expirable` | `+100/−1` |

**关闭方式**（不想要这个行为时）：把 `strm_intent_retention_days` 调到很大（如 3650）即可让过期判定事实上不生效，无需回滚代码。

---

## 9. 流程约束

1. **不 push、不发布远端 `main`**（用户自己推）。
2. 部署后"本地哈希 ≠ 远端清单" → **期间不要点「检查功能更新」**。

---

## 10. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间（本地/UTC） | |
| 投递前 sha256（server.js / intent-ledger.js） | 应然 `9cb99faa…` / `828d1ac1…` / 实测： |
| 投递后 sha256 | 应然 `be76d4fd…` / `ffed3565…` / 实测： |
| `sha256sum -c` 16/16 OK | |
| 重启后 60s 哈希未变 | |
| 5.1 台账未被乱动 | |
| 5.2 过期条目转终态 + 双层日志 | |
| **5.3 降级后路径未被重建（生死线）** | |
| 5.4 pending 不再单调上涨 | |
| 5.5 回归正常 | |
| 回滚？ | 否 / 是（原因：） |
