# 115 网盘助手 1.6.10 部署单（固定名刮削件「目录空了才删」· 仍默认关）

> **只改一个文件**：`server/server.js`（6 个 hunk，`+140 / −1`）。`store.js` / `main.js` / UI **一律不动**，**0 个新配置键**。
> 交付物：`generated/115pan-fix-1.6.10.patch`（正/反向已验证）、`generated/115pan-1.6.10-checksums.txt`、`tests/fixed-scrape-cleanup.test.js`（10 条）。
>
> ⚠️ **与 1.6.9 的语义差异（有意变更，别当 bug）**：
> 1.6.9 里"媒体删完后 `poster.jpg`/`fanart.jpg`/`movie.nfo` 一律留着"；
> **1.6.10 起，只有在「该目录含子树已经一个媒体都不剩」时才删**。
> 因此 1.6.9 部署单 §5.4 的期望（"4 个固定名全留"）**在本版作废** —— 那个场景现在会删掉它们，属于正确行为。

---

## 0. 这一版做了什么

| # | 改点 |
| --- | --- |
| 1 | 连带清理侧车之后增加**收尾阶段**：对本轮"确实删过 `.strm`"的目录做判定 |
| 2 | 判定 = **该目录及其所有子目录**里还有没有媒体；只要还剩 1 个就**一个固定名都不删** |
| 3 | 「媒体」= `.strm` 投影 **或** 真实媒体文件；扩展名用 **`配置 ∪ 内置 27 项超集`**（配置被裁过也不漏算） |
| 4 | 固定名白名单复用 `FIXED_SCRAPE_NAMES`（`poster/fanart/backdrop/folder/season*/movie.nfo/tvshow.nfo`，`.jpg|.png`）；只删**本层**，不递归、不删目录 |
| 5 | **fail-closed**：`readdir`/`lstat` 失败、符号链接、超深度(6)/超条目(20000) —— 一律当作"还有媒体"→ 不删 |
| 6 | 计数 `fixed_scrapes_removed` / `fixed_scrapes_errors`（不进 job 字段、不进安全阀口径） |
| 7 | 告警：单轮 **>20 个目录** 或 **>50 个文件** → 一条 WARN（不拦截） |
| 8 | 仍挂在 `strm_cleanup_sidecars` 下（**开关关着 = 与 1.6.9 完全一致**） |

---

## 1. 文件清单与门禁

| # | 相对路径 | 绝对路径 | 期望 sha256 | 期望 size |
| --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `c7dac45c833f164c6e045a3c3baf21a0e5f008a2355281c537d4849e6db5f7c2` | `300049` |

**门禁（现场必须仍是 1.6.9）**：

| 文件 | 1.6.9 的 sha256 | 1.6.9 的 size |
| --- | --- | --- |
| `server/server.js` | `7c6723d788702e7e40c5aad3f0750963e2eef5878bb85d55a85d0b4b6144324d` | `292798` |
| `server/store.js` | `4e305e55ef56e2a6ae3502858fb570b7eb30a6ed9f84c483bca705efdd467455` | `16700` |

> `store.js` 本版**不动**，只做校验：若它不是 `4e305e55…`，说明 1.6.9 没上完 → 停。

### 1.1 助手

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.10
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
```

---

## 2. 前置校验

```bash
CK=/path/to/115pan-1.6.10-checksums.txt

sha256sum "$APP_DIR/server/server.js" | tee "$EVID/pre-sha.txt"
#   期望 7c6723d7… / 292798
sha256sum "$APP_DIR/server/store.js"
#   期望 4e305e55… / 16700（本版不动）

stat -c '%n size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js" "$APP_DIR/server/store.js" "$APP_DIR/server/main.js"
#   期望：292798 / 16700 / 33344，root:root 744

cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -vE '^server/server\.js' | grep -v ': OK$'
#   期望：无输出

get strm_job | jq -c '.data.job | {state}'
#   期望：空闲
```

---

## 3. 备份 + 投递 + 三段校验

```bash
TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-1610-$TS"; mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js" "$BAK/server/server.js"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/server/server.js" | tee "$BAK/SOURCE.sha256"
echo "$BAK" | tee /tmp/115-bak-1610.txt

cp -a /path/to/server.js "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"
chmod 744 "$APP_DIR/server/server.js"
node --check "$APP_DIR/server/server.js" && echo "SYNTAX-OK"

sha256sum "$APP_DIR/server/server.js"      # 期望 c7dac45c… / 300049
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
sha256sum "$APP_DIR/server/server.js"      # 期望仍是 c7dac45c…

cat > "$DATA_DIR/patches/current.json" <<EOF
{ "version": "1.6.10", "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)", "files": ["server/server.js"], "source": "manual-install" }
EOF

get get_config | jq -r '.data.function_version'          # 期望 1.6.10
get get_config | jq -r '.data.strm_cleanup_sidecars'     # 期望 false（沿用 1.6.9 的上次值）
```

---

## 5. 验收

> 全部在**隔离映射 / 隔离目录**上做。设 `ISO=/vol1/1000/媒体库/_iso_169`、`MID=iso169`（换成你自己的）。

### 5.1 关着时行为不变（升级安全底线）

```bash
post save_config '{"strm_cleanup_sidecars":false}' >/dev/null
# 造：ISO/a/影片.strm（失效）+ ISO/a/poster.jpg + ISO/a/影片.nfo
post strm_sync "{\"mapping_id\":\"$MID\"}" >/dev/null; sleep 30
ls "$ISO/a"
#   期望：只剩 poster.jpg 和 影片.nfo（.strm 删了，侧车与固定名都不动）
```

### 5.2 打开后：目录真的空了 → 固定名删

```bash
post save_config '{"strm_cleanup_sidecars":true}' >/dev/null
ls "$ISO/a"      # 先确认只有 poster.jpg（1.6.10 之前的残留）
post strm_sync "{\"mapping_id\":\"$MID\"}" >/dev/null; sleep 30
ls "$ISO/a"
#   说明：本目录没有任何 .strm 了，本轮也没有"删除动作" → 不会触发（见 F3）
#   要触发必须"本轮真删了 .strm"，见 5.3
```

### 5.3 核心 case：本轮删掉最后一个 `.strm` → 固定名一起清

```bash
mkdir -p "$ISO/b"
printf 'x\n' > "$ISO/b/影片.strm";   touch -d '3 hours ago' "$ISO/b/影片.strm"
for n in poster.jpg fanart.jpg movie.nfo season01-poster.jpg; do
  printf 'x\n' > "$ISO/b/$n"; touch -d '3 hours ago' "$ISO/b/$n"
done
post strm_sync "{\"mapping_id\":\"$MID\"}" >/dev/null; sleep 30
ls "$ISO/b"
#   期望：空目录（4 个固定名 + .strm 都没了；目录本身保留）
ls -d "$ISO/b"      # 期望：目录还在
```

### 5.4 **最关键**：剧集根有固定名、媒体在季目录里 → 根固定名不删

```bash
mkdir -p "$ISO/c/Season 01"
printf 'x\n' > "$ISO/c/extra.strm";            touch -d '3 hours ago' "$ISO/c/extra.strm"
printf 'x\n' > "$ISO/c/poster.jpg";            touch -d '3 hours ago' "$ISO/c/poster.jpg"
printf 'x\n' > "$ISO/c/tvshow.nfo";            touch -d '3 hours ago' "$ISO/c/tvshow.nfo"
printf 'x\n' > "$ISO/c/Season 01/E01.strm";    touch -d '3 hours ago' "$ISO/c/Season 01/E01.strm"
post strm_sync "{\"mapping_id\":\"$MID\"}" >/dev/null; sleep 30
ls "$ISO/c"
#   期望：poster.jpg、tvshow.nfo、Season 01 都还在（extra.strm 被删）
#   ⚠️ 若 poster.jpg / tvshow.nfo 被删 → 说明递归判定失效，立刻回滚
```

> 说明：本卡的同步会把 `Season 01/E01.strm` 也当成失效候选（云端目录里没有它），
> 若它被删了，本卡就测不出递归。**做这一卡前先把该映射的云端内容对上**，或改用"把 E01.strm 归属到另一个映射"的方式（真机上等价做法：把 `Season 01/` 放进另一个已启用的映射覆盖范围）。

### 5.5 真实媒体文件也算 → 固定名不删

```bash
mkdir -p "$ISO/d"
printf 'x\n' > "$ISO/d/影片.strm";  touch -d '3 hours ago' "$ISO/d/影片.strm"
printf 'x\n' > "$ISO/d/影片.mkv";   touch -d '3 hours ago' "$ISO/d/影片.mkv"
printf 'x\n' > "$ISO/d/poster.jpg"; touch -d '3 hours ago' "$ISO/d/poster.jpg"
post strm_sync "{\"mapping_id\":\"$MID\"}" >/dev/null; sleep 30
ls "$ISO/d"
#   期望：影片.mkv 与 poster.jpg 都还在（.strm 被删）
```

### 5.6 汇总与告警

```bash
grep -c '固定名清理' "$DATA_DIR/run-log.ndjson" 2>/dev/null || true
#   期望：能看到 "固定名清理：删除 N，失败 0（涉及 M 个目录）"
#   若一次性涉及 >20 个目录 或 >50 个文件，会额外出现 "数量偏多…请检查映射路径与挂载状态"
```

### 5.7 收尾

```bash
post save_config '{"strm_cleanup_sidecars":false}' >/dev/null   # 验收完关回去，等用户决定
```

---

## 6. 回滚

**判红**（任一即回滚）：
- 5.4 里 `poster.jpg` / `tvshow.nfo` 被删（递归判定失效，**最严重**）；
- 5.5 里 `poster.jpg` 在真实 `.mkv` 还在时被删（超集失效）；
- 5.1 开关关着却删了固定名；
- 大量目录同时被清空封面（>20 个目录，说明映射/挂载异常）。

**先试最轻的回滚**：

```bash
post save_config '{"strm_cleanup_sidecars":false}'
```

要退到 1.6.9 代码：

```bash
BAK=$(cat /tmp/115-bak-1610.txt)
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant

cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"; chmod 744 "$APP_DIR/server/server.js"
sha256sum "$APP_DIR/server/server.js"      # 期望回到 7c6723d7… / 292798

docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

---

## 7. 测试结果（本地已跑）

```
node --check server.js / store.js / main.js            OK
tests/fixed-scrape-cleanup.test.js（1.6.10 专项）      10 pass / 0 fail
  F1  删掉最后一个媒体 → 本层 4 个固定名全删，目录保留
  F2  目录还剩一个媒体（别的映射）→ 固定名一个都不删
  F3  只有固定名、本轮没删过 → 不触发
  F4  剧集根层无 .strm、媒体在 Season 01 → 根 poster.jpg/tvshow.nfo 不删（核心）
  F5  还剩真实媒体 .mkv → 固定名不删
  F5b 配置只留 .mkv、目录有 .avi → 仍算媒体（超集）
  F6  开关 false → 固定名一个都不动
  F7  子目录 readdir EACCES → fail-closed 不删 + errors 计数
  F8  固定名 unlink EACCES → 其余照删、errors=1、不抛
  F9  安全阀触发 → 媒体/侧车/固定名都不删

【变异验证】把 _subtreeHasMedia 临时改成"不进子目录"后重跑：F4 与 F7 立即失败（8 pass / 2 fail），
           还原后恢复 10/0 —— 证明 F4 确实能抓住"非递归"回归。

全量回归：cleanup-guard 14/0、config-whitelist 5/0、d13 10/0、delete-intent 18/1（存量 T6）、
fixed-scrape-cleanup 10/0、p0-cid-cache 11/0、resolve-failure 6/0、shadow-integration 5/0、
shadow-unit 19/0、sidecar-cleanup 12/0、state-machine 9/0、watcher-inode 7/0
```

> 为了让 1.6.9 的 `T3/T3b` 继续成立（它们验证"同名侧车规则不碰固定名"），
> 用例里加了一个"存活媒体"把 1.6.10 的收尾隔离掉——否则目录真的空了，固定名被 1.6.10 正当地删掉，
> 那两个用例就会误报。**这是测试适配，不是行为妥协。**

---

## 8. 实现要点（排查用）

1. **递归判定**：`_subtreeHasMedia(dir, mediaExt, depth, budget)`，遇媒体即 `true`（提前返回）。
2. **fail-closed**：`readdir`/`lstat` 抛错、符号链接、超深度/超条目 → `true`。
   `⚠️ 这与安全阀状态文件的 fail-open 相反，两个都对：安全阀怕卡死，固定名判定怕误删。`
3. **超集**：`new Set([...DEFAULT_MEDIA_EXT_SUPERSET, ...mediaExts])`（27 项 ∪ 用户配置）。
4. **触发**：只有 `touchedDirs`（本轮真删成功过 `.strm` 的目录）才判定；取消时整段跳过。
5. **只删本层**：`_removeFixedScrapes(dir, ctx)` 不递归、不删目录、失败只计数。
6. **口径不变**：固定名不进安全阀分子分母，也不进 job 字段。

---

## 9. 流程约束

1. **不 push、不发布远端 `main`**；NAS 验通过后由用户决定。
2. 部署后"本地哈希 ≠ 远端清单" → **期间不要点「检查功能更新」**。
3. 仍**不做 UI**：开关只能 `post save_config` / 改配置文件。

---

## 10. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间（本地/UTC） | |
| 投递前 sha256（server.js） | 应然 `7c6723d7…` / 实测： |
| 投递后 sha256（server.js） | 应然 `c7dac45c…` / 实测： |
| `sha256sum -c` 16/16 OK | |
| 重启后 60s 哈希未变 | |
| 5.1 关着时不删固定名 | |
| 5.3 目录空了 → 4 个固定名删、目录保留 | |
| 5.4 剧集根封面**未**被删（核心） | |
| 5.5 真实 .mkv 在场 → 封面未删 | |
| 5.6 汇总日志/告警符合预期 | |
| 5.7 已关回 false | |
| 回滚？ | 否 / 是（原因：） |
