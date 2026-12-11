# 115 网盘助手 1.6.5 部署单（自清理落意图修复 · 单文件投递 + 账本清理）

> **本单做两件事**：① 把 `server/server.js` 换成 1.6.5（修 `walkRemove` 自清理落 `source=sync` 意图 + `_tick` 快照推断污染 `pending_confirm`）；② 清掉 1.6.4 期间产生的 4 条残留意图（2 条 `sync` 缺陷产物 + 2 条 `sweep` 操作失误产物）。
> 1.6.4 → 1.6.5 净差异：**只有 `server.js` 一个文件**，10 个 hunk，`+86 / −1` 行（净 +85 行，绝大多数是注释与自测口径说明）。
> 交付物：`generated/115pan-walkremove-fix-1.6.5.patch`（正向 `patch -p1` / 反向 `patch -R -p1`）、`generated/115pan-1.6.5-checksums.txt`、`generated/115pan-1.6.5-selftest.cjs`、`generated/115pan-walkremove-intent-defect.md`（缺陷代码级定位）。
> **谁执行**：运维。写这份单的人没有连 NAS、没有部署、没有改线上任何文件。

---

## 0. 流程约束（用户已定，本单已按此写）

1. **所有改动先在 NAS 上跑真机校验，通过后由用户决定是否推送远端。**
   → 本单**没有** push / 发布远端 `main` 的步骤。最后一节只写"把结果交回用户决定"。
2. 因此部署后 NAS 会处于「**本地哈希 ≠ 远端清单**」的状态（远端清单仍是 1.6.3 的 `server.js` 哈希）。
   → **校验期间不要点「检查功能更新」**：`hotfix.js:149-172` 的判定是纯哈希比对（`has_update = changed.length > 0`），一点就会把远端那份旧 `server.js` 拉回来覆盖，1.6.4、1.6.5 两次修复全白做。
   → 应用**没有**后台自动检查，只有界面按钮触发，所以"不点"是可执行的约束（但**不要**把它当长期方案：校验通过、用户决定推送后，远端清单必须同步更新，否则这个雷一直在）。

---

## 1. 需要投递的文件

`APP_DIR=/vol1/@appcenter/p115assistant`、`DATA_DIR=/vol1/@appdata/p115assistant`。

| # | NAS 目标路径（相对 `$APP_DIR`） | 绝对路径 | 期望 sha256 | 期望 size | 权限/属主 |
| --- | --- | --- | --- | --- | --- |
| 1 | `server/server.js` | `/vol1/@appcenter/p115assistant/server/server.js` | `e74b3daaa4a78827c6f53e81163400a96b42a0fbc85b0e4d6f63b032a003d60c` | `268622` | `root:root` `744` |

**就这一个文件。** 其余 15 个运行时文件保持 1.6.4 不动（`www/index.html` 仍是 `216c221e…`，UI 本轮零改动）。

另需**写入**（不是拷贝）：

| # | NAS 目标路径 | 内容 |
| --- | --- | --- |
| 2 | `<DATA_DIR>/patches/current.json` | `{"version":"1.6.5","applied_at":"<ISO8601 Z>","files":["server/server.js"],"source":"manual-install"}` |
| 3 | `<DATA_DIR>/strm_delete_intents.json` | 清空 4 条残留意图（见 §5，**停机做**） |

---

## 2. 前置校验（任一不过就停）

```bash
APP_DIR=/vol1/@appcenter/p115assistant
DATA_DIR=/vol1/@appdata/p115assistant
CK=/path/to/115pan-1.6.5-checksums.txt

# 2.1 门禁：现场必须仍是 1.6.4
sha256sum "$APP_DIR/server/server.js"
#   期望：79773127e2dca28e50cb84430c7780f83b8ee8b6cc017bebd5c0eb1099e2a1ad
stat -c 'size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js"
#   期望：size=263240 owner=root:root mode=744

# 2.2 其余 15 个文件与清单一致（本单不动它们）
cd "$APP_DIR" && sha256sum -c "$CK" 2>&1 | grep -v '^server/server.js' | grep -v ': OK$'
#   期望：无输出

# 2.3 现场空闲：没有正在跑的同步/上传（避免拿写阶段中途状态当基线）
#   界面确认「同步队列 0、上传队列空闲」，或执行卡 §0 的 idle/jidle

# 2.4 意图台账现状（作为清理前证据）
jq '.entries|length' "$DATA_DIR/strm_delete_intents.json"    # 期望 4
```

> 2.1 若拿到的不是 `79773127…/263240`：说明线上被人动过，**停下来对齐基线**，不要硬投。

---

## 3. 备份（先备份，后覆盖）

```bash
TS=$(date +%Y%m%d-%H%M%S)
BAK="$DATA_DIR/patches/backup/manual-$TS"
mkdir -p "$BAK/server"
cp -a "$APP_DIR/server/server.js"      "$BAK/server/server.js"
cp -a "$DATA_DIR/patches/current.json" "$BAK/current.json" 2>/dev/null || echo "current.json 缺失（正常）"
cp -a "$DATA_DIR/strm_delete_intents.json" "$BAK/strm_delete_intents.json" 2>/dev/null || echo "意图台账缺失（正常）"
sha256sum "$BAK/server/server.js" | tee "$BAK/SOURCE.sha256"    # 期望 79773127…
echo "$BAK" | tee /tmp/115-bak-dir.txt
```

---

## 4. 投递 + 校验

```bash
# 4.1 落位
cp -a /path/to/server.js "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"
chmod 744       "$APP_DIR/server/server.js"
node --check    "$APP_DIR/server/server.js" && echo "SYNTAX-OK"

# 4.2 段校验（1）单文件身份
sha256sum "$APP_DIR/server/server.js"
#   期望：e74b3daaa4a78827c6f53e81163400a96b42a0fbc85b0e4d6f63b032a003d60c
stat -c 'size=%s owner=%U:%G mode=%a' "$APP_DIR/server/server.js"
#   期望：size=268622 owner=root:root mode=744

# 4.3 段校验（2）全清单一致性（16 条全 OK）
cd "$APP_DIR" && sha256sum -c /path/to/115pan-1.6.5-checksums.txt
#   期望：16 行全 OK，0 FAILED

# 4.4 写 current.json（版本文案；写在重启之前之后都可以，重启后界面才读）
mkdir -p "$DATA_DIR/patches"
cat > "$DATA_DIR/patches/current.json" <<EOF
{
  "version": "1.6.5",
  "applied_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "files": ["server/server.js"],
  "source": "manual-install"
}
EOF
```

---

## 5. 重启（**不用再叫用户点界面**）

运维已打通「容器内 uid 0 = 宿主 uid 0」这条路：`appcenter-cli` 只校验 unix socket 上的 uid/gid，而容器默认不做 userns-remap，所以 `docker run` 出来的 uid 0 就是宿主 root，`docker` 组成员资格等价于 root。

```bash
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro \
  -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli stop p115assistant; sleep 2; /usr/trim/bin/appcenter-cli start p115assistant'
```

要点（**错一条就会停不回来**）：

- `stop` 与 `start` **必须在同一个容器的同一条 `sh -c` 里**：`--rm` 会在 `stop` 之后销毁容器，分开两次 `docker run` 就没机会执行 `start`。
- `appcenter-cli` **没有 `restart` 子命令**，`stop; sleep 2; start` 就是官方路径（`hotfix.js:260-268` 真机验证过的同一条）。
- **禁止 `kill -9`**：fnOS 用 cmd/main 管进程，杀进程后不会被自动拉起。
- **必须重启**：node 已把旧 `server.js` load 进内存，覆盖文件不会让 `require` 缓存失效。

状态核对（同样走容器）：

```bash
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 status p115assistant
#   期望：running
```

### 5.1 段校验（3）工作树静止

重启后等 60 秒再算一次，证明运行中的进程没有回写脚本：

```bash
sleep 60
sha256sum "$APP_DIR/server/server.js"
#   期望仍为：e74b3daa…（若变了 → 有人点了「立即更新」把远端旧文件拉回来了，走 §7 回滚后复盘）
```

### 5.2 重启后立刻：只读存档 config（**唯一可点对点比对的依据**）

token 刷新会**静默回写** config 且不留日志，所以这份静态存档是事后唯一能对账的东西。**用 `cp` 只读拷贝**，不要 `jq >` / `sed -i`：

```bash
mkdir -p "$BAK/after"
cp -a "$DATA_DIR/p115assistant_config.json" "$BAK/after/p115assistant_config.json"
sha256sum "$DATA_DIR/p115assistant_config.json" | tee "$BAK/after/p115assistant_config.sha256"
stat -c 'size=%s mtime=%y' "$DATA_DIR/p115assistant_config.json" | tee -a "$BAK/after/p115assistant_config.sha256"
```

---

## 6. 清账本（**停机做**，顺序不能反）

台账是**内存缓存**：`_load()` 读一次后所有读写走内存，任何一次 `_save()` 都会把内存整份写回文件。而关闭态扫描器每 30 秒跑一次（当前 `strm_reverse_delete=false` + `strm_delete_intent_record=true`，**正在跑**），随时可能触发一次 `_save()` 把你的修改覆盖回去。**所以必须先 stop。**

> 另外：加载时 `JSON.parse` 失败不会"启动失败"，而是把文件改名成 `.corrupt-<ts>` 后**从空台账继续**（4 条全丢）。所以顺序必须是"备份 → 编辑 → `jq -e` 校验 → 原子替换"。

### 6.1 停机 + 留证据

```bash
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant

EVID="$DATA_DIR/evidence/intent-cleanup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$EVID"
F="$DATA_DIR/strm_delete_intents.json"
cp -a "$F" "$EVID/strm_delete_intents.json.before"
sha256sum "$F" | tee "$EVID/strm_delete_intents.json.before.sha256"
jq '.entries | to_entries[] | {path:.key, source:.value.source, state:.value.state,
     armed:.value.armed, recorded_at:.value.recorded_at, name:.value.name}' "$F" \
  | tee "$EVID/intents-before.txt"
#   期望：2 条 sweep（_iso_测试触发链/t1-a.strm、测试触发链/trigger_test.strm）
#         2 条 sync（…mkv.strm、…mp4.strm）
```

### 6.2 过滤（清全部 4 条；证据已在 §6.1 外置）

```bash
jq '.entries |= with_entries(select(.value.source != "sweep" and .value.source != "sync"))' \
   "$F" > "$EVID/intents.cleared.json"
jq -e '.schema==1 and (.entries|type=="object")' "$EVID/intents.cleared.json" >/dev/null \
  && echo "JSON-OK"
jq '.entries|length' "$EVID/intents.cleared.json"      # 期望 0
```

> 想只清 `sweep`、把 2 条 `sync` 留作证据的话，把 `select(...)` 换成 `select(.value.source != "sweep")`，期望长度变成 2。**但那样 `revoff()` 会一直是红的**（判据是 `intents.total == 0`），阶段 0/3 前置过不了。本单建议全清——证据看 `$EVID/strm_delete_intents.json.before`，台账是运行时状态、不是审计档案。

### 6.3 原子替换 + 起进程

```bash
cp -a "$EVID/intents.cleared.json" "$F.new"
chown --reference="$EVID/strm_delete_intents.json.before" "$F.new" 2>/dev/null || true
chmod --reference="$EVID/strm_delete_intents.json.before" "$F.new" 2>/dev/null || true
mv -f "$F.new" "$F"
jq -e '.entries|length == 0' "$F" >/dev/null && echo "LEDGER-CLEARED"

docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro \
  -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

### 6.4 复核

```bash
# 接口读数（执行卡 §0 的 get 助手；SOCK=/vol1/@appdata/p115assistant/app.sock）
get strm_delete_status | jq '{enabled:.data.enabled, total:.data.intents.total, tomb:.data.tombstones, cq:.data.confirm_queue.total}'
#   期望：total=0、tombstones 四项 0、confirm_queue.total=0 → revoff() 恢复绿

jq '.entries|length' "$DATA_DIR/strm_delete_intents.json"     # 仍在 0（没有被扫描器补记）
sleep 35 && jq '.entries|length' "$DATA_DIR/strm_delete_intents.json"
#   期望：35 秒后仍是 0（关闭态扫描器每 30s 一轮，这一行用来证明「没被重新记回来」）
```

---

## 7. 回滚

**判红条件（任一条成立就回滚）**：`intents.total` 在完整同步后**不为 0**（且日志里没有对应用户删除）、`pending_confirm` 出现「本轮 `删除失效 STRM` 过」的路径、`removed` 计数异常（骤降为 0 或暴增）、`errors` 比 1.6.4 基线上升、侧车/`.strm` 落盘出现消失或内容变化。

```bash
BAK=$(cat /tmp/115-bak-dir.txt)

# ① 停
docker run --rm --entrypoint /usr/trim/bin/appcenter-cli \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 stop p115assistant

# ② 还文件（回到 1.6.4）
cp -a "$BAK/server/server.js" "$APP_DIR/server/server.js"
chown root:root "$APP_DIR/server/server.js"; chmod 744 "$APP_DIR/server/server.js"
sha256sum "$APP_DIR/server/server.js"       # 期望 79773127…

# ③ 还 current.json（否则界面显示 1.6.5 与实际不符）
cp -a "$BAK/current.json" "$DATA_DIR/patches/current.json"

# ④ 还账本（若已清理过，回滚时把 4 条意图还原，保持"回滚后状态 = 投递前状态"）
cp -a "$BAK/strm_delete_intents.json" "$DATA_DIR/strm_delete_intents.json" 2>/dev/null || true

# ⑤ 起
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

**必须重启**（node 内存里有旧模块）。另一种造 1.6.4 文件的方式（在仓库里）：`patch -R -p1 < generated/115pan-walkremove-fix-1.6.5.patch`，产物 sha256 应为 `79773127…`。

---

## 8. 验证信号（照着看，别凭感觉）

### 8.1 主判据：完整同步后 `intents.total` 保持 0

跑**一次完整同步**（让 `walkRemove` 真的执行），然后：

```bash
get strm_job | jq '.data.job | {state, added, updated, removed, skipped, cleanup_skipped, errors}'
get strm_delete_status | jq '{total:.data.intents.total, tomb:.data.tombstones, cq:.data.confirm_queue.total}'
```

| 指标 | 1.6.4 实测 | 1.6.5 期望 |
| --- | --- | --- |
| `intents.total` | 完整同步后 **+2**（缺陷） | **保持 0** |
| `tombstones` 四项 | 0 | 0（关闭态恒 0，空断言） |
| `confirm_queue.total` | 0 | 0 |
| `removed` | 2（两个双扩展名残留） | **照常计数**（该删的还删，判据一行没动） |
| `cleanup_skipped` | 正常 | 正常（5 秒宽限逻辑未动） |
| `errors` | 1（`06:50:22` 旧取链失败） | **仍是 1**（不因本补丁变化） |
| `scrapes_skipped` | 5,035（1.6.3 是 79,811） | 与之持平（1.6.5 不碰侧车） |

### 8.2 日志对照（最直观）

```bash
# ① 应该有「删除失效 STRM」，且【不应该】紧跟「已记录删除意图…（来源 sync）」
grep -n '删除失效 STRM\|已记录删除意图' "$DATA_DIR"/logs/* 2>/dev/null | tail -20
```

- 1.6.4：`删除失效 STRM：…mkv.strm` 之后会出现 `已记录删除意图：…mkv.strm（来源 sync）`。
- 1.6.5：只有前一行，**没有后一行**。

### 8.3 落盘零差异（语义不变的现场证据）

改动前后各快照一次（只读），`diff` 只允许出现"新增"，不允许消失/内容变化：

```bash
STRM_OUT=/vol1/1000/媒体库/Strm
snap() {
  cd "$STRM_OUT" || return 1
  find . -type f \( -name '*.strm' -o -name '*.jpg' -o -name '*.png' -o -name '*.webp' -o -name '*.nfo' \
                -o -name '*.srt' -o -name '*.ass' -o -name '*.ssa' -o -name '*.sup' -o -name '*.vtt' \) \
    -print0 | sort -z | xargs -0 -r sha256sum
}
snap > /tmp/strm-before-1.6.5.txt      # 投递前跑
# ……投递 + 重启 + 完整同步……
snap > /tmp/strm-after-1.6.5.txt
diff /tmp/strm-before-1.6.5.txt /tmp/strm-after-1.6.5.txt | grep '^<' \
  && echo "❌ 有文件消失或内容变化 → 回滚" || echo "✅ 无消失、无变化（新增行=新生成投影，正常）"
```

### 8.4 阶段 8 预留口径（**写进执行卡，本单不改执行卡**）

1.6.5 之后 `pending_confirm` 里**不该再出现**「本轮 `删除失效 STRM` 过」的路径（§8.3 的 `_selfCleaned` 已覆盖扫描通道）。阶段 8 的判据可以保持严格：**`tombstones` 的 `pending_confirm` 必须能逐条对上一个"用户侧删除"的动作**，对不上就是异常。若仍出现自清理路径，说明 `_selfCleaned` 未命中（TTL 过期或进程重启），按 §7 判红。

---

## 9. 已知存量测试失败（不是本次引入，**看到红不要停手**）

`node --test tests/delete-intent.test.js` → **18 pass / 1 fail**：

```
T6 _processTombstone：先写台账再清墓碑/账本；台账写失败则全部保留
Expected values to be strictly equal: 'guard_blocked' vs 'deleted'
```

根因：1.6.3 新增的输出根守卫（`_rootIdentities`），测试夹具未建立根身份 → 守卫按设计降级为 `guard_blocked`。**把 `server.js` 换回 1.6.3/1.6.4 原件跑同一用例，结果同样是 18/1**（已双向验证）。与侧车、`walkRemove`、意图台账均无交集。

其余 6 个套件全绿：`config-whitelist 5/0`、`d13-e1-e2 10/0`、`resolve-failure-visibility 6/0`、`shadow-integration 5/0`、`shadow-unit 19/0`、`state-machine 9/0`。

---

## 10. 部署记录（照抄填）

| 项 | 值 |
| --- | --- |
| 投递时间（本地/UTC） | |
| 投递前 `server.js` sha256 | 应然 `79773127…` / 实测： |
| 投递后 `server.js` sha256 | 应然 `e74b3daa…` / 实测： |
| `sha256sum -c` 16/16 OK | |
| 重启方式 | docker + `appcenter-cli stop; sleep 2; start`（容器内 uid 0） |
| 重启后 60s 工作树静止（哈希未变） | |
| 备份目录 | `<DATA_DIR>/patches/backup/manual-…` |
| config 存档 sha256 | |
| 账本清理：清理前/后条数、证据目录 | 4 → 0，证据 `<DATA_DIR>/evidence/intent-cleanup-…` |
| 完整同步：耗时 / `removed` / `intents.total` / `errors` / `scrapes_skipped` | |
| 35 秒后台账仍为 0（未被扫描器补记） | |
| 落盘 `diff` | 空 / 有新增 N 条 |
| 回滚？ | 否 / 是（原因：） |
| **校验结论交用户决定是否推送远端** | 是 / 否 |
