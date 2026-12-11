# 115 网盘助手 1.6.7 · 真机校验执行卡（阶段 8–12 · 真删除段）

> **不要顺手往后做。** 本卡只覆盖 8–12，做完一个阶段必须**先回报**再进下一个。
> **每个阶段都独立可回滚**，回滚判据写在各自的 ⑧。
> **唯一允许动的云端目录：`测试触发链/`（cid `3515773356727076347`）。** 同父目录下的 `其他库/动漫库/情色库/成人库/电影库/电视剧` **一个文件都不许碰**，也不许对父目录 `3397019246553726638` 做任何写操作。
> **绝对禁止 `rm -rf` 任何隔离目录**（阶段 3-A、阶段 6 已踩两次，根因是 `records.json` 里的映射前缀记录会让关闭态扫描器把"文件不见"推成删除意图）。用完的隔离目录**留着**，或在停机窗口里按「附录 A 三件套」收尾。
> **当前运行时**：**1.6.7**（`d17d64cf…` / 271034）。1.6.6 修了 P0（空 cid 落根 / 失败不刷缓存 / 浏览缓存 TTL）、1.6.7 修了缺陷 13（陈旧 watcher 误报 + 双 watcher 漏事件）。
> **待修/待验清单有单一来源**：`generated/115pan-open-defects.md`（#1–#18，含状态/影响面/方案/验证/证据）。本卡末尾「附录 F」只是**执行摘要**（#13/#14/#15 会改变运维动作的那部分），不再各记一份。
> **只写卡，未执行**：写这份卡的人没有连 NAS、没有改任何代码。

---

## 0. 全局约定

### 0.1 阶段总表（风险等级先看这张）

| 阶段 | 验什么 | 动云端？ | 动本地？ | 能撤销吗 | 预估 | 风险 |
| --- | --- | --- | --- | --- | --- | --- |
| **8** ✅ | E1 事件通道主链路：本地删 `.strm` → 意图 → `armed` 墓碑 → 云端进回收站；且**同步自清理不落墓碑**（把 0–7 的空断言变成真断言） | **会（删测试媒体 + 其侧车，进回收站可恢复）** | 会（删 2 个隔离 `.strm`） | 回收站可恢复 | 25 min（已完成） | **已通过**（六条判据全过，均为真断言） |
| **9** | E2 扫描通道：`pending_confirm`（自动流程永不执行）+ `confirm`/`dismiss` 显式授权语义 | **会（仅 confirm 那一条）** | 会（隔离目录内注入） | 回收站可恢复 | 30 min | **中高**（含注入步骤） |
| **10** | 两道闸门：输出根身份守卫 + 事件级熔断；以及 `absent`/`unresolved` 终态语义 | 会（1 条 confirm） | 会（隔离目录内） | 可恢复 | 35 min | **中**（守卫/熔断只冻结不删） |
| **11** | 意图台账保留与裁剪（`retention_days`/`max_entries`，只淘汰终态）+ **孤儿 records 预防演练** | **不会** | 停机改 3 个文件 | 备份可回滚 | 25 min | **低**（需要停机窗口） |
| **12** | 破坏性上传分支（`upload_delete_source=true`，用一次性拷贝）+ 危险组合硬拦 | 会（上传 + 回收站） | **会删本地源（一次性拷贝）** | 拷贝可重建 | 25 min | **最高**（唯一会删本地真实文件的阶段） |

### 0.2 判据有效性矩阵（**每条判据在什么配置下才有意义**）

`strm_reverse_delete=false` 时 `_tick()` 第一行就 `return`，`fs.watch` 也不挂——**所有墓碑类判据都是空断言**。本卡每阶段都在 ⑥ 里标了 `[有效:开关=on]` / `[空断言]`，执行时按矩阵看：

| 判据 | `reverse_delete` | `_tick` 在跑 | 有效性 |
| --- | --- | --- | --- |
| `tombstones.pending / pending_confirm / failed / frozen` | **on** | 是 | 真断言 |
| 同上 | off | 否 | **空断言**（恒 0，不能作为"守卫有效"的证据） |
| `confirm_queue`、`strm_delete_resolve` | on | 是 | 真断言（`dismiss` 在 off 下也有效） |
| `intents.*` | on/off 均可 | off 时由 30s 关闭态扫描驱动 | 真断言（`source` 决定含义） |
| `guard_degraded` | **on** | 是 | 真断言；off 恒 0 = 空断言 |
| `snapshot_count` | **on** | 是 | 真断言；off 时快照不重建 |

### 0.3 铁律（每条都踩过）

1. **隔离输出目录必须在 `Strm` 树之外、且在媒体库白名单之内**：`/vol1/1000/媒体库/_iso_pN/`。
   - 放 `Strm` 树内 → `strmcount` 判据自相矛盾（**E10**）；
   - 放 `/vol1/p115-test-evidence/` → **不在 `TRIM_DATA_ACCESSIBLE_PATHS` 白名单**，`save_strm_mapping`/`upload_once` 直接拒绝（**E10**、**E11**）。
2. **隔离映射的 target 一旦建好就别改**；`p8-iso` / `p9-iso` … 一阶段一个，互不干扰，便于单独回滚。
3. **删 `.strm` 前必须先过 `precheck`**（§0.5）：确认它在隔离目录下、`pickcode` 与账本一致、云端坐标在 `测试触发链/` 之内。
4. **`trigger_test.strm` 不能当审计锚点**：每轮整树同步都会重写 `expires`/`sign`（`pickcode` 不变），哈希必变。本卡任何判据都不引用它。
5. **`disk_list` 有缓存且没有 TTL**（`_browseCache`，只在登录态变化时清）：**只能用来看"文件在不在"（删前确认），绝不能用它证明"已经删掉了"**。删后验证走 `strm_delete_status` + run-log + 115 网页端回收站。

### 0.4 开工前：一次性准备（每个 shell 会话都先粘这一段）

> **E7**：`SOCK` 在 `@appcenter` 下，不在 `@appdata`（`@appdata` 没有这个 socket，`get`/`post` 会全空返回）。
> **E10**：隔离输出目录**必须在 `/vol1/1000/媒体库/` 之下**（`/vol1/p115-test-evidence` 不在 `TRIM_DATA_ACCESSIBLE_PATHS` 白名单，`save_strm_mapping` 会直接拒）。
> **E11**：`upload_once` 的 `source` 受**同一套**白名单约束，也必须放在媒体库下。

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock      # E7：@appcenter，不是 @appdata
D=/vol1/@appdata/p115assistant
MEDIA=/vol1/1000/媒体库                            # E10：白名单根（隔离目录只能建在这下面）
EVID=/vol1/p115-test-evidence/evidence            # 只放证据：不参与任何 mapping/上传，不受白名单约束
CLOUD_TEST_CID=3515773356727076347
CLOUD_TEST_PATH=/媒体库/已整理/测试触发链
mkdir -p "$EVID" "$MEDIA/_p8src" "$MEDIA/_p9src" "$MEDIA/_p10src" "$MEDIA/_p10bsrc" "$MEDIA/_p12src"

post(){ local a="$1"; local b="${2:-}"; if [ -z "$b" ]; then b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' --data-raw "$b"; }
get(){ curl -s --unix-socket "$SOCK" "http://localhost/api/$1" -H 'X-Trim-Userid: ops-cli'; }
cfgv(){ get get_config | jq -r ".data.$1"; }
okj(){ jq -e '.success==true' >/dev/null 2>&1; }

# 运行日志（E9：没有 logs/ 目录，只有这两个文件）
rlog(){ cat "$D/run-log.ndjson" 2>/dev/null; }        # 结构化：{t,l,y,x}
alog(){ cat "$D/app.log" 2>/dev/null; }               # 非结构化 stderr/stdout
# 在 run-log 里按正文关键字计数/取最后几条
rloggrep(){ rlog | jq -r 'select((.x//"")|test($kw)) | "\(.t) \(.y) \(.x)"' --arg kw "$1" 2>/dev/null; }

# 反向删除状态快照（一行摘要，落盘 + 打印）
# E12：confirm_queue 是 {total,items} 对象，|length 恒为 2 → 必须用 .total
st(){ local n="$1"; get strm_delete_status > "$EVID/st-$n.json"
  jq -c '{enabled:.data.enabled,running:.data.running,
          pending:.data.tombstones.pending,pc:.data.tombstones.pending_confirm,
          failed:.data.tombstones.failed,frozen:.data.tombstones.frozen,
          intents:.data.intents.total,by:.data.intents.by_state,
          gd:.data.guard_degraded,snap:.data.snapshot_count,
          cq:(.data.confirm_queue.total // 0)}' \
     "$EVID/st-$n.json"; }

# 轮询直到 jq 表达式成立（默认最多 90s）
waitst(){ local n="$1" expr="$2" secs="${3:-90}" i=0
  while [ "$i" -lt "$secs" ]; do
    get strm_delete_status > "$EVID/st-$n.json"
    if jq -e "$expr" "$EVID/st-$n.json" >/dev/null 2>&1; then echo "OK $n"; return 0; fi
    i=$((i+5)); sleep 5
  done
  echo "TIMEOUT $n"; return 1; }

# 等一次 STRM 同步跑完（最长 10 分钟）
sfinish(){ local i=0
  while [ "$i" -lt 600 ]; do
    if get strm_job | jq -e '(.data.job==null) or (.data.job.state=="done")
        or (.data.job.state=="error") or (.data.job.state=="cancelled")' >/dev/null 2>&1; then
      return 0
    fi
    i=$((i+10)); sleep 10
  done; return 1; }

# 计数：记录数 / 意图数 / 生产 .strm 数 / 隔离目录 .strm 数
rcount(){ jq -r 'length' "$D/p115assistant_strm_records.json"; }
icount(){ jq -r '.entries|length' "$D/strm_delete_intents.json"; }
strmcount(){ find "$MEDIA/Strm" -type f -name '*.strm' | wc -l; }
# E13：有隔离映射活着时 records 必然 > strmcount（records 记所有映射，strmcount 只数生产 Strm 树）
isostrm(){ find "$MEDIA" -maxdepth 1 -type d -name '_iso_p*' -print0 2>/dev/null \
             | xargs -0 -r -I{} find {} -type f -name '*.strm' 2>/dev/null | wc -l; }
rc_eq(){ [ "$(rcount)" -eq $(( $(strmcount) + $(isostrm) )) ] && echo "RC-OK $(( $(strmcount) + $(isostrm) ))" || \
         echo "RC-MISMATCH records=$(rcount) strmcount=$(strmcount) iso=$(isostrm)"; }
```

### 0.5 `precheck`：删任何 `.strm` 之前的硬闸门

```bash
precheck(){ local f="$1"
  case "$f" in
    /vol1/1000/媒体库/Strm/*) echo "REFUSE 生产 Strm 树：$f"; return 1;;
  esac
  case "$f" in
    "$MEDIA"/_iso_p*/*) : ;;
    *) echo "REFUSE 不在隔离目录下：$f"; return 1;;
  esac
  [ -f "$f" ] || { echo "REFUSE 文件不存在：$f"; return 1; }
  local pc rec_pc cpath
  pc=$(grep -o 'pickcode=[^&]*' "$f" | head -1 | cut -d= -f2)
  rec_pc=$(jq -r --arg p "$f" '[to_entries[]|select(.value.path==$p)|.value.pickcode][0]//""' \
             "$D/p115assistant_strm_records.json")
  cpath=$(jq -r --arg p "$f" '[to_entries[]|select(.value.path==$p)|.value.cloud_path][0]//""' \
             "$D/p115assistant_strm_records.json")
  [ -n "$pc" ] || { echo "REFUSE .strm 内没有 pickcode：$f"; return 1; }
  [ "$pc" = "$rec_pc" ] || { echo "REFUSE pickcode 与账本不一致（$pc vs $rec_pc）：$f"; return 1; }
  case "$cpath" in
    "$CLOUD_TEST_PATH"/*) : ;;
    *) echo "REFUSE 云端坐标不在测试目录内：$cpath"; return 1;;
  esac
  echo "PASS $f  pickcode=$pc  cloud=$cpath"
}
```

> 用法：`precheck "$f" | tee -a "$EVID/precheck.log"`，**必须看到 `PASS` 才允许 `rm`**。

### 0.6 隔离映射的建 / 用 / 收尾（**先读附录 A 再用**）

> **E8**：映射对象的字段是 **`source_name`**，不是 `source_path`。写错时 `save_strm_mapping` 不报错但也不存源路径，
> 后续 `_resolveSourcePath()` 只能现场问一次云端（多一次请求），云坐标反推在映射源为根目录时还可能拿不到 breadcrumb。
> 真机上这个字段名**已经错过 4 次**，改卡时请全局搜 `source_path` 确认零命中。

```bash
# 建（一阶段一个 id，target 必须在 $MEDIA 下、且目录已存在）
mkiso(){ local id="$1" dir="$2"
  mkdir -p "$dir"
  post save_strm_mapping "$(jq -nc --arg id "$id" --arg cid "$CLOUD_TEST_CID" \
      --arg sp "$CLOUD_TEST_PATH" --arg td "$dir" \
      '{id:$id,name:("校验-"+$id),source_cid:$cid,source_name:$sp,target_dir:$td,enabled:true}')" \
    | tee "$EVID/mk-$id.json"
  # 期望：{"success":true,...}；若 success=false 且 message 含「白名单」→ target 放错位置（见 E10）
}

# 只跑这一条映射（不碰生产 Strm）
synciso(){ local id="$1"; post strm_sync "{\"mapping_id\":\"$id\"}" >/dev/null; sfinish; }
```


---

## 阶段 8 · E1 主链路 + 自清理不落墓碑（**第一次真删云端**）· ✅ **已通过（1.6.5 真机）**

> **状态：已通过（2026-12-03，1.6.5 / `e74b3daa…`）**。六条判据全过，且**六条都是真断言**（开关 `on` 期间 `_tick` 连续 100 秒真跑）。
> **1.6.7 回归**：修 #13（inode 校验 + 标记可重入）后已现场复核「正常删除仍落 `watch` 意图 + 云端真删 + 删除计数 +1」——**E1 没被拦过头**。若后续版本再动 watcher，本阶段的 P8-a/P8-e 会第一时间变红。
> 关键结论：
> 1. **P8-d「自清理不落墓碑」真机成立**：`walkRemove` 删掉一个有账本记录的失效 `.strm` 时，**墓碑四项全 0、`intents` 不增、没有第二次云端删除** —— 1.6.5 的 `noteSelfUnlink`（事件通道）+ `_selfCleaned`（快照通道）+ `removedByCleanup`（账本清理通道）三条豁免**同时生效**。
> 2. **8-4 的 `intents.deleted=1` 是正常终态，不是异常**：E1 的设计就是"先记账 → 再删云端 → 终态 `deleted`"。判据看的是 `pending/unresolved/failed` 是否 0，而不是 `total` 是否 0。
> 3. 0–7 阶段那些"墓碑为 0"的判据当时是**空断言**（开关 `off`，`_tick` 首行就 `return`）；本阶段起才是真断言。
>
> **风险：高。** 会真的把 `测试触发链/` 下的指定测试媒体（含其侧车）移进 115 回收站。回收站可恢复，但**不要**同时删多个，一次只删一个、逐个核对。

### ① 前置条件

```bash
# 环境基线（不满足就停，不要"补一补再跑"）
echo "VERSION_SHA=$(sha256sum /vol1/@appcenter/p115assistant/server/server.js | cut -d' ' -f1)"
echo "reverse=$(cfgv strm_reverse_delete)  incremental=$(cfgv strm_incremental)"
echo "strmcount=$(strmcount)  iso=$(isostrm)  records=$(rcount)  intents=$(icount)"; rc_eq
st p8-pre
ls -d "$MEDIA/_iso_p8" 2>/dev/null || echo "iso-p8 尚未创建（正常）"
```

必须满足：`server.js` = `e74b3daa…`；`strm_reverse_delete=false`；`strm_incremental=true`；`strmcount=3013`；`intents=0`；墓碑四项全 0。
**记录数判据用 `rc_eq`（E13）**：开工时若还没有隔离映射，`iso=0` → `records == strmcount`；一旦 `p8-iso` 同步过，就变成 `records == strmcount + iso`。
**不要**再写死 `records == strmcount` —— 那只是 0–7 阶段"没有隔离映射存活"时的特例。
**任一不满足 → 停，先回 0–7 的基线，不要开始真删除。**

### ② 要改的配置（本阶段两次改动）

| 键 | 改前 | 改后 | 何时 | 方式 |
| --- | --- | --- | --- | --- |
| （无） | — | — | 先建隔离映射，**不动任何现有键** | `mkiso p8-iso "$MEDIA/_iso_p8"`（字段 `source_name`，见 E8） |
| `strm_reverse_delete` | `false` | **`true`** | 8-3 之前 | `post save_config '{"strm_reverse_delete":true}'` |
| `strm_delete_poll_seconds` | `10` | 保持 `10`（只记录原值） | — | 不改 |

> 打开反删开关会**重置基准**（`baseline_at=now`、清 root 身份基线、快照重建、历史墓碑解冻），这是设计行为，不是异常。

### ③ 要做的操作

**8-1 造两个专用测试媒体（不要复用 `t1-a`/`t2-b`/`t3-*`）**

```bash
SRC=$MEDIA/_p8src; mkdir -p "$SRC"
dd if=/dev/urandom of="$SRC/p8-del.mp4" bs=1024 count=64 status=none
printf 'p8 del nfo\n' > "$SRC/p8-del.nfo"
printf '1\n00:00:00,000 --> 00:00:02,000\np8\n' > "$SRC/p8-del.srt"
dd if=/dev/urandom of="$SRC/p8-self.mp4" bs=1024 count=64 status=none
ls -l "$SRC" | tee "$EVID/p8-src.txt"

# 上传到测试目录（方案 A：一次性上传；不落映射配置）
post upload_once "$(jq -nc --arg s "$SRC" --arg cid "$CLOUD_TEST_CID" --arg tp "/测试触发链" \
   '{source:$s,target_cid:$cid,target_path:$tp}')" | tee "$EVID/p8-upload.json"
sleep 30
jq -r 'keys[]|select(test("p8-"))' "$D/p115assistant_upload_records.json" | tee "$EVID/p8-upload-records.txt"
# 期望：p8-del.mp4、p8-self.mp4 各一条
```

> **E14（`upload_once` 的副作用，务必先读）**：它会把 **`source` 目录的最后一级名字**当成云端子目录名，在里面再放一份副本；`target_path` 里的多层结构**被完全忽略**。
> 所以 `source=$MEDIA/_p8src` 会让云端多出 **`测试触发链/_p8src/`**（含 `p8-del.mp4`、`p8-del.nfo`、`p8-del.srt`、`p8-self.mp4` 四个副本），于是隔离映射同步时还会在 `_iso_p8/_p8src/` 下**多生成 4 个 `.strm`**。
这**不影响**任何判据（判据只数 `p8-*.strm`），但必须记账并在阶段收尾时清理：

```bash
# 云端副本清单（只读；disk_list 有缓存，仅作存在性参考）
get "disk_list?cid=$CLOUD_TEST_CID" | jq -r '.data.items[]|select(.name=="_p8src")|{id,name,is_dir}' \
  | tee "$EVID/p8-cloud-p8src.txt"
# 收尾：网页端把 测试触发链/_p8src 整个目录删到回收站（不要让应用去删）
```

> 如果不想产生这层云端副本：把 `source` 改成**只含待传文件的最末级目录**（本卡就是这么做的——`_p8src` 这个名字就是为它准备的），或者接受副本、按上面两步清理。

**8-2 建隔离映射并同步（生成隔离 `.strm`）**

```bash
mkiso p8-iso "$MEDIA/_iso_p8"
synciso p8-iso
ls -l "$MEDIA/_iso_p8" | tee "$EVID/p8-iso-list.txt"
ls "$MEDIA/_iso_p8" | grep -cE '^p8-(del|self)\.strm$' | tee "$EVID/p8-iso-count.txt"   # 期望 2
rc_eq    # E13：records == strmcount + 隔离目录 .strm 数
```

> ⚠️ 隔离目录里除了 `p8-del.strm` / `p8-self.strm`，还会有 `测试触发链` 下**其它媒体**生成的 `.strm`（`t1-a.*`、`t3-01~10` 等）。**那些一个都不许删**——每个 `.strm` 都对应一个真实云端文件，删它等于删云端。本阶段只碰 `p8-*`。

**8-3 打开反向删除，等基准与快照就绪**

```bash
post save_config '{"strm_reverse_delete":true}' | okj && echo CFG-OK
waitst p8-on '.data.enabled==true and .data.running==true and .data.snapshot_count>0' 90
st p8-on
# 期望：enabled=true running=true snap>=2 pending=0 pc=0 failed=0 intents=0 gd=0
sleep 15; st p8-on2   # 再等一个 tick，确认没有自发墓碑
```

**8-4 E1 主链路：删一个本地 `.strm` → 云端进回收站**

```bash
TARGET=$MEDIA/_iso_p8/p8-del.strm
precheck "$TARGET" | tee -a "$EVID/p8-precheck.log"     # 必须 PASS
rm -f "$TARGET"                                          # 单文件删除＝测试动作；不要 rm -rf
echo "removed $(date +%T)"
waitst p8-e1 '.data.intents.total>=1' 60
sleep 20; st p8-e1-after
# 期望：pending=0（墓碑已执行完）failed=0 pc=0
#      intents.by_state.deleted>=1
#      guard_degraded=0
get strm_job >/dev/null; jq -r '.data.intents.by_state' "$EVID/st-p8-e1-after.json"
```

**云端侧核对（不能用 disk_list 证明"已删"）**：

```bash
# ① run-log 必须出现这一行（N = 侧车数量，p8-del 有 .nfo + .srt → 期望 2）
rloggrep '反向删除：删除 1 个媒体' | tail -3      # E9：日志在 $D/run-log.ndjson，没有 logs/ 目录

# ② 账本里该路径的记录必须已被移除
jq -r --arg p "$MEDIA/_iso_p8/p8-del.strm" \
  'to_entries[]|select(.value.path==$p)|.key' "$D/p115assistant_strm_records.json" | wc -l   # 期望 0

# ③ 意图终态：deleted
jq -r --arg p "$MEDIA/_iso_p8/p8-del.strm" \
  '.entries[$p] | {state,source,last_error}' "$D/strm_delete_intents.json"

# ④ 115 网页端/App：回收站里应有 p8-del.mp4 + p8-del.nfo + p8-del.srt（人工目视确认）
```

**8-5 自清理不落墓碑（**本阶段最关键的一条**）**

云端删一个文件、让**同步的 `walkRemove`** 去删本地 `.strm`，验证它**不产生墓碑、不产生意图、不触发云端删除**。

```bash
# ① 先在 115 网页端把 p8-self.mp4 删到回收站（人工操作，仅这一个文件）
#    删完在网页端回收站确认它确实在里面
echo "请先在网页端删掉 $CLOUD_TEST_PATH/p8-self.mp4，然后回车"
read -r _

# ② 跑隔离映射同步：walkRemove 会删掉本地 p8-self.strm
synciso p8-iso
ls "$MEDIA/_iso_p8" | grep -cE '^p8-self\.strm$' | tee "$EVID/p8-self-local.txt"   # 期望 0（本地已被自清理）
rloggrep '删除失效 STRM' | wc -l | tee "$EVID/p8-self-log.txt"                 # 期望 1 行（E9）

# ③ 立刻看：不该有墓碑、不该有 sync 意图
st p8-self-instant
sleep 40; st p8-self-after          # 至少跨 2 个 tick（默认 10s/tick）
```

⑥ 的判据见下。**这条以前是空断言**（开关关着 `_tick` 不跑），**现在才第一次真正被验证**。

### ④ 等多久 / 等什么信号

- 8-3 打开开关后等 **≥2 个 tick**（默认 10s/tick，取 30s）再动手。
- 8-4 删本地后：事件通道 300ms 防抖 + 800ms 批次冷却 + 一轮 drain → 通常 **≤5 秒**执行；给 **60s** 余量。
- 8-5 云端删后：同步本身（隔离映射秒级）+ 之后 **≥2 个 tick（40s）** 观察快照通道有没有补记。

### ⑤ 观测点

| 观测面 | 命令 | 期望 |
| --- | --- | --- |
| 反向删除状态 | `st p8-*` | `enabled/running=true`；`snap>=2` |
| 墓碑 | `.data.tombstones` | 8-4 后 `pending=0`；8-5 后**四项全 0** |
| 意图 | `.data.intents.by_state` | 8-4 新增 1 条 `deleted`；8-5 **不新增**（尤其不新增 `scan`/`sweep`） |
| guard/熔断 | `.data.guard_degraded` | **保持 0**（本阶段不该有任何拦截） |
| 账本 | `records` 条数 | 8-4 减 1、8-5 减 1 |
| run-log | `反向删除：删除 1 个媒体 + N 个附属` | 8-4 恰好 1 条；8-5 **0 条**（没有第二次云端删除） |
| 历史 | 界面「历史」里 `反向删除` | 8-4 一条 `ok:true` |

### ⑥ 通过判定（六条全真才过）

| # | 比较式 | 有效性 | 含义 |
| --- | --- | --- | --- |
| P8-a | 8-4 后 `tombstones.pending==0 && failed==0` | `[有效:开关=on]` | 事件通道执行完并清墓碑 |
| P8-b | 8-4 后 `intents.by_state.deleted>=1` 且该路径 `state=="deleted"` | `[有效:开关=on]` | 先记账后删除的终态（P0-1） |
| P8-c | 8-4 后该路径账本记录数 `==0`，`records` 减 1 | 有效 | `deleted` 后清账本 |
| P8-d | 8-5 后 `tombstones` **四项全 0** 且 `intents.total` 与 8-4 结束时相同 | `[有效:开关=on]` ← **这就是 0–7 里的空断言** | 同步自清理不落墓碑/不落意图（`noteSelfUnlink` + `_selfCleaned` + `removedByCleanup` 三条豁免同时生效） |
| P8-e | 8-5 期间 `grep -c '反向删除：'` 不增加 | `[有效:开关=on]` | 自清理**没有**引发云端删除 |
| P8-f | `guard_degraded==0` | `[有效:开关=on]`（off 时恒 0 无意义） | 正常路径没被守卫/熔断误拦 |

> **额外记录（不判过）**：`trigger_test.strm` 的 mtime/哈希在本阶段会变（整树同步重写 `expires`/`sign`），**不要拿它比对**。

### ⑦ 中止条件（比 0–7 更硬）

| 现象 | 立即动作 |
| --- | --- |
| **任何非 `测试触发链/` 的云端文件被删** | **立刻** `post save_config '{"strm_reverse_delete":false}'` → 停机 → 从 115 回收站恢复 → 报告，本卡作废重来 |
| `intents.by_state.unresolved` / `failed` 出现 | 关开关、停手，把 `st-*.json` + run-log 全文留档（说明坐标解析或删除失败，可能是映射/账号问题） |
| 8-5 后 `tombstones.pending_confirm>0` 或新增 `source in (scan,sweep)` 意图 | 关开关，说明 `_selfCleaned` 豁免没生效（TTL 过期或进程重启过），按 `generated/115pan-walkremove-intent-defect.md` §8 排查 |
| `guard_degraded>0` | 关开关，看 run-log `反向删除已拦截` 的 reason（绝大多数是输出根身份/可读性问题） |
| 8-4 跑完 60s 仍 `pending>0` | 停，不要反复 `rm` 试；看 `last_result` 与 run-log |
| 打开开关后 `snapshot_count==0` | 停：说明隔离映射没生效或目录不可读，别在无快照的情况下继续 |

### ⑧ 复位

```bash
# ① 关反向删除（必须先关，再做任何清理）
post save_config '{"strm_reverse_delete":false}' | okj && echo OFF-OK
waitst p8-off '.data.enabled==false' 60

# ② 收尾三件套（见附录 A）：保留映射与目录，或停机清 records+intents
#    本阶段建议：保留 p8-iso 映射与 $MEDIA/_iso_p8 目录，供阶段 11 演练"三件套"时统一收尾。
st p8-final
echo "strmcount=$(strmcount)  iso=$(isostrm)  records=$(rcount)  intents=$(icount)"; rc_eq
```

**回滚验收**：`strm_reverse_delete=false`、`tombstones` 四项 0、`intents` 不再增长、`strmcount` 回到 3013（隔离目录不在 `Strm` 树下，所以它**不该**影响 `strmcount`）。云端被删的 `p8-del.*` / `p8-self.mp4` 从回收站恢复后，`synciso p8-iso` 能把对应 `.strm` 重新生成。

---

## 阶段 9 · E2 扫描通道 + 待确认队列 + 显式授权

> **风险：中高。** 会 `confirm` 掉 1 个云端测试文件（在 `测试触发链/p9sub/deepB/` 下）；注入步骤会**重命名隔离子目录**（不影响生产、不影响映射根身份）。
> **核心断言**：E2（`origin=snapshot`）**永不自动执行**，只能人工 `confirm`；`dismiss` = 放弃删除 + 撤销意图 + 允许重建。

### ① 前置条件

```bash
st p9-pre
cfgv strm_reverse_delete            # 期望 false（9-3 才打开）
echo "intents=$(icount)  records=$(rcount)"
ls -d "$MEDIA/_iso_p9" 2>/dev/null || echo "iso-p9 待创建（正常）"
```

### ② 要改的配置

| 键 | 改前 | 改后 | 何时 | 方式 |
| --- | --- | --- | --- | --- |
| （无） | — | — | 先建隔离映射 | `mkiso p9-iso "$MEDIA/_iso_p9"`（source 仍为 `测试触发链` 根 cid） |
| `strm_reverse_delete` | `false` | **`true`** | 9-3 | `post save_config '{"strm_reverse_delete":true}'` |
| `strm_delete_poll_seconds` | `10` | 保持 `10` | — | 不改（tick 快，便于观察） |

### ③ 要做的操作

**9-1 云端准备（人工，只在 `测试触发链/` 内）**

**为什么要走 `disk_mkdir` 而不是 `upload_once`（待修 #15）**：`upload_once` 只会按 `source` 的**末级目录名**在云端建**一层**同名目录，`target_path` 里的多层结构会被忽略 → 它没法把文件投到 `测试触发链/p9sub/deepA/` 这种三层路径。所以多层结构必须**逐层 `disk_mkdir`**，文件靠**人工上传**（或复用已有多层结构 + 现成 records）。

```bash
T=$CLOUD_TEST_CID
# ① 逐层建：先取父 cid，再建下一层。1.6.6 起 cid 为空会被后端拒绝（不会再静默建到云端根）
P9=$(get "disk_list?cid=$T" | jq -r '.data.items[]|select(.name=="p9sub" and .is_dir)|.id')
if [ -z "$P9" ]; then
  post disk_mkdir "{\"cid\":\"$T\",\"name\":\"p9sub\"}" | okj && echo "p9sub 已建"
  P9=$(get "disk_list?cid=$T" | jq -r '.data.items[]|select(.name=="p9sub" and .is_dir)|.id')
fi
[ -n "$P9" ] || { echo "STOP: 取不到 p9sub 的 cid（disk_list 有缓存；确认目录真的建成了）"; }
A=$(get "disk_list?cid=$P9" | jq -r '.data.items[]|select(.name=="deepA" and .is_dir)|.id')
if [ -z "$A" ]; then post disk_mkdir "{\"cid\":\"$P9\",\"name\":\"deepA\"}" | okj && echo "deepA 已建"; fi
B=$(get "disk_list?cid=$P9" | jq -r '.data.items[]|select(.name=="deepB" and .is_dir)|.id')
if [ -z "$B" ]; then post disk_mkdir "{\"cid\":\"$P9\",\"name\":\"deepB\"}" | okj && echo "deepB 已建"; fi
echo "P9=$P9 A=$A B=$B" | tee "$EVID/p9-cids.txt"
```

> 上面两次 `disk_list` 若因为缓存没看到刚建的目录，**不要连建两次**（1.6.6 前会死锁，1.6.6 起失败会刷缓存）：等 1 秒再列一次即可，或直接看 `message` 是否报「名称已存在」。

**② 文件投放：人工上传**（网页端/App 拖上去，唯一可靠的多层投放方式）。

```bash
# 本地先造两个小文件，供你拖拽上传（避免用真实媒体）
SRC=$MEDIA/_p9src; mkdir -p "$SRC"
dd if=/dev/urandom of="$SRC/p9-a.mp4" bs=1024 count=64 status=none
dd if=/dev/urandom of="$SRC/p9-b.mp4" bs=1024 count=64 status=none
ls -l "$SRC" | tee "$EVID/p9-src.txt"
echo "请把 p9-a.mp4 上传到 测试触发链/p9sub/deepA/，p9-b.mp4 上传到 测试触发链/p9sub/deepB/，然后回车"
read -r _
```

```bash
SRC=$MEDIA/_p9src; mkdir -p "$SRC"
dd if=/dev/urandom of="$SRC/p9-a.mp4" bs=1024 count=64 status=none
dd if=/dev/urandom of="$SRC/p9-b.mp4" bs=1024 count=64 status=none
ls -l "$SRC" | tee "$EVID/p9-src.txt"

# 只读确认云端结构（disk_list 有缓存，仅作"存在性"参考，不能用来证明"已删"）
get "disk_list?cid=$CLOUD_TEST_CID" | jq -r '.data.items[]|select(.name=="p9sub")|{id,name,is_dir}' \
  | tee "$EVID/p9-cloud-sub.txt"
```

**9-2 建隔离映射并同步（只生成这 2 个 `.strm`）**

```bash
mkiso p9-iso "$MEDIA/_iso_p9"
synciso p9-iso
find "$MEDIA/_iso_p9" -name '*.strm' | sort | tee "$EVID/p9-iso-tree.txt"
# 期望至少含：$MEDIA/_iso_p9/p9sub/deepA/p9-a.strm、$MEDIA/_iso_p9/p9sub/deepB/p9-b.strm
#（`测试触发链` 下其它媒体也会一起生成 .strm，属正常；本阶段只碰 p9sub/ 下这两个）
jq -r '[to_entries[]|select(.value.mapping_id=="p9-iso")|.value.cloud_path] | sort[]' \
  "$D/p115assistant_strm_records.json" | tee "$EVID/p9-records-cloud.txt"
# 期望两行都以 /媒体库/已整理/测试触发链/p9sub/deep 开头
```

**9-3 打开反向删除，等快照就绪**

```bash
post save_config '{"strm_reverse_delete":true}' | okj && echo CFG-OK
waitst p9-on '.data.enabled==true and .data.running==true and .data.snapshot_count>=2' 90
st p9-on
# 期望：enabled/running=true、snap>=2、tombstones 四项 0、guard_degraded=0
```

**9-4 盲区注入（A 组：制造一条 E2）**

`fs.watch` 是按 **inode** 挂的：把子目录改名、再用同名新建一个，新目录**收不到任何事件**，于是只能靠 `_tick` 扫描推断 —— 这正是 E2 的判据场景。

> **两条时序要求**（1.6.7 起更关键）：
> 1. `mv → mkdir → cp → rm` 必须**在一条命令里一气呵成**，确保在下一个 tick（默认 10s）之前完成。否则 `syncWatchTargets` 会给新目录开 watcher，删除就会走 **E1**（落 armed 墓碑），而不是我们要验的 E2。
> 2. 1.6.7 的 C 会**丢弃陈旧 watcher 的事件**（inode 不符），所以"旧名字那个 watcher 把删除报成旧路径"的老毛病不会再有 —— 但**别因此放松**：本步骤要的是"没有事件",不是"靠豁免兜住"。

```bash
DA=$MEDIA/_iso_p9/p9sub/deepA
mv "$DA" "$DA.old" && mkdir -p "$DA"
cp -a "$DA.old/p9-a.strm" "$DA/p9-a.strm"
touch -d '10 minutes ago' "$DA/p9-a.strm"
rm -f "$DA/p9-a.strm"                       # 无事件删除（watcher 仍盯着 deepA.old 的 inode）
echo "injected A at $(date +%T)"
```

> ⚠️ **注入后到 9-6 结束之前，绝对不要跑 `synciso`**（同步会把文件重建、并顺手撤掉墓碑，判据就没了）。
> ⚠️ **不要动 `deepA.old/`**：它仍在被旧 watcher 盯着，里面那份 `p9-a.strm` 一旦被删就会走 **E1**（真删云端）。

**9-5 等 E2 推断（连续 2 轮缺失才进待确认）**

```bash
waitst p9-e2 '.data.tombstones.pending_confirm>=1' 120
st p9-e2
jq -r '.data.confirm_queue[]? | {path,origin,state,armed}' "$EVID/st-p9-e2.json" | head -5
# 期望：pending_confirm>=1、pending==0、origin=snapshot、armed=false
sleep 60; st p9-e2-wait
# 期望：等 60s 期间云端零删除（run-log 无新增 '反向删除：删除 1 个媒体'）
rloggrep '反向删除：删除 1 个媒体' | wc -l | tee "$EVID/p9-b-count.txt"          # E9：记下基线计数
```

**9-6 `dismiss`：放弃删除 → 撤销意图 → 允许重建**

```bash
P=$MEDIA/_iso_p9/p9sub/deepA/p9-a.strm
post strm_delete_resolve "$(jq -nc --arg p "$P" '{action:"dismiss",paths:[$p]}')" | tee "$EVID/p9-dismiss.json"
sleep 5; st p9-after-dismiss
# 期望：pending_confirm 减 1、confirm_queue 里没有它、intents 里该路径消失
synciso p9-iso
find "$MEDIA/_iso_p9" -name 'p9-a.strm' | sort | tee "$EVID/p9-rebuild.txt"   # 期望 deepA/p9-a.strm 回来了
```

**9-7 `confirm`：指名授权才真删（B 组）**

```bash
DB=$MEDIA/_iso_p9/p9sub/deepB
mv "$DB" "$DB.old" && mkdir -p "$DB"
cp -a "$DB.old/p9-b.strm" "$DB/p9-b.strm"
touch -d '10 minutes ago' "$DB/p9-b.strm"
rm -f "$DB/p9-b.strm"
waitst p9-e2b '.data.tombstones.pending_confirm>=1' 120

P2=$MEDIA/_iso_p9/p9sub/deepB/p9-b.strm
jq -r '.data.confirm_queue[].path' "$EVID/st-p9-e2b.json" | head -5   # 确认里面有 $P2
post strm_delete_resolve "$(jq -nc --arg p "$P2" '{action:"confirm",paths:[$p]}')" | tee "$EVID/p9-confirm.json"
sleep 10; st p9-after-confirm
rloggrep '反向删除：删除 1 个媒体' | tail -2                                    # E9
jq -r --arg p "$P2" '.entries[$p] | {state,source}' "$D/strm_delete_intents.json"   # 期望 deleted
# 云端：网页端回收站里应出现 p9-b.mp4（人工确认）
```

**9-8 负向：不指名不能执行**

```bash
post strm_delete_resolve '{"action":"confirm","paths":[]}' | tee "$EVID/p9-nopaths.json"
# 期望：{"success":false,"message":"没有选择要处理的条目"}
post strm_delete_resolve '{"action":"nuke","paths":["/tmp/x.strm"]}' | tee "$EVID/p9-badaction.json"
# 期望：{"success":false,"message":"未知的处理方式"}
st p9-negative   # 期望墓碑数量不变、云端无新增删除
```

### ④ 等多久

- 打开开关后 ≥2 tick（30s）。
- 注入后 E2 要**连续 2 轮缺失**（10s/tick）→ 20–30s；给 120s 余量。
- `dismiss`/`confirm` 是同步调用 + 一轮 drain → ≤15s。
- 9-5 的"云端零删除"要**观察满 60s**（覆盖 6 个 tick）。

### ⑤ 观测点

| 观测面 | 期望 |
| --- | --- |
| `tombstones.pending_confirm` | 注入后 +1；`dismiss`/`confirm` 后回落 |
| `tombstones.pending` | **全程 0**（E2 绝不自动执行） |
| `confirm_queue[].origin` | `snapshot`、`armed=false` |
| `intents.by_state` | `dismiss` 后该条消失；`confirm` 后 `deleted+1` |
| run-log | `反向删除：删除 1 个媒体` **只在 9-7 之后**出现 1 次 |
| 重建 | 9-6 `synciso` 后 `deepA/p9-a.strm` 回来（1 个） |

### ⑥ 通过判定（五条）

| # | 比较式 | 有效性 |
| --- | --- | --- |
| P9-a | 注入后 `pending_confirm>=1` 且 `pending==0` | `[有效:开关=on]` |
| P9-b | 注入后观察 **60s**，`grep -c '反向删除：删除 1 个媒体'` **不增加** | `[有效:开关=on]` |
| P9-c | `dismiss` 后：`pending_confirm` 减 1、该路径 intent 不存在、`synciso` 后 `.strm` 重建为 1 | `[有效:开关=on]` |
| P9-d | `confirm` 后：该路径 intent `state=="deleted"`、墓碑清空、run-log 出现 1 次 `删除 1 个媒体`、账本记录被移除 | `[有效:开关=on]` |
| P9-e | `paths:[]` 与非法 `action` 都被拒（`success==false`），且墓碑数不变 | 有效（与开关无关） |

### ⑦ 中止条件

| 现象 | 动作 |
| --- | --- |
| **`dismiss`/`confirm` 之前就发生了云端删除** | **立刻关开关** + 停机：这是"E2 自动执行"的严重回归（设计上永不自动），留全量证据回报 |
| `pending_confirm` 里出现**非隔离路径**（例如生产 `Strm/` 下的文件） | 关开关：说明孤儿 records 把别的输出根扫进了快照（见 `115pan-orphan-records-defect.md`） |
| 9-5 等待期间 `pending_confirm` 自己消失 | 说明有同步把文件重建了（多半是别处触发了整树同步），重做 9-4 |
| `confirm` 后 `state=="unresolved"` | 记录即可（坐标不可解析），**不要**反复 confirm；本阶段期望是 `deleted`，若为 `unresolved` 说明记录/坐标有问题，停并留档 |
| 误动 `deepA.old/` 触发 E1（run-log 出现 `反向删除：`） | 立刻关开关，记录被删的云端文件（应是 `p9-a.mp4` 或 `p9-b.mp4`），从回收站恢复后重做本阶段 |

### ⑧ 复位

```bash
post save_config '{"strm_reverse_delete":false}' | okj && echo OFF-OK
waitst p9-off '.data.enabled==false' 60

# 清掉残留的 pending_confirm（只撤销意图，不动云端）
get strm_delete_status | jq -r '.data.confirm_queue[].path' > "$EVID/p9-queue.txt"
while read -r p; do
  [ -n "$p" ] && post strm_delete_resolve "$(jq -nc --arg p "$p" '{action:"dismiss",paths:[$p]}')" >/dev/null
done < "$EVID/p9-queue.txt"

# 让 walkRemove 把 deepA.old / deepB.old 里的残留 .strm 自清理掉（带豁免，不落墓碑）
synciso p9-iso
st p9-final
echo "intents=$(icount)  records=$(rcount)"
```

**回滚验收**：开关 `false`、`pending_confirm==0`、`intents` 不再增长、`$MEDIA/_iso_p9`（含 `deepA.old`/`deepB.old`）目录仍在、云端 `p9-b.mp4` 在回收站里。

---

## 阶段 10 · 守卫与熔断（可观测部分）+ 终态语义

> **风险：中。** 守卫/熔断的设计目标是"**冻结，不删**"；本阶段最坏结果是产生一批 `pending_confirm`（`dismiss` 收尾），不会误删云端。
> **诚实声明**：`_verifyOutputRoot` 的"**事件通道被守卫拦住**"分支在真机上无法在不破坏 watch 的前提下确定性制造（换目录 inode 就会同时让 watcher 失效）。所以本阶段验证的是：① 守卫健康时不误拦；② **输出根被替换时云端零删除**（安全属性，不限定具体拦截通道）；③ 熔断分支（能确定性驱动 `guard_degraded`）。见附录 C。

### ① 前置条件

```bash
st p10-pre
cfgv strm_reverse_delete        # 期望 false
df -h /vol1 | tail -1
ls -d "$MEDIA/_iso_p10" 2>/dev/null || echo "iso-p10 待创建（正常）"
```

### ② 要改的配置

| 键 | 改前 | 改后 | 何时 |
| --- | --- | --- | --- |
| `strm_reverse_delete` | `false` | **`true`** | 10-2 |
| 同上 | `true` | `false` | ⑧ |

### ③ 要做的操作

**10-1 准备：1 个媒体 + 隔离映射 + 开开关**

```bash
SRC=$MEDIA/_p10src; mkdir -p "$SRC"
dd if=/dev/urandom of="$SRC/p10-guard.mp4" bs=1024 count=64 status=none
post upload_once "$(jq -nc --arg s "$SRC" --arg cid "$CLOUD_TEST_CID" --arg tp "/测试触发链" \
   '{source:$s,target_cid:$cid,target_path:$tp}')" > "$EVID/p10-upload.json"
sleep 30
mkiso p10-iso "$MEDIA/_iso_p10"
synciso p10-iso
ls "$MEDIA/_iso_p10" | grep -c 'p10-guard.strm' | tee "$EVID/p10-count.txt"   # 期望 1

post save_config '{"strm_reverse_delete":true}' | okj && echo CFG-OK
waitst p10-on '.data.enabled==true and .data.snapshot_count>=1' 90
st p10-on
jq -r '.data.watching[] | {dir,ok,error}' "$EVID/st-p10-on.json"   # 期望 ok=true
# 期望：guard_degraded==0（守卫健康、不误拦）
```

**10-2 输出根被替换：安全属性 = 云端零删除**

```bash
G=$MEDIA/_iso_p10
mv "$G" "$G.away" && mkdir -p "$G"
cp -a "$G.away/p10-guard.strm" "$G/p10-guard.strm"
touch -d '10 minutes ago' "$G/p10-guard.strm"
rm -f "$G/p10-guard.strm"              # 新目录没有被 watch → 只能靠 _tick 推断
echo "root replaced at $(date +%T)"
sleep 90; st p10-root-replaced
rloggrep '反向删除：删除 1 个媒体' | wc -l | tee "$EVID/p10-root-count.txt"        # 期望与替换前相同（E9）
```

> **判定口径**：这一条**只判"云端零删除"**。`guard_degraded` 允许仍为 0，`pending_confirm` 也允许不出现：
> - 1.6.6 及以前：新目录不在 watch 里 → 事件不到，只能靠 E2 推断（可能出 `pending_confirm`）；
> - **1.6.7 起**：即使旧 watcher 还活着，`_onWatchEvent` 的 inode 校验也会把事件丢弃 → **可能连 `pending_confirm` 都没有**，这正是"更安全"的表现。
> 所以判据只认「`reverse_delete=true` 期间 90s 内 `反向删除：删除 1 个媒体` 计数不增加」，**不要**因为 `pending_confirm==0` 判失败。

**10-3 恢复输出根 + 清队列**

```bash
G=$MEDIA/_iso_p10
rmdir "$G" 2>/dev/null || mv "$G" "$G.new-broken"
mv "$G.away" "$G"                      # 原 inode 回来 → 身份与 watch 都恢复
sleep 15; st p10-restored
jq -r '.data.confirm_queue[].path' "$EVID/st-p10-restored.json" > "$EVID/p10-queue.txt"
while read -r p; do
  [ -n "$p" ] && post strm_delete_resolve "$(jq -nc --arg p "$p" '{action:"dismiss",paths:[$p]}')" >/dev/null
done < "$EVID/p10-queue.txt"
sleep 5; st p10-queue-cleared     # 期望 pending_confirm==0
```

**10-4 熔断（可选，~8 分钟）：这是唯一能确定性驱动 `guard_degraded` 的路径**

```bash
SRC=$MEDIA/_p10bsrc; mkdir -p "$SRC"
i=1; while [ "$i" -le 51 ]; do dd if=/dev/urandom of="$SRC/p10-b$i.mp4" bs=1024 count=4 status=none; i=$((i+1)); done
post upload_once "$(jq -nc --arg s "$SRC" --arg cid "$CLOUD_TEST_CID" --arg tp "/测试触发链" \
   '{source:$s,target_cid:$cid,target_path:$tp}')" > "$EVID/p10b-upload.json"
sleep 150
mkiso p10b-iso "$MEDIA/_iso_p10b"
synciso p10b-iso
ls "$MEDIA/_iso_p10b" | grep -c '^p10-b.*\.strm$' | tee "$EVID/p10b-count.txt"   # 期望 51
waitst p10b-snap '.data.snapshot_count>=51' 150

# 30 秒窗口内连续删 51 个（阈值 50）
for f in "$MEDIA"/_iso_p10b/p10-b*.strm; do
  precheck "$f" >/dev/null || { echo "PRECHECK FAIL $f"; break; }
  rm -f "$f"
done
sleep 20; st p10b-breaker
rloggrep '反向删除熔断' | tail -3                                              # E9
jq -r '.data.guard_degraded' "$EVID/st-p10b-breaker.json"       # 期望 >=51
rloggrep '反向删除：删除 1 个媒体' | wc -l                                     # 期望 0（一条都没删云端，E9）
```

**10-5 `absent` 终态：云端先没、本地后删**

```bash
echo "请先在网页端把 $CLOUD_TEST_PATH/p10-guard.mp4 删到回收站，然后回车"; read -r _
sleep 5
GP=$MEDIA/_iso_p10/p10-guard.strm
precheck "$GP" | tee -a "$EVID/p10-precheck.log"   # 必须 PASS（云端删了不影响本地文件与账本）
rm -f "$GP"
waitst p10-absent '.data.intents.by_state.absent>=1' 90
st p10-absent
jq -r --arg p "$GP" '.entries[$p] | {state,source}' "$D/strm_delete_intents.json"   # 期望 absent
jq -r --arg p "$GP" '[to_entries[]|select(.value.path==$p)]|length' \
   "$D/p115assistant_strm_records.json"                                              # 期望 0（absent 清账本）
```

**10-6 `unresolved` 终态：映射缺失 → 不动云端、保留账本**

```bash
# ① 先删掉 p10b-iso 映射（它的 records 变成孤儿，阶段 11 会统一收尾）
post delete_strm_mapping '{"id":"p10b-iso"}' | okj && echo MAP-DEL-OK
sleep 5; st p10-unres-pre

# ② 从熔断留下的待确认里指名一条执行 → 期望 unresolved（映射没了，不敢猜云端）
P3=$(jq -r '.data.confirm_queue[0].path // empty' "$EVID/st-p10-unres-pre.json")
echo "P3=$P3"
[ -n "$P3" ] && post strm_delete_resolve "$(jq -nc --arg p "$P3" '{action:"confirm",paths:[$p]}')" \
  | tee "$EVID/p10-unres.json"
sleep 10; st p10-unres-after
jq -r --arg p "$P3" '.entries[$p] | {state,source,last_error}' "$D/strm_delete_intents.json"
# 期望：state=="unresolved"、last_error 含"云端坐标无法解析"
jq -r --arg p "$P3" '[to_entries[]|select(.value.path==$p)]|length' "$D/p115assistant_strm_records.json"
# 期望：1（unresolved 保留账本 —— P0-2 要求，删了就没证据）
rloggrep '反向删除：删除 1 个媒体' | wc -l                                     # 期望 0（云端未动，E9）
```

### ④ 等多久

- 10-2 根替换后 **观察 90s**（9 个 tick），确认没有任何云端删除。
- 10-4 上传 51 个文件：约 **2–3 分钟**（含 1 QPS 与上传冷却）；同步秒级；删除循环必须在 **30 秒窗口**内完成。
- 10-5/10-6：`confirm` 后 ≤15s；`absent` 走 E1，≤60s。

### ⑤ 观测点

| 观测面 | 期望 |
| --- | --- |
| `watching[].ok` | 10-1 全 `true` |
| `guard_degraded` | 10-1 为 0；10-4 后 `>=51`；10-2**允许仍为 0**（见判定口径） |
| `tombstones.pending_confirm` | 10-2 后可能 +1；10-3 后回落 0 |
| `tombstones.pending` | 10-4 熔断后**不再增长**（冻结条目不算 pending） |
| `intents.by_state` | 出现 `absent>=1`、`unresolved>=1` |
| run-log | `反向删除熔断`（10-4）、`反向删除：删除 1 个媒体` **只允许 absent/unresolved 期间为 0** |

### ⑥ 通过判定（六条）

| # | 比较式 | 有效性 |
| --- | --- | --- |
| P10-a | 10-1：`watching[].ok` 全 true、`guard_degraded==0`、`snapshot_count>=1` | `[有效:开关=on]` |
| P10-b | 10-2：根被替换后 90s 内**云端零删除**（`反向删除：删除` 计数不增加） | `[有效:开关=on]`（**只判安全属性**，不判拦截通道） |
| P10-c | 10-3：恢复根后 `pending_confirm` 可被 `dismiss` 清到 0 | `[有效:开关=on]` |
| P10-d | 10-4：出现 `反向删除熔断`、`guard_degraded>=51`、**51 个云端文件一个都没删** | `[有效:开关=on]`（可选） |
| P10-e | 10-5：`state=="absent"`、账本记录被清、账上无新增云端删除 | `[有效:开关=on]` |
| P10-f | 10-6：`state=="unresolved"`、**账本记录保留**、云端未动 | `[有效:开关=on]` |

### ⑦ 中止条件

| 现象 | 动作 |
| --- | --- |
| 10-2 期间**出现任何云端删除** | **立刻关开关** + 停机：输出根被替换还能删云端 = 最严重缺陷，留全量证据回报 |
| 10-4 的 51 个文件里有任何一个被删 | 停：熔断阈值没拦住。改为**逐个删 + 每个间隔 2s** 重跑；仍漏则记缺陷 |
| `guard_degraded` 涨了但 `pending_confirm` 没涨 | 停：冻结没落盘，检查 `strm_delete_tombstones.json` 可写性与磁盘空间 |
| 10-6 的 `confirm` 把云端删了（state=deleted） | 停：映射已删还能按名字匹配到文件 = 危险的"按名兜底"生效了，必须留档回报 |
| 恢复根后 `watching[].ok=false` | 停：`post save_config '{"strm_reverse_delete":false}'` → `true` 重置，再不行重启应用 |

### ⑧ 复位

```bash
post save_config '{"strm_reverse_delete":false}' | okj && echo OFF-OK
waitst p10-off '.data.enabled==false' 60

# 清全部待确认（只撤意图，不动云端）
get strm_delete_status | jq -r '.data.confirm_queue[].path' > "$EVID/p10-all-queue.txt"
while read -r p; do
  [ -n "$p" ] && post strm_delete_resolve "$(jq -nc --arg p "$p" '{action:"dismiss",paths:[$p]}')" >/dev/null
done < "$EVID/p10-all-queue.txt"

st p10-final
echo "intents=$(icount)  records=$(rcount)"
jq -r '.strm_mappings[].id' "$D/p115assistant_config.json" | tee "$EVID/p10-mappings-final.txt"
```

**回滚验收**：开关 `false`、`pending_confirm==0`、`guard_degraded` 停止增长、`strm_mappings` 里只剩生产那条 + 本卡建的隔离映射（`p10-iso`；`p10b-iso` 已按 10-6 删除）、云端 `测试触发链/` 下未出现非预期删除。

## 阶段 11 · 意图台账保留 / 裁剪 + 孤儿 records 预防演练

> **风险：低。** 不动云端。但**需要停机窗口**（改 3 个 JSON 文件 + `records` 清理）。
> **本阶段是"两次踩坑"的正式收尾**：把隔离映射用"三件套"干净拆掉，并验证拆完 `intents` 不会被扫描器补记回来。

### ① 前置条件

```bash
st p11-pre
echo "intents=$(icount)  records=$(rcount)  strmcount=$(strmcount)  iso=$(isostrm)"; rc_eq
jq -r '.strm_mappings[].id' "$D/p115assistant_config.json" | tee "$EVID/p11-mappings.txt"
ls -d "$MEDIA"/_iso_p* 2>/dev/null | tee "$EVID/p11-iso-dirs.txt"
# 期望：能看到 p8-iso / p9-iso / p10-iso（p10b-iso 已在阶段 10 删除）
```

### ② 要改的配置

| 键 | 改前 | 改后 | 用途 |
| --- | --- | --- | --- |
| `strm_intent_max_entries` | `500` | **`10`**（临时） | 验证"溢出只淘汰终态" |
| 同上 | `10` | `500`（⑧ 复位） | — |
| `strm_intent_retention_days` | `90` | 保持（不改：90 天内无法验证时间淘汰） | — |

> 改这两个键会让 `_intentLedger` 重建（重新读盘），不会删数据。

### ③ 要做的操作

**11-1 终态淘汰：条目从 >10 削到 ≤10，且 pending 不受影响**

```bash
# ① 先造出至少 12 条终态：把 p9/p10 期间产生的 pending_confirm 全部 dismiss，
#    再对 1 条可解析的执行 confirm（产生 deleted），其余保留 absent/unresolved 终态。
st p11-before
jq -r '.data.intents.by_state' "$EVID/st-p11-before.json"

# ② 压上限
post save_config '{"strm_intent_max_entries":10}' | okj && echo CFG-OK
sleep 2
# ③ 触发一次写入（prune 在 record/mark 时执行）：在隔离目录里制造 1 条 absent 即可
#    最省事的触发：dismiss 一条（会 revive + save）
get strm_delete_status | jq -r '.data.confirm_queue[0].path // empty' > "$EVID/p11-p.tmp"
P=$(cat "$EVID/p11-p.tmp"); [ -n "$P" ] && post strm_delete_resolve "$(jq -nc --arg p "$P" '{action:"dismiss",paths:[$p]}')" >/dev/null
sleep 3
st p11-after-limit
jq -r '.data.intents.total, .data.intents.by_state' "$EVID/st-p11-after-limit.json"
# 期望：total<=10（终态被淘汰），pending/pending_confirm 类条目仍在（不被淘汰）
```

**11-2 孤儿 records 预防演练（**本阶段必须做**）**

按 `generated/115pan-orphan-records-defect.md`：删映射**必须**和清 records、清 intents 在同一个停机窗口里做。

```bash
# ① 停应用（docker 路径，1.6.5 部署单里的同一条）
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi \
  -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli stop p115assistant'

# ② 备份（三份都要）
TS=$(date +%Y%m%d-%H%M%S); B=$EVID/backup-p11-$TS; mkdir -p "$B"
cp -a "$D/p115assistant_config.json"        "$B/"
cp -a "$D/p115assistant_strm_records.json"  "$B/"
cp -a "$D/strm_delete_intents.json"         "$B/"
sha256sum "$B"/*.json | tee "$B/SHA256SUMS"

# ③ 找出孤儿：mapping_id 不在 config.strm_mappings 里（含 once:）
jq -r --slurpfile cfg "$D/p115assistant_config.json" '
  ($cfg[0].strm_mappings // [] | map(.id)) as $ids
  | [to_entries[]
     | select((.value.mapping_id // "") as $m | ($m != "") and (($ids | index($m)) == null))
     | .key]
  | length' "$D/p115assistant_strm_records.json" | tee "$EVID/p11-orphans.txt"

# ④ 清孤儿 records（只删 mapping_id 已不存在的键）
jq --slurpfile cfg "$D/p115assistant_config.json" '
  ($cfg[0].strm_mappings // [] | map(.id)) as $ids
  | with_entries(select((.value.mapping_id // "") as $m
      | ($m == "") or (($ids | index($m)) != null)))' \
  "$D/p115assistant_strm_records.json" > "$B/records.cleaned.json"
jq -e 'type=="object"' "$B/records.cleaned.json" >/dev/null && echo RECORDS-JSON-OK
jq -r 'length' "$B/records.cleaned.json"

# ⑤ 清 intents（证据已在 $B 与 $EVID）
jq '.entries |= {}' "$D/strm_delete_intents.json" > "$B/intents.cleared.json"
jq -e '.schema==1 and (.entries|length==0)' "$B/intents.cleared.json" >/dev/null && echo INTENTS-JSON-OK

# ⑥ 原子替换
cp -a "$B/records.cleaned.json" "$D/p115assistant_strm_records.json.new"
mv -f "$D/p115assistant_strm_records.json.new" "$D/p115assistant_strm_records.json"
cp -a "$B/intents.cleared.json" "$D/strm_delete_intents.json.new"
mv -f "$D/strm_delete_intents.json.new" "$D/strm_delete_intents.json"

# ⑦ 起应用
docker run --rm --entrypoint sh \
  -v /run/trim_app_cgi:/run/trim_app_cgi -v /run/com.trim.app.center.sock:/run/com.trim.app.center.sock \
  -v /run/com.trim.app.center.web.sock:/run/com.trim.app.center.web.sock \
  -v /usr/trim/bin:/usr/trim/bin:ro -v /etc/trim:/etc/trim:ro \
  postgres:18.6 -c '/usr/trim/bin/appcenter-cli start p115assistant'
sleep 20
```

**11-3 重启后复核（关键：35 秒后再看一次，覆盖一轮 30s 扫描）**

```bash
st p11-post
sleep 35; st p11-post2
echo "intents=$(icount)  records=$(rcount)  strmcount=$(strmcount)  iso=$(isostrm)"; rc_eq
```

### ④ 等多久

- `max_entries` 生效：`save_config` 后 2–3s（下一次 `record/mark` 触发 prune）。
- 停机窗口：整个 11-2 约 **3–5 分钟**（含重启与 20s 起服）。
- 重启后必须 `sleep 35` 再复核一次（关闭态扫描 30s 一轮）。

### ⑤ 观测点

| 观测面 | 期望 |
| --- | --- |
| `intents.total` | 11-1 后 ≤10（终态被削）；11-2 后 **0** |
| `intents.by_state.pending / pending_confirm` | 11-1 期间**不被淘汰**（这是已知缺陷：pending 不参与 prune） |
| `records` | 清孤儿后 = `strmcount`（隔离目录不在 `Strm` 树内，所以 = 3013 ± 生产变化） |
| 重启后 35s | `intents` 仍 0（扫描器没有把孤儿补记回来） |
| run-log | 无 `删除意图扫描：新增 N 条` 的持续刷屏 |

### ⑥ 通过判定（五条）

| # | 比较式 | 有效性 |
| --- | --- | --- |
| P11-a | 压 `max_entries=10` 后 `intents.total<=10` 且**终态条目被削**、`pending` 类保留 | 有效（与反删开关无关） |
| P11-b | 清孤儿 records 后 `records == strmcount` | 有效 |
| P11-c | 清 intents 后 `intents.total==0`，重启 +35s 仍为 0 | 有效 |
| P11-d | `records` 清理**只**删掉 `mapping_id` 不存在的键（备份文件里能逐条对上） | 有效 |
| P11-e | 重启后 `strm_delete_status.intents.load_error==""` 且 `schema==1` | 有效 |

### ⑦ 中止条件

| 现象 | 动作 |
| --- | --- |
| 清理后 `records` 条数 < `strmcount` | **停**：说明误删了生产记录 → 用 `$B/p115assistant_strm_records.json` 原样恢复 → 重启 → 回报 |
| 清理后 `intents` 在 35s 内自己涨回来 | 停：孤儿没清干净（`mapping_id` 还有残留或文件真的不存在）→ 用 `p11-orphans.txt` 对照 |
| `jq -e` 校验失败 | **不要** `mv`，直接恢复备份；JSON 损坏会被应用改名 `.corrupt-*` 并从空台账继续 |
| 停机期间有人访问应用/上传 | 记一笔（会影响 records 变化），必要时重做本阶段 |

### ⑧ 复位

```bash
post save_config '{"strm_intent_max_entries":500}' | okj && echo LIMIT-RESTORED
sleep 2; cfgv strm_intent_max_entries     # 期望 500
st p11-final
echo "intents=$(icount) records=$(rcount) strmcount=$(strmcount) iso=$(isostrm)"; rc_eq
```

**回滚验收**：`max_entries=500`、`intents==0`、`records==strmcount`、应用运行中、`测试触发链/` 下文件未被改动。

---

## 阶段 12 · 破坏性上传分支 + 危险组合硬拦（**唯一会删本地真实文件的阶段**）

> **风险：最高。** `upload_delete_source=true` 会在上传成功后**删掉本地源文件**。因此本阶段**只允许**在一次性拷贝目录上做：`$MEDIA/_p12src/`（内容从别处 `cp` 而来，随时可重建）。
> **绝对禁止**把 `upload_delete_source` 开到生产上传映射上（`媒体库 → link`、`媒体库2 → link - other`）。本阶段的所有上传映射必须是**新建的隔离映射**，用完即删。

### ① 前置条件

```bash
st p12-pre
cfgv upload_delete_source          # 必须 false
cfgv upload_conflict_policy        # 必须 ask 或 adopt（reupload 会被硬拦）
cfgv strm_reverse_delete           # 必须 false（本阶段不做反向删除）
jq -r '.upload_mappings[] | {id,name,source,target_cid,enabled}' "$D/p115assistant_config.json"
```

### ② 要改的配置

| 键 | 改前 | 改后 | 何时 |
| --- | --- | --- | --- |
| `upload_delete_source` | `false` | **`true`** | 12-3（硬拦验证通过后） |
| 同上 | `true` | `false` | ⑧ 立刻复位 |

### ③ 要做的操作

**12-1 硬拦验证（不产生任何副作用，先做）**

```bash
# ① 构造"上传源与 STRM 输出目录重叠"：把 upload_delete_source 开着 + 建重叠映射 → 必须被拒
post save_config '{"upload_delete_source":true,"strm_reverse_delete":false}' | okj && echo CFG-ON

# 重叠源必须挑一个"**已经是某个 STRM 映射 target**"的目录（隔离的 iso-p9），
# 这样才会真的撞上重叠校验；绝不能拿生产 Strm 去试。
OV=$MEDIA/_iso_p9
[ -d "$OV" ] || OV=$MEDIA/_iso_p10
mkdir -p "$OV"
post save_upload_mapping "$(jq -nc --arg s "$OV" \
   '{id:"p12-overlap",name:"校验-重叠",source:$s,target_cid:"3515773356727076347"}')" \
  | tee "$EVID/p12-overlap.json"
# 期望：success=false，message 含「不能重叠」

# ② 构造"重传覆盖 × 反向删除"：必须被拒
post save_config '{"upload_conflict_policy":"reupload","strm_reverse_delete":true}' \
  | tee "$EVID/p12-reupload.json"
# 期望：success=false，message 含「不能同时开」

# ③ 复位这两项
post save_config '{"upload_conflict_policy":"ask","strm_reverse_delete":false}' | okj && echo RESET-OK
st p12-hard
```

**12-2 造一次性拷贝源 + 隔离上传映射**

```bash
SRC=$MEDIA/_p12src; mkdir -p "$SRC"
rm -f "$SRC"/p12-copy.mp4 "$SRC"/p12-copy.nfo   # 只删本阶段自己的文件，不用 rm -rf
cp -a "$MEDIA/_p8src/p8-del.mp4" "$SRC/p12-copy.mp4" 2>/dev/null \
  || dd if=/dev/urandom of="$SRC/p12-copy.mp4" bs=1024 count=64 status=none
printf 'p12 copy nfo\n' > "$SRC/p12-copy.nfo"
ls -l "$SRC" | tee "$EVID/p12-src-before.txt"

post save_upload_mapping "$(jq -nc --arg s "$SRC" \
   '{id:"p12-iso",name:"校验-一次性上传",source:$s,target_cid:"3515773356727076347"}')" \
  | tee "$EVID/p12-map.json"
```

> **禁投区声明**：从这个时刻起 `$MEDIA/_p12src/` 是"丢进去就会被上传、且开开关后会被删源"的目录，测试期间**不要往里放任何你要保留的东西**。

**12-3 打开删源开关并上传**

```bash
post save_config '{"upload_delete_source":true}' | okj && echo DELETE-SOURCE-ON
cfgv upload_delete_source          # 期望 true

post upload_once "$(jq -nc --arg s "$SRC" --arg cid "$CLOUD_TEST_CID" --arg tp "/测试触发链" \
   '{source:$s,target_cid:$cid,target_path:$tp}')" | tee "$EVID/p12-upload.json"
sleep 30
ls -l "$SRC" | tee "$EVID/p12-src-after.txt"
# 期望：p12-copy.mp4 已不存在（被删源）；.nfo 是否被删取决于 upload_include_sidecars
jq -r 'keys[]|select(test("p12-copy"))' "$D/p115assistant_upload_records.json" | tee "$EVID/p12-records.txt"
rloggrep 'p12-copy' | tail -5                                                  # E9
```

**12-4 立即复位开关（不要等收尾）**

```bash
post save_config '{"upload_delete_source":false}' | okj && echo DELETE-SOURCE-OFF
cfgv upload_delete_source        # 期望 false
```

**12-5 负向：关掉开关后不再删源**

```bash
cp -a "$MEDIA/_p8src/p8-del.nfo" "$SRC/p12-copy2.nfo" 2>/dev/null || printf 'p12 b\n' > "$SRC/p12-copy2.nfo"
dd if=/dev/urandom of="$SRC/p12-copy2.mp4" bs=1024 count=64 status=none
post upload_once "$(jq -nc --arg s "$SRC" --arg cid "$CLOUD_TEST_CID" --arg tp "/测试触发链" \
   '{source:$s,target_cid:$cid,target_path:$tp}')" > "$EVID/p12-upload2.json"
sleep 30
ls -l "$SRC" | tee "$EVID/p12-src-after2.txt"
# 期望：p12-copy2.mp4 仍在（开关已关，不删源）
```

### ④ 等多久

- 上传：`upload_once` → 队列空 ≤60s（4KB/64KB 单文件）。
- 删源发生在**每个文件上传成功之后**，所以看 `$SRC` 的 `ls` 变化即可，不需要等队列。
- 判据必须在 `sleep 30` 之后再取（避免与上传并发读到中间态）。

### ⑤ 观测点

| 观测面 | 期望 |
| --- | --- |
| 硬拦 ① | `success==false`，文案含「本地目录和输出目录不能重叠」 |
| 硬拦 ② | `success==false`，文案含「不能同时开『反向删除』」 |
| 12-3 | `$SRC/p12-copy.mp4` **消失**；`upload_records` 有 `p12-copy` 键；run-log 有上传成功行 |
| 12-4 | `upload_delete_source=false` 读回一致 |
| 云端 | `测试触发链/` 下出现 `p12-copy.mp4`（网页端目视；`disk_list` 有缓存，只作参考） |

### ⑥ 通过判定（四条）

| # | 比较式 | 有效性 |
| --- | --- | --- |
| P12-a | 重叠组合被拒（`success==false` 且文案含「不能重叠」） | 有效（硬拦在 save 时生效，与开关状态无关） |
| P12-b | `reupload × reverse_delete` 被拒（文案含「不能同时开」） | 有效 |
| P12-c | `upload_delete_source=true` 时：上传成功后**本地源文件被删**（`ls` 为证），且账本有记录 | 有效 |
| P12-d | 关掉开关后**不再删源**（用第二个拷贝验证：`$SRC/p12-copy2.mp4` 上传后仍存在） | 有效 |

> P12-d 的步骤就是 ③ 里的 **12-5**（关开关后上传第二个拷贝，源文件必须还在）。

### ⑦ 中止条件

| 现象 | 动作 |
| --- | --- |
| **任何生产上传映射的源目录出现文件消失** | **立刻** `post save_config '{"upload_delete_source":false}'` → 停机 → 从备份/回收站恢复 → 回报，本卡作废 |
| 硬拦没拦住（`success==true`） | 停：这是危险组合防线失守，**不要继续任何上传**，留 `p12-overlap.json` 全文回报 |
| `p12-copy.mp4` 上传失败但源被删 | 停：说明删源与上传结果判定错位（致命），立刻关开关 + 留 log |
| 云端出现非预期目录（例如自适应建了子目录） | 停，核对 `test` 目录结构后再继续 |

### ⑧ 复位

```bash
# ① 开关
post save_config '{"upload_delete_source":false}' | okj
cfgv upload_delete_source        # 期望 false

# ② 删隔离上传映射（不动生产映射）
post delete_upload_mapping '{"id":"p12-iso"}' | okj && echo UPLOAD-MAP-DEL
post delete_upload_mapping '{"id":"p12-overlap"}' | okj || true

# ③ 恢复一次性拷贝源（本阶段允许删这个目录，但更稳妥是留着）
ls -l "$MEDIA/_p12src" | tee "$EVID/p12-src-final.txt"

# ④ 云端清理：网页端把 p12-copy.mp4 移入回收站（**不要用 API 批量删**）
st p12-final
jq -r '.upload_mappings[].id' "$D/p115assistant_config.json" | tee "$EVID/p12-maps-final.txt"
```

**回滚验收**：`upload_delete_source=false`、`upload_mappings` 里只剩生产的两条（`媒体库`、`媒体库2`）、`strm_reverse_delete=false`、`intents` 不增长。

---

## 附录 A · 隔离映射与目录的"三件套"收尾（**唯一允许清理的方式**）

> 背景：`delete_strm_mapping` **不清 `records`**；records 里的孤儿键会让关闭态扫描器把"文件不见"推成 `source=sweep` 意图（详见 `generated/115pan-orphan-records-defect.md`）。所以清理必须**停机、三件一起做**：

```bash
# 0) 停应用（docker 路径）
# 1) 备份 config / records / intents
# 2) 删隔离映射（应用停机时改 config 里的 strm_mappings 数组，或起服后用 delete_strm_mapping）
# 3) 清 records 里这些 mapping_id 的键（jq with_entries）
# 4) 清 intents 里对应路径的条目（jq with_entries）
# 5) 起应用 → sleep 35 → 断言 intents==0、records==strmcount
```

**永远不要**用 `rm -rf` 删隔离目录（会立刻触发 sweeper 推意图）。目录留着不会影响任何判据——它在 `Strm` 树之外，`strmcount` 数不到它。

---

## 附录 B · 判红总表（出现任一条 → 立刻关开关 → 停机 → 回报）

1. **任何非 `测试触发链/` 的云端文件被删或进回收站。**
2. **任何生产映射的源目录（`link`、`link - other`）出现文件消失。**
3. `E2`（`origin=snapshot`）在**没有 `confirm`** 的情况下产生云端删除。
4. 守卫/熔断生效期间仍发生云端删除（`guard_degraded>0` 且有 `反向删除：删除` 日志）。
5. `intents` 出现**非本次动作**导致的增长（尤其 `source in (scan,sweep)` 在没有任何人工删文件的情况下上涨）。
6. `records` 条数 < `strmcount`（误删生产记录）。
7. `strm_delete_intents.json` / `records.json` 出现 `.corrupt-*` 文件。

## 附录 C · 本卡明确**不验证**的项（写进报告，不要假装验过）

1. **`failed` 终态（重试 5 次）**：需要 115 接口/网络异常注入，本卡不做（`STRM_DELETE_TOMBSTONE_MAX_ATTEMPTS=5`）。只验证 `deleted`/`absent`/`unresolved`。
2. **`strm_intent_retention_days=90` 的时间淘汰**：90 天内无法验证，只验证 `max_entries` 的数量淘汰。
3. **真实挂载断开**（输出根不可读）：不做（会牵动整个介质库）。
   **连带说明**：`_verifyOutputRoot` 的「**事件通道被守卫拦住**」这条分支**未验证**——真机上换掉输出根 inode 的同时 watcher 也会失效（`_watchTargets` 仍按旧 inode 挂着），事件根本到不了守卫。阶段 10-2 因此只断言"根被替换时云端零删除"这一**安全属性**，不限定拦截通道；`guard_degraded` 的计数正确性由阶段 10-4 的熔断分支覆盖。
4. **熔断的 40 集真实场景**（正常删一季不误触）：本卡用 51 个受控文件反向验证阈值，不做"41 集不触发"的正面验证。
5. **`upload_delete_source=true` 时的侧车独立删源语义**：只验证"上传成功后源消失"，不逐个验证 `.nfo/.srt` 的删源时机（受 `upload_include_sidecars` 影响）。
6. **"网页端删除 → 同步可见"的目录级延迟**：这是**开放问题**（#14），不是"本卡不验"——实验 A（单文件）已证明无延迟，实验 B（整目录）有反例但没测干净。受控实验步骤与判读表见 `generated/115pan-open-defects.md` **#14**（可执行命令在 `115pan-deploy-1.6.7.md` §7）；结论出来之前，**报告里必须并列写两个实验，不能合成一个结论**。

## 附录 D · 每个阶段结束的回报模板

```
阶段 N：通过 / 不通过
起点：strmcount=… records=… intents=… tombstones=…
终点：同上
关键计数：deleted=? absent=? unresolved=? pending_confirm=? guard_degraded=?
run-log 证据：$EVID/st-*.json、$EVID/*.json、日志片段
云端影响：测试目录删了哪些（逐个列名 + 都在回收站）
异常/偏差：
回滚：已回滚 / 未回滚（原因）
下一步建议：继续阶段 N+1 / 停
```

---

## 附录 E · 真机勘误（E7–E15，阶段 8 跑完后回写）

> 来源：阶段 8 真机执行暴露的 8 处"卡与实际不符"（E7–E14），外加本轮连带修正的一条（E15）。
> **0–7 卡已同步改过**（其末尾「真机勘误（E7–E15）」是同一张表的摘要版）；编号承接 0–7 卡原有的 E1–E6。

| # | 卡里原来写的 | 实际（真机） | 根因 | 本卡已改 |
| --- | --- | --- | --- | --- |
| **E7** | `SOCK=/vol1/@appdata/p115assistant/app.sock` | **`/vol1/@appcenter/p115assistant/app.sock`** | socket 在安装目录（`@appcenter`），不在数据目录（`@appdata`） | §0.4 助手块 |
| **E8** | `mkiso` 用 `source_path` | 字段是 **`source_name`** | 映射对象字段名；写错不报错，只是源路径没存下来 | §0.6 `mkiso`；`source_path` 已零命中（正文） |
| **E9** | `grep ... "$D"/logs/*` | 只有 **`$D/run-log.ndjson`**（`{t,l,y,x}`）与 **`$D/app.log`** | 没有 `logs/` 目录 | §0.4 新增 `rlog/alog/rloggrep`，全文 9 处 `grep` 已替换 |
| **E10** | 铁律 1 / E4：隔离目录 `/vol1/p115-test-evidence/iso-pN/` | 必须 **`/vol1/1000/媒体库/_iso_pN`** | `TRIM_DATA_ACCESSIBLE_PATHS` 白名单不含 `p115-test-evidence`，`save_strm_mapping` 直接拒 | §0.3 铁律 1、§0.4 变量、全文 `$ISO/iso-pN` → `$MEDIA/_iso_pN` |
| **E11** | 8-1：`SRC=$ISO/src-p8` 当 `upload_once` 的 `source` | 必须放媒体库白名单下 → `$MEDIA/_p8src` | `_authorizedLocalPath()` 对 `source` 与 `target_dir` 用**同一套**白名单 | §0.4 变量、8-1/9-1/10-1/10-4/12-2 的 `SRC` |
| **E12** | `st()` 里 `cq:(.data.confirm_queue\|length)` | **`.data.confirm_queue.total`** | `confirm_queue` 是 `{total,items}` 对象，`\|length` 恒为 2 → 会让人误判"有待确认" | §0.4 `st()` |
| **E13** | 8-3 前置：`records == strmcount` | **`records == strmcount + 隔离目录 .strm 数`** | `records` 记所有映射，`strmcount` 只数生产 `Strm` 树 | §0.4 新增 `isostrm/rc_eq`；阶段 8/9/10/11 的计数断言全部改为 `rc_eq` |
| **E14** | （缺）`upload_once` 行为说明 | 按 `source` 末级目录名在云端**多建一层同名目录**放副本，**忽略 `target_path` 多层结构** | `upload_once` 的落地规则 | 8-1 已加说明 + 云端副本清单/清理命令 |
| **E15** | `rm -rf` 隔离目录（0–7 卡 E4 收尾、阶段 3 ⑧） | 删映射**不清 `records`** → 删目录后关闭态扫描器把"记录在、文件不在"推成 `source=sweep` 意图 | `delete_strm_mapping` 不碰 records（见 `115pan-orphan-records-defect.md`） | 本卡 §0 铁律 3（原本就禁）、附录 A 三件套；0–7 卡已同步改 |

### E.1 改完后的自检（本卡所有 bash 块已重跑 `bash -n`）

```bash
CARD=115pan-validation-steps-8-12.md
# 去掉本附录与注释行后再查（附录里当然会出现这些字样）
BODY(){ awk '/^## 附录 E · 真机勘误/{exit} {print}' "$CARD"; }
CODE(){ BODY | grep -v '^[[:space:]]*#' | grep -v '^[[:space:]]*>'; }   # 去注释 + 去引用块说明文字

CODE | grep -n 'appdata/p115assistant/app.sock'   # 期望 0
CODE | grep -n 'source_path'                      # 期望 0（字段必须是 source_name；说明文字里提到不算）
CODE | grep -n 'logs/\*'                          # 期望 0（用 rloggrep）
CODE | grep -n 'confirm_queue|length'             # 期望 0（用 .total）
CODE | grep -n 'p115-test-evidence/iso'           # 期望 0（隔离目录必须在媒体库下）
CODE | grep -nE '\$ISO([^_]|$)'                   # 期望 0（变量已拆为 $MEDIA/$EVID）
awk '/^[`]{3}bash/{n++} END{print n+0}' "$CARD"    # 块数（用于对照 bash -n 结果）
```

### E.2 阶段 8 状态与结论（回写进卡）

- 阶段 8 已标 **✅ 已通过（1.6.5 真机）**，六条判据全过，且**六条都是真断言**（开关 `on` 期间 `_tick` 连续 100 秒真跑）。
- **P8-d「自清理不落墓碑」真机成立**：`walkRemove` 删有账本记录的失效 `.strm` 时，墓碑四项全 0、`intents` 不增、无第二次云端删除 —— `noteSelfUnlink`（事件通道）+ `_selfCleaned`（快照通道）+ `removedByCleanup`（账本清理通道）三条豁免同时生效。
- **8-4 的 `intents.deleted=1` 是正常终态**，不是异常：E1 设计就是"先记账 → 再删云端 → 终态 `deleted`"；判据看 `pending/unresolved/failed` 是否为 0，不看 `total`。
- 0–7 阶段那些"墓碑为 0"的判据当时是**空断言**（`strm_delete=false` → `_tick` 首行 `return`），本阶段起才是真断言。

---

## 附录 F · 待修/待验条目的"执行摘要"（**完整清单在别处，别在这里再记一份**）

> **单一来源**：`generated/115pan-open-defects.md`（A 卡错误 / B 代码缺陷 / C 开放问题 / D 工具限制，含每条的状态、影响面、修复方案、验证方式与"证据在哪"）。
> 本附录**只保留会改变运维动作的部分**；编号沿用那份清单的编号（1–18），不再重排。

### F.1 #13（已修 1.6.7）对本卡的三个动作要求

- **阶段 9 注入**：`mv → mkdir → cp → rm` 必须**在一条命令里一气呵成**（在下一个 tick 10s 之前完成），否则新目录会被开 watcher，删除走 **E1** 而不是要验的 **E2**。
- **阶段 9 判据**：1.6.7 起**不会**再落 `watch-unresolved`；判据是"无 `云端坐标解析失败` WARN、`intents` 不增"。
- **阶段 10-2 判据**：只认"**云端零删除**"；`guard_degraded==0`、`pending_confirm==0` 都**允许**（1.6.7 的 inode 校验会在事件入口丢弃陈旧事件）。
- **反向断言必须保住**：1.6.7 上线已复核「正常删除仍落 `watch` 意图 + 云端真删 + 删除计数 +1」。后续版本若再动 watcher，本卡 P8-a/P8-e 会立刻变红。

### F.2 #14（开放问题）—— 执行侧只记三句，别下结论

1. **单文件**：删完下一次同步就会清本地 `.strm`，**不用等**（实验 A 已证）。
2. **整目录**：删完如果本地 `.strm` 还在，**手动触发一次同步**；两次都没动再当异常报（实验 B 有反例，未测干净）。
3. **对外口径**：不说"网页端删除不会同步到本地"；也不承诺目录级"立刻可见"。
   → 受控实验步骤/判读表在 `115pan-open-defects.md` #14 与 `115pan-deploy-1.6.7.md` §7。

### F.3 #15（已改）：需要多层目录时怎么做

1. 目录用 `disk_mkdir` **逐层建**（`disk_list` 取父 cid → 建下一层 → 重取 cid；1.6.6 起空 cid 会被拒，安全）。
2. 文件用**人工上传**（网页端拖拽），这是目前唯一可靠的多层投放方式。
3. 或复用已有多层结构 + 现成 records（`p9sub/deepA`、`deepB`）。
4. `disk_list` 刚建的目录可能一次列不到：**不要连建两次**，等 1 秒再列，或看返回是否报「名称已存在」。
   → 可执行命令见本卡 9-1。

### F.4 阶段 10 的连带修正（已改好，等运维按新版走）

| 位置 | 原写法 | 现在 | 原因 |
| --- | --- | --- | --- |
| 10-2 判定口径 | 可能在等 `pending_confirm` | **只判"云端零删除"**；`pending_confirm` 允许为 0 | #13 修复后陈旧事件在入口就被丢弃 |
| 10-4 熔断（51 个） | 不变 | 不变 | 事件来自身份正确的 watcher，inode 校验通过 |
| 10-5 `absent` / 10-6 `unresolved` | 不变 | 不变 | 走 E1 正常路径 / 人工 confirm，与 watcher 无关 |
