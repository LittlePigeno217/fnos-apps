# 115 网盘助手 1.6.7 部署单（缺陷 13：陈旧 watcher 误报 + 自清理标记可重入）

> **只改一个文件**：`fnos/app/server/server.js`（1.6.6 → 1.6.7）。
> diff：**3 个 hunk，`+18 / −7`**；其中 **C 占 2 个 hunk、E 占 1 个 hunk**，可分别回滚。
> 交付物：`generated/115pan-fix-1.6.7.patch`（正/反向已验证）、`generated/115pan-1.6.7-checksums.txt`、`tests/watcher-inode.test.js`（7 条新断言）。
> **前置**：本单必须在 **1.6.6 验收通过之后**再执行（补丁基线是 1.6.6 的 `server.js`）。

---

## 0. 改了什么

| # | hunk | 改点 | 修的是什么 |
| --- | --- | --- | --- |
| **C1** | 1 | `_openWatcher` 记下打开时的 `dev:ino` | `fs.watch` 跟 inode 走、路径不跟；改名后陈旧 watcher 仍以**旧路径**上报事件 |
| **C2** | 2 | `_onWatchEvent` 里 `statSync(dir)` 比对 `dev:ino`，失配即**丢弃事件**（并等下一轮 `syncWatchTargets` 关掉它） | 从源头消灭"旧路径上报" |
| **E** | 3 | `_consumeSelfUnlink` 从"消费即删"改为"TTL（15s）内可重入" | 同一 inode 上可能挂两个 watcher，一次 `unlink` 两个事件，一次性标记**必漏一个** |

**没做**：A（跳过 `*.old`，治标且会关掉整个自清理豁免）、B（`no_local_record` 静默，回归 P0-5 的"删了又回来"）、D（每轮校验所有 watcher 的 inode，745 目录/10s ≈ 74 stat/s，比 C 贵 3 个数量级）。

**回滚粒度**：C = hunk 1+2；E = hunk 3。`patch -R` 时用 `--merge`/`filterdiff` 只回退某个 hunk，或直接用手工回退（两个改点各自独立、互不依赖）。

---

## 1. 需要投递的文件

| # | 相对路径 | 绝对路径 | 期望 sha256 | 期望 size | 权限/属主 |
| --- | --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `d17d64cf8951c110bf894332f99671fe300b17a6c8dab8b0ed424aa078ae8b29` | `271034` | `root:root` `744` |

另需写入 `<DATA_DIR>/patches/current.json`（见 §4.4）。其余 15 个文件不动（`www/index.html` 仍 `216c221e…`）。

### 1.1 助手（每个 shell 会话先粘）

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock     # 注意：@appcenter
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.7
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
cfgv(){ get get_config | jq -r ".data.$1"; }
rloggrep(){ cat "$DATA_DIR/run-log.ndjson" 2>/dev/null | jq -r 'select((.x//"")|test($kw)) | "\(.t) \(.y) \(.x)"' --arg kw "$1" 2>/dev/null; }
```

---

## 2. 前置校验（任一不过就停）

```bash
CK=/path/to/115pan-1.6.7-checksums.txt

# 2.1 门禁：现场必须是 1.6.6
sha256sum "$APP_DIR/server/server.js"
#   期望：dcdd8965e2db3672e87c8b2751bbad205aded637e7f01931bf44e42f9d3d02d8
stat -c 'size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js"
#   期望：size=269772 owner=root:root mode=744

# 2.2 其余 15 个文件与 1.6.7 清单一致
cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -v '^server/server.js' | grep -v ': OK$'
#   期望：无输出

# 2.3 现场空闲
get strm_job | jq -c '.data.job | {state,queue}'; get upload_status | jq -c '.data | {active,pending}'
```

> 若门禁不是 `dcdd8965…`：说明 1.6.6 没上/被回滚了。**此时不要打本补丁**（补丁基线是 1.6.6），改为"1.6.6 + 1.6.7 顺序应用"或等主持人协调合并重出。

---

## 3. 备份 + 投递 + 三段校验

```bash
TS=$(date +%Y%m%d-%H%M%S); BAK="$DATA_DIR/patches/backup/manual-$TS"; mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js"      "$BAK/server/server.js"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/server/server.js" | tee "$BAK/SOURCE.sha256"    # 期望 dcdd8965…
echo "$BAK" | tee /tmp/115-bak-167.txt

cp -a /path/to/server.js "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"; chmod 744 "$APP_DIR/server/server.js"
node --check "$APP_DIR/server/server.js" && echo "SYNTAX-OK"

sha256sum "$APP_DIR/server/server.js"        # 期望 d17d64cf…
stat -c 'size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js"   # 期望 271034 root:root 744
cd "$APP_DIR" && sha256sum -c "$CK"          # 期望 16/16 OK
```

---

## 4. 重启（docker，不叫用户点界面）

```bash
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli stop p115assistant; sleep 2; /usr/trim/bin/appcenter-cli start p115assistant'
```

> `stop`/`start` 必须在同一个容器同一条 `sh -c`（`--rm` 会在 stop 后销毁容器）；无 `restart` 子命令；禁 `kill -9`。

### 4.1 段校验（3）工作树静止

```bash
sleep 60; sha256sum "$APP_DIR/server/server.js"    # 期望仍是 d17d64cf…
```

### 4.2 只读存档 config + 写 current.json

```bash
mkdir -p "$BAK/after"
cp -a "$DATA_DIR/p115assistant_config.json" "$BAK/after/p115assistant_config.json"
sha256sum "$DATA_DIR/p115assistant_config.json" | tee "$BAK/after/p115assistant_config.sha256"

cat > "$DATA_DIR/patches/current.json" <<EOF
{
  "version": "1.6.7",
  "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "files": ["server/server.js"],
  "source": "manual-install"
}
EOF
get get_config | jq -r '.data.function_version'    # 期望 1.6.7
```

---

## 5. 验收（三条，全部只碰隔离映射与测试目录）

> 前置：沿用阶段 9 的隔离映射 `p9-iso`（source=`测试触发链`，target=`/vol1/1000/媒体库/_iso_p9`），或新造一个同构的探针映射。**不要在生产 `Strm` 树里做。**

### 5.1 对照：正常删除仍必须落意图/墓碑（证明 E1 没被弄哑）

```bash
MEDIA=/vol1/1000/媒体库
T=3515773356727076347
ISO=$MEDIA/_iso_p167
mkdir -p "$ISO" "$MEDIA/_p167src"
printf 'x' > /dev/null
# ① 造一个测试媒体并上传（upload_once 会按 source 末级名在云端建 _p167src/ 副本，属正常）
dd if=/dev/urandom of="$MEDIA/_p167src/p167-a.mp4" bs=1024 count=16 status=none
post upload_once "$(jq -nc --arg s "$MEDIA/_p167src" --arg cid "$T" --arg tp "/测试触发链" \
  '{source:$s,target_cid:$cid,target_path:$tp}')" >/dev/null
sleep 30
# ② 建隔离映射 + 同步
post save_strm_mapping "$(jq -nc --arg cid "$T" \
  '{id:"p167-iso",name:"校验-p167",source_cid:$cid,source_name:"/媒体库/已整理/测试触发链",target_dir:"/vol1/1000/媒体库/_iso_p167",enabled:true}')" | jq -c '.success'
post strm_sync '{"mapping_id":"p167-iso"}' >/dev/null; sleep 20
ls "$ISO" | grep -c 'p167-a.strm'          # 期望 1
# ③ 打开开关，让它进入"真断言"状态
post save_config '{"strm_reverse_delete":true}' >/dev/null; sleep 20
# ④ 正常删除（有记录、有坐标）→ 必须落一条 source=watch 的意图
P=$ISO/p167-a.strm
BEFORE=$(jq -r '.entries|length' "$DATA_DIR/strm_delete_intents.json")
rm -f "$P"                                  # 单文件删除，别 rm -rf
sleep 5
AFTER=$(jq -r '.entries|length' "$DATA_DIR/strm_delete_intents.json")
echo "intents $BEFORE -> $AFTER"            # 期望 +1
jq -r --arg p "$P" '.entries[$p] | {source,state,armed}' "$DATA_DIR/strm_delete_intents.json"
#   期望：source=watch（不是 watch-unresolved），state=pending/deleted，armed 见下
rloggrep '反向删除：删除 1 个媒体' | tail -3   # 开关 ON 时会真删云端 → 这是"E1 没哑"的直接证据
```

> 这一步会**真的把 `p167-a.mp4` 删进回收站**（仅测试目录内、仅此一个文件）。做完后 `post save_config '{"strm_reverse_delete":false}'` 并去网页端回收站恢复它（或直接留作已删）。

### 5.2 本次缺陷的复现用例（1.6.7 必须不再报 `no_local_record`）

```bash
MEDIA=/vol1/1000/媒体库
ISO=$MEDIA/_iso_p167
T=3515773356727076347
# ① 再造一个媒体，同步出 .strm（开关先关，避免这轮真删）
post save_config '{"strm_reverse_delete":false}' >/dev/null
dd if=/dev/urandom of="$MEDIA/_p167src/p167-b.mp4" bs=1024 count=16 status=none
post upload_once "$(jq -nc --arg s "$MEDIA/_p167src" --arg cid "$T" --arg tp "/测试触发链" \
  '{source:$s,target_cid:$cid,target_path:$tp}')" >/dev/null
sleep 30
post strm_sync '{"mapping_id":"p167-iso"}' >/dev/null; sleep 20
ls "$ISO" | grep -c 'p167-b.strm'          # 期望 1

# ② 复现 9-7 的形态：改名 + 同名重建（陈旧 watcher 会出现）
mkdir -p "$ISO/deepB"
cp -a "$ISO/p167-b.strm" "$ISO/deepB/p167-b.strm"
#    为了让 deepB/ 有账本记录，跑一次同步（云端的 _p167src 副本会带来额外 .strm，属正常）
post strm_sync '{"mapping_id":"p167-iso"}' >/dev/null; sleep 20
jq -r --arg p "$ISO/deepB/p167-b.strm" '[to_entries[]|select(.value.path==$p)]|length' \
  "$DATA_DIR/p115assistant_strm_records.json"     # 需要 >=1 才算"有记录"；若为 0 见 §5.3 备注
mv "$ISO/deepB" "$ISO/deepB.old" && mkdir -p "$ISO/deepB"

# ③ 跑同步 → walkRemove 会删 deepB.old/p167-b.strm（这就是 9-7 的触发点）
BEFORE=$(jq -r '.entries|length' "$DATA_DIR/strm_delete_intents.json")
post strm_sync '{"mapping_id":"p167-iso"}' >/dev/null; sleep 25
AFTER=$(jq -r '.entries|length' "$DATA_DIR/strm_delete_intents.json")
echo "intents $BEFORE -> $AFTER"
rloggrep '云端坐标解析失败' | tail -5        # 期望：**零行**（1.6.6 及以前会出现 no_local_record）
rloggrep '删除失效 STRM' | tail -3           # 期望：有 deepB.old 那一条（说明清理确实发生了）
```

**通过判据**：③ 之后 **没有** `云端坐标解析失败（no_local_record）` 的 WARN、`intents` 不因这次清理增长、`删除失效 STRM` 正常出现。

### 5.3 备注（如果 §5.2 第 ② 步的 records 为 0）

说明这轮同步没把 `deepB/p167-b.strm` 记进账本（例如云端 `_p167src` 副本导致 expectedByRel 里没有这个路径）。此时用**阶段 9 的现成资产**复核更快：直接看 9-7 之后有没有再出现过同类 WARN（`rloggrep 'cloud坐标解析失败'`），并确认 `watching` 数组里不再长期同时存在 `deepB` 与 `deepB.old`：

```bash
get strm_delete_status | jq -r '.data.watching[].dir' | grep -E 'deepB(\.old)?$' | sort -u
```

---

## 6. 9-6 到底是 M1 还是 M2 —— **判定结论：都不是，是 M0（同轮重建后被 `exists` 提前拦下）**

> 结论先行：**9-6 没有"擦过真删"。** 它既不是"标记兜住了"（M1），也不是"碰巧不出错"（M2），而是第三种、也是唯一安全的一种：**那条事件对应的文件在同一次同步里被重新写回来了，`_handleSettledPath` 第一步 `if (exists) return;` 直接退出。**

### 6.1 推理链（只依赖代码与已报事实）

1. 9-6 走的是 `dismiss`：**云端 `p9-a.mp4` 还在** → 本轮 `expectedByRel` 含 `p9sub/deepA/p9-a.strm` → **写阶段会把它重新生成**（`_runStrmMapping` 第 3 步在第 4 步 walkRemove 之前）；
2. `deepA.old/p9-a.strm` 的删除发生在第 4 步（日志 `06:05:10 删除失效 STRM`），而 `deepA/p9-a.strm` 已经被写回（他们是删完之后 `find … p9-a.strm` = 1，这就是证据）；
3. 陈旧 watcher 上报的路径是 `deepA/p9-a.strm`（不带 `.old`）—— **与"写回"事件是同一个 key**，两个事件被**同一个 300ms 防抖计时器合并**；
4. 计时器到点时文件**存在** → `_handleSettledPath` 第 1370-1373 行 `if (exists) return;` → 既不落意图、也不建墓碑、也不发 WARN；
5. 另一侧 `.old` 路径的事件由 `noteSelfUnlink` 兜住（那条路径确实被登记过）。

所以 9-6 是干净的，且**与"记录还在"（M2 的前提）无关** —— 即使在 M2 的判定顺序上，文件存在这一步就已经返回了。

### 6.2 M2（会真删）需要的同时条件 —— 9-6 一条都不满足

| 条件 | 9-6 | 说明 |
| --- | --- | --- |
| 陈旧路径对应的文件在 settle 时**不存在** | ❌（被重建了） | 云端媒体还在 → 必然重建 |
| 该路径**没有** self-unlink 标记 | ✅ | 但被上一条挡住 |
| `_lookupTrackedEntry(旧路径)` 能拿到坐标 | ✅（records 还在） | 正是"看起来危险"的地方 |
| 开关 ON | ✅ | — |

**真正会真删的组合**（1.6.7 之前）是：旧路径的文件**不被重建**（云端媒体已不在），**且**记录还没被本轮第 5 步清掉。而第 5 步只清**本映射**的记录，所以这种组合要么是「**多个映射共用同一输出目录**」（记录属于别的映射 → 不会被本轮的清理删掉），要么是「本轮在第 4 步之后被取消/异常提前返回」。→ 这两类场景在 1.6.7 的 C 之后**都不再成立**（事件在入口就被 inode 校验丢弃）。

### 6.3 让运维复核历史的两条命令（只读，10 秒）

```bash
DATA_DIR=/vol1/@appdata/p115assistant
# ① 2026-12-03 06:04:45–06:05:30 窗口里，有没有"来源 watch"的意图记录
awk '/"t":"06:0[45]:/' "$DATA_DIR/run-log.ndjson" 2>/dev/null | grep -c '已记录删除意图.*watch' 
#   期望：0（若 >0 → 9-6 确实进过 E1 分支，需要回看当时 tombsones）

# ② 同窗口有没有真的调过云端删除
awk '/"t":"06:0[45]:/' "$DATA_DIR/run-log.ndjson" 2>/dev/null | grep -c '反向删除：删除 1 个媒体'
#   期望：0（若 >0 → 9-6 真的删过云端，属 P0 级事故，立刻回报）
```

> 这两条只读 run-log，不改任何东西。**若两条都是 0（预期），则 9-6 = M0，没有惊险擦过真删。**

---

## 7. 回滚

**判红**：正常删除 `.strm` 后**不再**落 `watch` 意图 / 不再建墓碑（说明 C 拦过头，E1 哑了）；或 `watching[]` 里出现长期不可用的目录；或 `intents` 出现 `watch-unresolved` 之外的异常增长。

```bash
BAK=$(cat /tmp/115-bak-167.txt)
# ① 停
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant
# ② 还文件（回 1.6.6）
cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"; chmod 744 "$APP_DIR/server/server.js"
sha256sum "$APP_DIR/server/server.js"      # 期望 dcdd8965…
# ③ 还 current.json
cp -a "$BAK/current.json" "$DATA_DIR/patches/current.json" 2>/dev/null || true
# ④ 起
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

**只回滚 E（保留 C）**：手工把 `_consumeSelfUnlink` 恢复成"命中即 `clearTimeout + delete`"（3 行），其余不动；反之只回滚 C 就删掉 `_onWatchEvent` 开头的 inode 校验块并恢复 `_openWatcher` 的闭包签名。

---

## 8. 测试结果（本地已跑）

```
node --check server.js                        OK
tests/watcher-inode.test.js（新增 1.6.7 专项） 7 pass / 0 fail
  C1 陈旧 watcher（路径已不存在）→ 事件被丢弃
  C2 改名+同名重建（inode 变）→ 事件被丢弃；重开 watcher 后事件照常
  C3 正常删除 → 仍落 source=watch 意图        ← 反向断言（防拦过头）
  C4 开关 ON 时正常删除 → 仍建 armed 墓碑     ← 反向断言
  E1 同路径重复事件（双 watcher）都豁免
  E2 TTL 到期后不再豁免
  E3 clearSelfUnlink 后立即失效
tests/p0-cid-cache.test.js（1.6.6）           11 / 0
config-whitelist 5/0   d13-e1-e2 10/0   delete-intent 18/1（存量 T6）
resolve-failure-visibility 6/0   shadow-integration 5/0
shadow-unit 19/0      state-machine 9/0
```

`delete-intent` 的 `T6 _processTombstone` 是**存量失败**（1.6.3 根目录守卫引起），把 `server.js` 换回 1.6.6 原件跑同一用例同样 `18/1`。**看到这条红不要停手。**

---

## 9. 流程约束

1. **不 push、不发布远端 `main`**：先在 NAS 真机校验，通过后由用户决定。
2. 部署后处于"本地哈希 ≠ 远端清单"状态 → **期间不要点「检查功能更新」**。
3. 本单**必须在 1.6.6 之后**执行；若 1.6.6 被回滚，先恢复 1.6.6 再打本补丁（补丁基线是 1.6.6 的 `server.js`）。

---

## 10. 部署记录

| 项 | 值 |
| --- | --- |
| 投递时间（本地/UTC） | |
| 投递前 `server.js` sha256 | 应然 `dcdd8965…` / 实测： |
| 投递后 `server.js` sha256 | 应然 `d17d64cf…` / 实测： |
| `sha256sum -c` 16/16 OK | |
| 重启方式 / 60s 后哈希未变 | |
| 5.1 正常删除 → `source=watch` 意图 + `反向删除：删除 1 个媒体` | |
| 5.2 改名+重建后同步清理 → **无** `no_local_record` WARN、`intents` 不增 | |
| §6.3 两条历史复核（`watch` 意图计数 / 真删计数，期望都是 0） | |
| 回滚？ | 否 / 是（原因：） |
