# 115 网盘助手 1.6.9 部署单（连带清理侧车 · 新增破坏性能力 · 默认关）

> ⚠️ **这是本轮唯一一个新增"破坏性能力"的版本**。默认 `false`，**不打开就与 1.6.8 完全一致**（有 T5/T10 两条测试锁住）。
> **改两个文件**：`server/server.js`（主体，8 个 hunk）与 `server/store.js`（默认值 1 行）。`main.js` **不动**。
> 交付物：`generated/115pan-fix-1.6.9.patch`（正/反向已验证）、`generated/115pan-1.6.9-checksums.txt`、`tests/sidecar-cleanup.test.js`（12 条）。
> 本版**不动 UI**（`index.html` 仍是 `216c221e…`），开启方式只有 `post save_config`。

---

## 0. 这一版做了什么

| # | 改点 | 默认 |
| --- | --- | --- |
| 1 | 新配置键 `strm_cleanup_sidecars`（bool） | **`false`** |
| 2 | 清理失效 `.strm` 时，先删它**专属**侧车，再删 `.strm` | 关着就完全不执行 |
| 3 | 侧车范围：① 同名 `.nfo/.jpg/.png/.webp` + 字幕 `.srt/.ass/.ssa/.sup/.vtt` ② `影片-poster.jpg` 这类带媒体名的后缀件 ③ 完整媒体名前缀（`影片.mkv.nfo`） | — |
| 4 | 护栏：`poster.jpg`/`fanart.jpg`/`movie.nfo`/`season*` **绝不删**；同 base 还有存活投影时 base 级一律不删；base 推不出来就不删；5 秒宽限；只删本目录普通文件 | — |
| 5 | 计数 `sidecars_removed` / `sidecars_errors`（**不进 job 汇总字段、不进安全阀口径**） | — |
| 6 | 单轮 >50 个、或单条 >20 个 → 一条 WARN（不拦截） | — |

**空目录一律不删**（本版不实现 `remove_unless_dir`）。

---

## 1. 文件清单与门禁

| # | 相对路径 | 绝对路径 | 期望 sha256 | 期望 size |
| --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `7c6723d788702e7e40c5aad3f0750963e2eef5878bb85d55a85d0b4b6144324d` | `292798` |
| 2 | `server/store.js` | `/vol1/@appcenter/p115assistant/server/store.js` | `4e305e55ef56e2a6ae3502858fb570b7eb30a6ed9f84c483bca705efdd467455` | `16700` |

**门禁（现场必须仍是 1.6.8）**：

| 文件 | 1.6.8 的 sha256 | 1.6.8 的 size |
| --- | --- | --- |
| `server/server.js` | `6121a4ec513f8831782a7d88681bd2e23964cc6597715dac039459ccd8c022d6` | `282847` |
| `server/store.js` | `fc632f0852c432293dafa403867dddd21bc3c7d59c1dfdd231390bee78ca6f99` | `16554` |

> 若现场还是 1.6.7（`d17d64cf…`/`271034` + `d7232506…`/`33247`），说明 1.6.8 还没上；**先上 1.6.8 再上 1.6.9**，不要跨版本跳。

### 1.1 助手

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.9
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
```

---

## 2. 前置校验

```bash
CK=/path/to/115pan-1.6.9-checksums.txt

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js" | tee "$EVID/pre-sha.txt"
#   期望：6121a4ec… / 282847 与 fc632f08… / 16554

stat -c '%n size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js" "$APP_DIR/server/store.js" "$APP_DIR/server/main.js"
#   期望：282847 / 16554 / 33344，root:root 744

cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -vE '^(server/server\.js|server/store\.js)' | grep -v ': OK$'
#   期望：无输出（其余 14 个文件不动）

get strm_job | jq -c '.data.job | {state}'; get upload_status | jq -c '.data | {active,pending}'
#   期望：空闲
```

---

## 3. 备份 + 投递 + 三段校验

```bash
TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-169-$TS"; mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js" "$BAK/server/server.js"
cp -a "$APP_DIR/server/store.js"  "$BAK/server/store.js"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
cp -a "$DATA_DIR/p115assistant_config.json" "$BAK/p115assistant_config.json"
sha256sum "$BAK/server/server.js" "$BAK/server/store.js" | tee "$BAK/SOURCE.sha256"
echo "$BAK" | tee /tmp/115-bak-169.txt

cp -a /path/to/server.js "$APP_DIR/server/server.js"
cp -a /path/to/store.js  "$APP_DIR/server/store.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
node --check "$APP_DIR/server/server.js" && node --check "$APP_DIR/server/store.js" && echo "SYNTAX-OK"

sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
#   期望：7c6723d7… / 4e305e55…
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
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"   # 期望仍是 7c6723d7… / 4e305e55…
```

写 `current.json`：

```bash
cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.6.9", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["server/server.js", "server/store.js"], "source": "manual-install" }
EOF
get get_config | jq -r '.data.function_version'        # 期望 1.6.9
get get_config | jq -r '.data.strm_cleanup_sidecars'   # 期望 false（默认关）
```

---

## 5. 验收

> 全部在**隔离映射**上做（不要拿生产映射试删文件）。若没有隔离映射，先建一个指向空目录的临时映射。

### 5.1 只读冒烟：开关存在且默认关

```bash
get get_config | jq '{strm_cleanup_sidecars, strm_copy_sidecar, strm_incremental}' | tee "$EVID/cfg-default.json"
#   期望：strm_cleanup_sidecars=false
```

### 5.2 归一化冒烟：只认明确 true

```bash
post save_config '{"strm_cleanup_sidecars":"false"}' >/dev/null
get get_config | jq -r '.data.strm_cleanup_sidecars'      # 期望 false（字符串 "false" 不能开）
post save_config '{"strm_cleanup_sidecars":""}'      >/dev/null
get get_config | jq -r '.data.strm_cleanup_sidecars'      # 期望 false（空串不能开）
post save_config '{"strm_cleanup_sidecars":true}'    >/dev/null
get get_config | jq -r '.data.strm_cleanup_sidecars'      # 期望 true
```

### 5.3 关着时行为不变（**升级安全底线**）

```bash
post save_config '{"strm_cleanup_sidecars":false}' >/dev/null
# 在隔离目录造：1 个失效 .strm + 3 个侧车（影片.nfo/影片.srt/poster.jpg）
# 跑一次同步，期望：.strm 被删，**3 个侧车一个不少**
```

### 5.4 打开后：专属侧车跟着删，固定名留下

造这样一个隔离目录（全部 `touch -d '3 hours ago'`，无账本记录）：

```
影片.mkv.strm     ← 失效投影（本轮候选）
影片.nfo 影片.srt 影片-poster.jpg        ← 期望：删
poster.jpg fanart.jpg movie.nfo season01-poster.jpg   ← 期望：**不删**
```

```bash
ISO=/vol1/1000/媒体库/_iso_169          # 换成你的隔离目录
MID=iso169                              # 换成你的隔离映射 id
post save_config '{"strm_cleanup_sidecars":true}' >/dev/null
post strm_sync "{\"mapping_id\":\"$MID\"}" >/dev/null; sleep 30
ls "$ISO" | tee "$EVID/sidecar-after.txt"
#   期望：只剩 poster.jpg / fanart.jpg / movie.nfo / season01-poster.jpg
get strm_status | jq --arg m "$MID" '.data.cleanup_guard.mappings[$m]' | tee "$EVID/guard-169.json"
#   期望：held 为空（候选只有 1 个，远低于阈值）
# run-log 里应出现：连带清理侧车：删除 3，失败 0
```

> 若 `影片.mkv.strm` 没有账本记录，base 会从磁盘名推（`.mkv` 在 `upload_media_extensions` 里 → 剥成 `影片`）。
> **如果推不出来（比如 `影片.xyz.strm`），侧车一个都不会删**——这是设计使然（宁可留残留，也不猜）。

### 5.5 同 base 护栏（最关键的一条）

```
影片.mkv.strm   ← 失效（要删）
影片.mp4.strm   ← 存活（属于另一个映射/或本轮仍有对应云端媒体）
影片.nfo / 影片.srt          ← 期望：**不删**（同 base 仍有存活）
影片.mkv.nfo                 ← 期望：删（完整名前缀，无歧义）
```

### 5.6 安全阀口径未被污染

```bash
ISO=/vol1/1000/媒体库/_iso_169
MID=iso169
# 造 20 个失效 .strm + 200 个侧车 → 同步
post strm_sync "{\"mapping_id\":\"$MID\"}" >/dev/null; sleep 30
get strm_status | jq --arg m "$MID" '.data.cleanup_guard.mappings[$m].held | {count, ratio}'
#   期望：count=20（不是 220）、ratio≈1.0（侧车不进分母）
ls "$ISO" | wc -l     # 期望：侧车全在（被拦时什么都不删）
```

### 5.7 收尾

```bash
post save_config '{"strm_cleanup_sidecars":false}' >/dev/null   # 验收完先关掉，等用户决定
```

---

## 6. 回滚

**判红**：打开后**误删了 `poster.jpg`/`fanart.jpg`/`movie.nfo`**（T3 场景）；同 base 存活时删了共用侧车（T4 场景）；关着却仍删了侧车（T5/T10 场景）；侧车删失败导致 `.strm` 没删（T6 场景）。

**最快回滚：只关开关**（不必回滚代码）：

```bash
post save_config '{"strm_cleanup_sidecars":false}'
```

要退回 1.6.8 代码：

```bash
BAK=$(cat /tmp/115-bak-169.txt)
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant

cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
cp -a "$BAK/server/store.js"  "$APP_DIR/server/store.js"
chown root:root "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
chmod 744 "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"
sha256sum "$APP_DIR/server/server.js" "$APP_DIR/server/store.js"   # 期望回到 6121a4ec… / fc632f08…
# 旧版不认 strm_cleanup_sidecars 这个键，留在 config 里无副作用（无类型校验，忽略即可）

docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

---

## 7. 测试结果（本地已跑）

```
node --check server.js / store.js / main.js              OK
tests/sidecar-cleanup.test.js（1.6.9 专项）               12 pass / 0 fail
  T1  同名侧车 .nfo/.srt/.jpg 随媒体删（3 个全删）
  T2  带媒体名后缀刮削 -poster/-fanart/-thumb 也删
  T3  固定名 poster/fanart/backdrop/folder/movie.nfo/tvshow.nfo/season01(-poster) 一个都不删
  T3b 媒体本身叫 poster.mkv 时 poster.jpg 仍不删（固定名优先），poster.nfo 照删
  T4  同 base 仍有存活投影：影片.nfo/.srt 不删，影片.mkv.nfo / 影片.mkv-poster.jpg 删
  T5  开关缺省(false)：侧车一个都不动、.strm 照删
  T6  侧车 unlink EACCES：.strm 照删、sidecars_errors=1、不抛异常
  T7  安全阀触发：媒体与侧车都不删
  T8  200 侧车 + 20 媒体：held.count=20（口径未被污染）
  T9  无账本 + .xyz.strm（推不出 base）：侧车一个都不删
  T10 显式 false 与缺省 false：剩余文件集合/删除顺序/计数完全一致（升级安全）
  T11 双扩展名 影片.mkv.strm 删掉时能命中 影片.nfo（账本优先）
全量回归：cleanup-guard 14/0、config-whitelist 5/0、d13 10/0、delete-intent 18/1（存量 T6）、
p0-cid-cache 11/0、resolve-failure 6/0、shadow-integration 5/0、shadow-unit 19/0、
sidecar-cleanup 12/0、state-machine 9/0、watcher-inode 7/0
```

`delete-intent` 的 `T6 _processTombstone` 是**存量失败**（1.6.3 根目录守卫引起，1.6.8 同样 `18/1`）。**看到红不要停手。**

---

## 8. 设计要点（实现里已写注释，这里给排查用）

1. **先删侧车 → 再删 `.strm`**：反过来的话，侧车删失败后文件名线索消失 → 永久残留；先删侧车失败时 `.strm` 还在，下一轮会重试。
2. **base 推导优先账本**（`record.name` 是云端真实文件名），其次从磁盘名剥（去掉 `.strm` 再剥一层媒体扩展名）；**推不出来返回空 → 一个侧车都不删**。
3. **同 base 存活护栏**：该目录里除本轮候选外的 `.strm` 会被收集成"存活 base 集合"，命中则 base 级匹配一律跳过，只允许"完整媒体名前缀"匹配。
4. **固定名优先**：`FIXED_SCRAPE_NAMES` 命中直接跳过——即使媒体本身叫 `poster`。
5. **侧车不进账本**：`strm_records` 只记 `.strm`；删侧车不写意图、不动账本（代码里有注释说明，别后人误加"先记账"）。
6. **口径不变**：安全阀的分子分母仍只数媒体 `.strm`（T8 锁住）。

---

## 9. 流程约束

1. **不 push、不发布远端 `main`**；先在 NAS 上验，通过后由用户决定。
2. 部署后处于"本地哈希 ≠ 远端清单"状态 → **期间不要点「检查功能更新」**。
3. 本版**不做 UI**：开关只能通过 `post save_config` 或直接改配置文件；如需 UI 勾选框，另起一版并重新给审计锚点方案。

---

## 10. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间（本地/UTC） | |
| 投递前 sha256（server.js / store.js） | 应然 `6121a4ec…` / `fc632f08…` / 实测： |
| 投递后 sha256（server.js / store.js） | 应然 `7c6723d7…` / `4e305e55…` / 实测： |
| `sha256sum -c` 16/16 OK | |
| 重启后 60s 哈希未变 | |
| 5.1 默认 `false` | |
| 5.2 `"false"`/`""` 不能开启、`true` 能开启 | |
| 5.3 关着时侧车一个不少 | |
| 5.4 打开后：3 个专属侧车删、4 个固定名留下 | |
| 5.5 同 base 存活：`影片.nfo` 留、`影片.mkv.nfo` 删 | |
| 5.6 `held.count=20`（口径未污染） | |
| 5.7 验收后已关回 `false` | |
| 回滚？ | 否 / 是（原因：） |