# 115 网盘助手 1.6.6 部署单（P0 空 cid 落根 + 缓存失效 + P3 TTL）

> **本单只改一个文件**：`fnos/app/server/server.js`（1.6.5 → 1.6.6）。
> diff：**9 个 hunk，`+16 / −10`**（其中 10 行是带行内注释的说明性新增），每个 hunk 可独立回滚。
> 交付物：`generated/115pan-fix-1.6.6.patch`（正向 `patch -p1` / 反向 `patch -R -p1`，两向已验证）、`generated/115pan-1.6.6-checksums.txt`、`tests/p0-cid-cache.test.js`（11 条新断言）。
> **谁执行**：运维。写这份单的人没有连 NAS、没有部署。

---

## 0. 这一版改了什么（为什么值得上线）

| # | 改点 | 修的是什么 | 风险 |
| --- | --- | --- | --- |
| **P0-1** | `diskMkdir` 空 cid **直接拒绝**（不再 `String(data.cid \|\| "0")`） | 真机事故：脚本拿空 cid 调 `disk_mkdir`，在**用户云端根目录**建了 2 个空目录 | 低：只影响"本来就会建错地方"的调用 |
| **P0-2** | `diskMkdir` / `diskRename` / `diskDelete` 的 **失败路径也 `_invalidateBrowseCache()`** | "目录已存在 → 失败 → 列表仍是旧快照 → 取不到 cid → 再失败"的**死锁** | 低：失败时多清一次缓存 |
| **P0-3** | 上传路径 3 处 `target_cid \|\| "0"` 一并收紧：扫描跳过 / 保存拒绝 / 上传拒绝 | 映射缺 115 目录时会**静默上传到根目录** | 中低：缺 `target_cid` 的旧映射将**不再上传**（日志有 WARN） |
| **P3** | `_browseCache` 加 **90 秒 TTL**（`{items,at}`，不新增配置键） | 上传成功、反向删除成功后界面长期显示旧列表（这两条路径本来不刷缓存） | 低：只影响浏览接口的新鲜度 |

**没做的**（明确记录）：不做"同步前强制刷新"（同步不读该缓存，`server.js:4656` 注释已说明）；不做纯文案；**上传后/反向删除后补刷也没加**（依赖 90 秒 TTL，少改一处少一份风险）。

---

## 1. 需要投递的文件

`APP_DIR=/vol1/@appcenter/p115assistant`、`DATA_DIR=/vol1/@appdata/p115assistant`。

| # | 相对路径 | 绝对路径 | 期望 sha256 | 期望 size | 权限/属主 |
| --- | --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `dcdd8965e2db3672e87c8b2751bbad205aded637e7f01931bf44e42f9d3d02d8` | `269772` | `root:root` `744` |

另需写入 `<DATA_DIR>/patches/current.json`（见 §4.4）。其余 15 个运行时文件不动（`www/index.html` 仍为 `216c221e…`）。

---

## 1.1 本单用到的助手（每个 shell 会话先粘这一段）

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock     # 注意：@appcenter，不是 @appdata
DATA_DIR=/vol1/@appdata/p115assistant
APP_DIR=/vol1/@appcenter/p115assistant
EVID=/vol1/p115-test-evidence/deploy-1.6.6
mkdir -p "$EVID"
post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
```

---

## 2. 前置校验（任一不过就停）

```bash
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
CK=/path/to/115pan-1.6.6-checksums.txt

# 2.1 门禁：现场必须仍是 1.6.5
sha256sum "$APP_DIR/server/server.js"
#   期望：e74b3daaa4a78827c6f53e81163400a96b42a0fbc85b0e4d6f63b032a003d60c
stat -c 'size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js"
#   期望：size=268622 owner=root:root mode=744

# 2.2 其余 15 个文件与清单一致
cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -v '^server/server.js' | grep -v ': OK$'
#   期望：无输出

# 2.3 现场空闲
get strm_job | jq -c '.data.job | {state,queue}'
get upload_status | jq -c '.data | {active,pending}'
#   期望：job 为 null 或已终态、queue=0；active=false、pending=0
```

---

## 3. 备份 + 投递 + 三段校验

```bash
TS=$(date +%Y%m%d-%H%M%S)
BAK="$DATA_DIR/patches/backup/manual-$TS"
mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js"      "$BAK/server/server.js"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
sha256sum "$BAK/server/server.js" | tee "$BAK/SOURCE.sha256"   # 期望 e74b3daa…
echo "$BAK" | tee /tmp/115-bak-166.txt

# 3.1 落位
cp -a /path/to/server.js "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"
chmod 744       "$APP_DIR/server/server.js"
node --check    "$APP_DIR/server/server.js" && echo "SYNTAX-OK"

# 3.2 段校验（1）单文件身份
sha256sum "$APP_DIR/server/server.js"      # 期望 dcdd8965…
stat -c 'size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js"   # 期望 269772 root:root 744

# 3.3 段校验（2）全清单 16/16 OK
cd "$APP_DIR" && sha256sum -c /path/to/115pan-1.6.6-checksums.txt
```

---

## 4. 重启（docker，不要叫用户点界面）

```bash
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro \
  -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli stop p115assistant; sleep 2; /usr/trim/bin/appcenter-cli start p115assistant'
```

> `stop` 与 `start` 必须在**同一个容器**的同一条 `sh -c` 里（`--rm` 会在 stop 后销毁容器）；`appcenter-cli` 没有 `restart` 子命令；**禁止 `kill -9`**。

### 4.1 段校验（3）工作树静止

```bash
sleep 60
sha256sum "$APP_DIR/server/server.js"      # 期望仍是 dcdd8965…（变了 → 有人点了「检查功能更新」）
```

### 4.2 重启后立刻：只读存档 config

```bash
mkdir -p "$BAK/after"
cp -a "$DATA_DIR/p115assistant_config.json" "$BAK/after/p115assistant_config.json"
sha256sum "$DATA_DIR/p115assistant_config.json" | tee "$BAK/after/p115assistant_config.sha256"
stat -c 'size=%s mtime=%y' "$DATA_DIR/p115assistant_config.json" | tee -a "$BAK/after/p115assistant_config.sha256"
```

> 只读 `cp`，不要 `jq >` / `sed -i`。token 刷新会静默回写 config 且不留日志，这份存档是事后唯一能对点比对的依据。

### 4.3 确认进程已换代码

```bash
get get_config | jq -r '.data.function_version'    # 写完 current.json 后应显示 1.6.6
```

### 4.4 写 `patches/current.json`

```bash
mkdir -p "$DATA_DIR/patches"
cat > "$DATA_DIR/patches/current.json" <<EOF
{
  "version": "1.6.6",
  "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "files": ["server/server.js"],
  "source": "manual-install"
}
EOF
cat "$DATA_DIR/patches/current.json"
```

---

## 5. 验收：P0 三条（**必须全过**）

> 全程只用**云端测试目录** `测试触发链/`（cid `3515773356727076347`）里自己建的临时目录，测完删掉。**不要**对真实库做任何写操作。

### 5.1 P0-1：空 cid 必须被拒，且绝不落到云端根

```bash
# ① 不带 cid 调用
post disk_mkdir '{"name":"p166-probe"}' | tee "$EVID/p166-nocid.json"
#   期望：{"success":false,"message":"缺少父目录 cid（不允许默认建到云端根目录）"}

# ② 带空 cid
post disk_mkdir '{"cid":"","name":"p166-probe"}' | tee "$EVID/p166-emptycid.json"
#   期望：同上

# ③ 人工确认：115 网页端【根目录】下没有出现 p166-probe（这一步必须人看，disk_list 有缓存不能作证）
```

### 5.2 P0-2：失败路径刷缓存 → 死锁解开（**这条是本次的核心验收**）

```bash
T=3515773356727076347

# ① 正常建一个目录（成功路径）
post disk_mkdir "{\"cid\":\"$T\",\"name\":\"p166-probe\"}" | tee "$EVID/p166-mkdir-ok.json"
#   期望 success:true

# ② 再建同名 → 必须失败（115 报「名称已存在」）
post disk_mkdir "{\"cid\":\"$T\",\"name\":\"p166-probe\"}" | tee "$EVID/p166-mkdir-dup.json"
#   期望 success:false

# ③ 关键断言：失败之后立刻列同一个 cid，必须【看得到】p166-probe
get "disk_list?cid=$T" > "$EVID/p166-list-after-fail.json"
jq -r '.data.items[]|select(.name=="p166-probe")|.id' "$EVID/p166-list-after-fail.json"
#   期望：打印出一个 cid（1.6.5 及以前这里会是空 —— 缓存没刷，死锁就在这里）

# ④ 清理：删掉刚建的目录（用 ③ 拿到的 id）
PID=$(jq -r '.data.items[]|select(.name=="p166-probe")|.id' "$EVID/p166-list-after-fail.json")
post disk_delete "{\"file_ids\":[\"$PID\"]}" | tee "$EVID/p166-rmdir.json"
#   期望 success:true
```

### 5.3 P0-3：映射缺 `target_cid` 不再静默落根

```bash
# ① 保存上传映射时留空 target_cid → 必须被拒
post save_upload_mapping '{"name":"p166-bad","source":"/vol1/1000/媒体库/link"}' | tee "$EVID/p166-map-bad.json"
#   期望：{"success":false,"message":"请选择 115 目标目录（不允许留空）"}

# ② 现有映射（生产两条 + 隔离映射）必须仍然正常：只读核对，不改
get upload_mappings | jq -r '.data.mappings[] | {id,name,target_cid}' | tee "$EVID/p166-maps.txt"
#   期望：每条都有非空 target_cid（生产两条应仍指向各自 115 目录）

# ③ 若某条映射真的没有 target_cid：上传会跳过并把原因写进日志（不再是uploaded到根）
grep -c '缺少 115 目标目录' "$DATA_DIR/run-log.ndjson" 2>/dev/null || true
```

---

## 6. 验收：P3（浏览缓存 TTL ≤90 秒）

```bash
T=3515773356727076347

# ① 先在网页端新建目录 p166-ttl（人工），然后立刻列 —— 可能仍看不到（缓存内，属预期）
get "disk_list?cid=$T" | jq -r '.data.items[]|select(.name=="p166-ttl")|.id'

# ② 等 95 秒（> 90s TTL），不再做任何应用侧写操作，再列一次
sleep 95
get "disk_list?cid=$T" | jq -r '.data.items[]|select(.name=="p166-ttl")|.id'
#   期望：打印出一个 cid（1.6.5 及以前必须靠一次 mkdir/rename/delete 才会刷新）

# ③ 清理：网页端把 p166-ttl 删到回收站
```

---

## 7. 验收：115 侧到底有没有"删除延迟"（**专班实验，结果决定对用户怎么解释**）

> 背景：1.6.5 阶段里出现过"网页端删了云端文件、紧接的同步仍看到它"的现象。已确认**不是**应用缓存（同步直读 115 Open API，`server.js:4656`）。本实验用来判定：是 115 侧索引延迟，还是根本不是问题。
> 风险：**零**（只读 + 删一个自己造的探针文件）。耗时约 3 分钟。

### 7.1 准备（造一个专用探针，不碰已有测试资产）

```bash
D=/vol1/@appdata/p115assistant
MEDIA=/vol1/1000/媒体库
T=3515773356727076347
PROBE=$MEDIA/_p166probe
mkdir -p "$PROBE"
dd if=/dev/urandom of="$PROBE/p166probe.mp4" bs=1024 count=16 status=none
post upload_once "$(jq -nc --arg s "$PROBE" --arg cid "$T" --arg tp "/测试触发链" \
  '{source:$s,target_cid:$cid,target_path:$tp}')" | tee "$EVID/p166-probe-upload.json"
sleep 30
# 建一条只读的探针映射（source=测试触发链，target 在媒体库下；不参与反向删除）
mkdir -p "$MEDIA/_iso_p166probe"
post save_strm_mapping "$(jq -nc --arg cid "$T" \
  '{id:"p166probe-iso",name:"探针-p166",source_cid:$cid,source_name:"/媒体库/已整理/测试触发链",target_dir:"/vol1/1000/媒体库/_iso_p166probe",enabled:true}')" \
  | tee "$EVID/p166-probe-map.json"
# 期望 success:true
```

### 7.2 计时实验（四次同步，间隔固定）

```bash
FILES(){ post strm_sync '{"mapping_id":"p166probe-iso"}' >/dev/null
  for i in $(seq 40); do
    get strm_job | jq -e '(.data.job==null) or (.data.job.state=="done") or (.data.job.state=="error")' >/dev/null 2>&1 && break
    sleep 3
  done
  get strm_job | jq -c '.data.job | {state,dirsScanned,filesFound,added,removed,errors}'; }

echo "T0 基线："; FILES
echo ">>> 现在去 115 网页端把 测试触发链/p166probe.mp4 删到回收站，删完立刻回车"; read -r _
echo "T1 删除后立即：";      FILES
echo "等 20 秒..."; sleep 20; echo "T2 +20s："; FILES
echo "等 60 秒..."; sleep 60; echo "T3 +80s："; FILES
```

### 7.3 判读（把结果填进部署记录）

| 观测 | 结论 | 之后怎么跟用户解释 |
| --- | --- | --- |
| **T1 就已经 `filesFound` 减 1 且 `removed>=1`** | **没有 115 侧延迟** | "网页端删完，下一次同步（默认按计划/手动触发）就会清本地 `.strm`"；不要写"网页删除不会同步" |
| T1 未变，**T2（+20s）** 才减 1 | 115 侧延迟 ≤20s | 说明"等一会儿再同步"即可，属 115 索引延迟，不是应用缺陷 |
| T1/T2 未变，**T3（+80s）** 才减 1 | 延迟 20–80s | 同上，但要在文档里给出"至少等 X 分钟"的经验值 |
| **四次都没减** | 需要升级排查 | 记录 `dirsScanned/filesFound/errors`；若是 `state=="error"` 或 `errors>0`（W1 分页不完整会整轮放弃），按"分页不完整"另案处理 |

> 注意：`filesFound` 是**目录条目数**（含子目录），删 1 个文件应恰好 −1。若同时有别的变动（例如网页端也在动别的文件），先停手再重跑。

### 7.4 清理探针（不要 `rm -rf` 目录）

```bash
# ① 删映射（不停机也安全：这里不删目录，只删映射）
post delete_strm_mapping '{"id":"p166probe-iso"}' | tee "$EVID/p166-probe-map-del.json"
# ② 云端：网页端把 测试触发链/p166probe.mp4（或它所在目录）删到回收站；
#    注意 upload_once 会按 source 末级名建 测试触发链/_p166probe/ 副本，一并删掉
# ③ 本地目录保留（$MEDIA/_iso_p166probe 与 $MEDIA/_p166probe）。
#    它们的 records 会成为孤儿，交给后续"三件套"统一收尾（见 8–12 卡附录 A），不要 rm -rf
echo "探针目录保留：$MEDIA/_iso_p166probe / $MEDIA/_p166probe"
```

---

## 8. 回滚

**判红**：`disk_mkdir` 空 cid 返回 `success:true`；失败后 `disk_list` 仍取不到刚建的目录；生产上传映射出现"跳过/不上传"（缺 `target_cid` 导致的跳过只应出现在确实没配目录的映射上）；浏览列表在 90s 后仍不刷新。

```bash
BAK=$(cat /tmp/115-bak-166.txt)
# ① 停
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant
# ② 还文件
cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"; chmod 744 "$APP_DIR/server/server.js"
sha256sum "$APP_DIR/server/server.js"      # 期望 e74b3daa…（1.6.5）
# ③ 还 current.json
cp -a "$BAK/current.json" "$DATA_DIR/patches/current.json" 2>/dev/null || true
# ④ 起
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

也可以在仓库里反向打补丁：`patch -R -p1 < generated/115pan-fix-1.6.6.patch`（产物 sha256 = `e74b3daa…`）。**必须重启**。

---

## 9. 测试结果（本地已跑，随单附上）

```
node --check server.js                              OK
tests/p0-cid-cache.test.js（新增，1.6.6 专项）      11 pass / 0 fail
config-whitelist                                     5 / 0
d13-e1-e2                                           10 / 0
delete-intent                                       18 / 1  ← 存量失败 T6（见下）
resolve-failure-visibility                           6 / 0
shadow-integration                                   5 / 0
shadow-unit                                         19 / 0
state-machine                                        9 / 0
```

**已知存量失败**：`delete-intent` 的 `T6 _processTombstone`（`guard_blocked` vs `deleted`），来自 1.6.3 的输出根守卫，与本版无关 —— 把 `server.js` 换回 1.6.5 原件跑同一用例同样 `18 / 1`（已双向验证）。**看到这条红不要停手。**

---

## 10. 流程约束（本轮已按此执行）

1. **不 push、不发布远端 `main`**：先在 NAS 真机校验，通过后由用户决定是否推送。
2. 因此部署后 NAS 处于"**本地哈希 ≠ 远端清单**"状态：**期间不要点「检查功能更新」**（`hotfix.js` 是纯哈希判定，一点就会把远端旧 `server.js` 拉回来覆盖）。
3. 应用**没有**后台自动检查，只有界面按钮触发 —— "不点"是可执行约束，但推送前这个雷一直在。

---

## 11. 部署记录（照抄填）

| 项 | 值 |
| --- | --- |
| 投递时间（本地/UTC） | |
| 投递前 `server.js` sha256 | 应然 `e74b3daa…` / 实测： |
| 投递后 `server.js` sha256 | 应然 `dcdd8965…` / 实测： |
| `sha256sum -c` 16/16 OK | |
| 重启方式 / 重启后 60s 哈希未变 | |
| config 存档 sha256 | |
| P0-1 空 cid 被拒 + 根目录无残留 | |
| P0-2 失败后 `disk_list` 能看到刚建的目录（死锁解锁） | |
| P0-3 缺 `target_cid` 的映射被拒/被跳过（生产映射未受影响） | |
| P3 95 秒后浏览列表自动刷新 | |
| **§7 探针实验：T1/T2/T3 各自的 `filesFound`/`removed`** | |
| **§7 结论**：无延迟 / 延迟≤20s / 延迟≤80s / 需另案 | |
| 回滚？ | 否 / 是（原因：） |
| 校验结论交用户决定是否推送远端 | 是 / 否 |
