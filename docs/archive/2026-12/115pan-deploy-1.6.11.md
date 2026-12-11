# 115 网盘助手 1.6.11 部署单（#16 解密双重加密 · #17 孤儿记录 · #18 台账可见）

> **改两个文件**：`server/store.js`（#16，1 hunk `+44/−1`）、`server/server.js`（#17 + #18，5 hunk `+60/−1`）。
> **总 diff `+104 / −2`**，远低于 200 行上限；三组改动各自独立、可单独回滚。
> `main.js` / UI / 配置键 **一律不动**。
>
> 交付物：`generated/115pan-fix-1.6.11.patch`（正/反向已验证，含两个文件）、`generated/115pan-1.6.11-checksums.txt`、`tests/fix-1611.test.js`（8 条）。

---

## 0. 三个问题的处理结果（含一处**必须报告的前提失败**）

| # | 问题 | 本版处理 |
| --- | --- | --- |
| **#16** | 解密失败导致双重加密 / token 清空（不可逆） | ✅ **已修**：解不开的密文**原样保留**、写回时**不再包一层** + WARN。语义从"数据不可逆损坏"降级为"需要重新登录 + 一条明确告警" |
| **#17** | 孤儿 records（映射已删）污染意图台账 / 扫描根 | ✅ **已修**：`_sweepIntents` 与 `_collectScanRoots` 各加一条"映射已不存在就跳过" |
| **#18** | `pending` 永不淘汰，台账无界 | ⚠️ **只做"可见性"，没做自动降级** —— 你给的前提**不成立**，见 §0.1 |

### 0.1 #18 的前提为什么不成立（关键，请读）

你要求：*"降级成 `absent` 之后…`absent` 语义本来就允许重建吗？确认不了就不要自动降级。"*

**代码里的答案：不允许。** 证据（`intent-ledger.js:133`）：

```js
  /** 是否应一票否决「重建投影」。任何状态的意图都算：用户删过就是删过。 */
  blocking(filePath) {
    return this.get(filePath) !== null;
  }
```

`blocking()` **与状态无关**；`_projectionBlocked()`（`server.js:3370`）在四条重建通道上都被调用（`4964`/`4991`/`5931`）。
也就是说：**把 `pending` 降级成 `absent` 之后，投影依然被拦住，文件依然不会重建** —— 你担心的"降级就把证据丢了、还救不回来"是真的，而"降级能恢复重建"是假的。

按你的指令（"确认不了就不要自动降级"），本版**没有**做任何自动淘汰/降级，只加了只读摘要（`strm_delete_status.intent_ledger`）：

```json
{ "total": 312, "pending": 7, "pending_never_attempted": 7, "oldest_pending_days": 214,
  "retention_days": 90, "auto_expire": false }
```

**要真正修 #18，需要你先做一个产品决策**（二选一，任一都是 10 行以内）：

- **方案 1（保守）**：`pending` 且 `attempts==0` 且 `armed!==true` 且超过保留期 → **直接淘汰**。语义：这条意图从没被执行、也不会被执行，删掉它只是让台账有界；副作用是**超过保留期后该路径允许重建投影**（与终态条目被淘汰后的副作用完全一样）。
- **方案 2（激进）**：让 `blocking()` 对 `absent` 返回 false。语义：`absent` = "云端本来就没有，没什么可删"，不是"用户不想要"；副作用是**所有历史 `absent` 条目立刻解封**，可能让一批早就删掉的 `.strm` 重新出现。

我倾向**方案 1**（可控、副作用与既有策略一致）。你定了我再做。

---

## 1. 文件清单与门禁

| # | 相对路径 | 绝对路径 | 期望 sha256 | 期望 size |
| --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `9cb99faa6f17c7c5dcaefa08fb68312c8efb3adbf2d35b4347f12be8e7515607` | `303011` |
| 2 | `server/store.js` | `/vol1/@appcenter/p115assistant/server/store.js` | `3374b62f5ace4965ba65ff9b60a01e3f53fe9c1c6d39379166466d6d91f97cfe` | `18777` |

**门禁（现场必须仍是 1.6.10）**：

| 文件 | 1.6.10 的 sha256 | 1.6.10 的 size |
| --- | --- | --- |
| `server/server.js` | `c7dac45c833f164c6e045a3c3baf21a0e5f008a2355281c537d4849e6db5f7c2` | `300049` |
| `server/store.js` | `4e305e55ef56e2a6ae3502858fb570b7eb30a6ed9f84c483bca705efdd467455` | `16700` |

### 1.1 助手

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.11
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
```

---

## 2. 前置校验（**先备份 config**，这是本版唯一碰加密的版本）

```bash
CK=/path/to/115pan-1.6.11-checksums.txt

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js" | tee "$EVID/pre-sha.txt"
#   期望 c7dac45c… / 300049 与 4e305e55… / 16700

cp -a "$DATA_DIR/p115assistant_config.json" "$EVID/config-before.json"
sha256sum "$DATA_DIR/p115assistant_config.json" | tee "$EVID/config-before.sha256"

cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -vE '^server/(server|store)\.js' | grep -v ': OK$'
#   期望：无输出

get get_config | jq -r '.data.function_version'    # 期望 1.6.10
get strm_job | jq -c '.data.job | {state}'          # 期望：空闲
```

---

## 3. 备份 + 投递 + 三段校验

```bash
TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-1611-$TS"; mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js" "$BAK/server/server.js"
cp -a "$APP_DIR/server/store.js"  "$BAK/server/store.js"
cp -a "$DATA_DIR/p115assistant_config.json" "$BAK/p115assistant_config.json"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/server/server.js" "$BAK/server/store.js" | tee "$BAK/SOURCE.sha256"
echo "$BAK" | tee /tmp/115-bak-1611.txt

cp -a /path/to/server.js "$APP_DIR/server/server.js"
cp -a /path/to/store.js  "$APP_DIR/server/store.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
node --check "$APP_DIR/server/server.js" && node --check "$APP_DIR/server/store.js" && echo "SYNTAX-OK"

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
#   期望 9cb99faa… / 303011 与 3374b62f… / 18777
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
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"   # 期望仍是 9cb99faa… / 3374b62f…

cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.6.11", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["server/server.js", "server/store.js"], "source": "manual-install" }
EOF

get get_config | jq -r '.data.function_version'     # 期望 1.6.11
```

---

## 5. 验收

### 5.1 #16 关键验证：**升级后 config 里的密文不许变**

```bash
cp -a "$DATA_DIR/p115assistant_config.json" "$EVID/config-after-boot.json"
jq -r '.tokens, .cookie' "$EVID/config-before.json"  > "$EVID/enc-before.txt"
jq -r '.tokens, .cookie' "$EVID/config-after-boot.json" > "$EVID/enc-after.txt"
diff "$EVID/enc-before.txt" "$EVID/enc-after.txt" && echo "密文未变（正常）"
#   期望：无差异。若 tokens/cookie 变了 → 说明有路径在启动时就回写了，立刻回滚。
```

再触发一次"写 config"（改一个无害开关），确认解不开的字段仍不变：

```bash
V=$(get get_config | jq -r '.data.strm_incremental')
post save_config "{\"strm_incremental\":$V}" >/dev/null
jq -r '.tokens, .cookie' "$DATA_DIR/p115assistant_config.json" > "$EVID/enc-after-save.txt"
diff "$EVID/enc-before.txt" "$EVID/enc-after-save.txt" && echo "save 后密文仍未变（#16 生效）"
#   期望：无差异。若 tokens 长度翻倍 → 说明还在二次加密，回滚。
```

### 5.2 #17：孤儿记录不再产意图

```bash
get strm_delete_status | jq '.data.by_state, .data.intent_ledger' | tee "$EVID/ledger-1.json"
sleep 35      # 等一轮意图扫描（默认 30s）
get strm_delete_status | jq '.data.intent_ledger' | tee "$EVID/ledger-2.json"
#   期望：pending 不再因为"已删除映射的旧记录"而持续上涨
```

> 说明：这条只能看"是否还在涨"。要精确验证需要造一条孤儿记录（不建议在生产 config 上做）。

### 5.3 #18：台账成分可见（**行为不变**）

```bash
get strm_delete_status | jq '.data.intent_ledger'
#   期望：{total, pending, pending_never_attempted, oldest_pending_days, retention_days, auto_expire:false}
#   auto_expire 恒为 false —— 本版明确不自动淘汰
```

### 5.4 回归：核心功能没动

```bash
get strm_status | jq '.data.cleanup_guard.thresholds'      # 1.6.8 的安全阀仍在
get get_config | jq '{strm_cleanup_sidecars, strm_incremental}'
post strm_sync '{"mapping_id":"<隔离映射id>"}' >/dev/null; sleep 30
get strm_job | jq '.data.job | {state,removed,errors}'      # errors 应为 0
```

---

## 6. 回滚

**判红**：5.1 里 `tokens`/`cookie` 密文发生变化（尤其**长度翻倍** = 又被加了一层）；启动后 `get_config` 报错；扫描根异常导致某映射不再同步。

```bash
BAK=$(cat /tmp/115-bak-1611.txt)
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant

cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
cp -a "$BAK/server/store.js"  "$APP_DIR/server/store.js"
# 若 config 已被写坏（5.1 有差异），一并恢复：
# cp -a "$BAK/p115assistant_config.json" "$DATA_DIR/p115assistant_config.json"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"   # 回到 c7dac45c… / 4e305e55…

docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

---

## 7. 测试结果（本地已跑）

```
node --check server.js / store.js / main.js          OK
tests/fix-1611.test.js（本版专项）                    8 pass / 0 fail
  #16-1 密钥漂移：解不开的密文原样保留，save 后不再包一层（tokens/cookie 字面量完全相同、长度不变）
  #16-2 正常路径不受影响：新 tokens 仍能正确加解密（落盘是密文、同密钥能解回）
  #16-3 用户重新登录（显式给新 token）→ 正常加密覆盖旧密文
  #17-1 孤儿记录不再产生意图；【反向】正常映射的缺失文件仍要记意图
  #17-2 孤儿 target_dir 不再当扫描根；【反向】启用映射的目录仍在
  #17-3 已禁用但存在的映射不受影响（目录仍在扫描根里）
  #18-1 台账摘要可见（pending / never_attempted / auto_expire=false），且不删任何条目
  #18-2 状态接口带 intent_ledger，其它字段不变

全量回归：cleanup-guard 14/0、config-whitelist 5/0、d13 10/0、delete-intent 18/1（存量 T6）、
fix-1611 8/0、fixed-scrape-cleanup 10/0、p0-cid-cache 11/0、resolve-failure 6/0、
shadow-integration 5/0、shadow-unit 19/0、sidecar-cleanup 12/0、state-machine 9/0、watcher-inode 7/0
```

---

## 8. 改动清单（三组独立，可单独回滚）

| 组 | 文件 | 内容 | 约 |
| --- | --- | --- | --- |
| A（#16） | `store.js` | `_decryptConfig` 保留密文 + `_encryptConfig` 拒绝二次加密 | `+44/−1` |
| B（#17） | `server.js` | 模块级 `mappingIdsInConfig()` + `_sweepIntents`/`_collectScanRoots` 各 1 条跳过 | `+20` |
| C（#18） | `server.js` | `strmDeleteStatus.intent_ledger` 只读摘要 + `_intentLedgerSummary()` | `+40` |

> 只想要 #16 就只应用组 A：`_encryptConfig` 与 `_decryptConfig` 自成闭环，不依赖 server.js。

---

## 9. 流程约束

1. **不 push、不发布远端 `main`**（用户自己推）；NAS 验通过后再推。
2. 部署后"本地哈希 ≠ 远端清单" → **期间不要点「检查功能更新」**。
3. #18 的自动淘汰**未做**，等 §0.1 的方案选择。

---

## 10. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间（本地/UTC） | |
| 投递前 sha256（server.js / store.js） | 应然 `c7dac45c…` / `4e305e55…` / 实测： |
| 投递后 sha256 | 应然 `9cb99faa…` / `3374b62f…` / 实测： |
| `sha256sum -c` 16/16 OK | |
| 重启后 60s 哈希未变 | |
| **5.1 启动后 tokens/cookie 密文未变** | |
| **5.1 主动 save 后密文仍未变** | |
| 5.2 pending 不再上涨 | |
| 5.3 `intent_ledger` 字段齐全、`auto_expire=false` | |
| 5.4 回归（安全阀/开关/同步） | |
| 回滚？ | 否 / 是（原因：） |
