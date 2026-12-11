# 115 网盘助手 1.6.3 · 真机校验执行卡（阶段 0–7，前段·不含任何删除动作）

> **适用范围**：只跑 0–7。阶段 8–12 涉及真实删除，本卡不包含，**不要顺手往后做**。
> **执行方式**：每阶段按 ①→⑧ 顺序做，每个 ⑥ 通过判定都是"全真才过"，有一条不真就停。
> **总时长**：135 分钟（含等待），建议预留 3 小时一次跑完前段。
> **不允许出现"看着差不多就过"**：所有判定都是比较式，或真或假，没有中间态。

## 执行状态板（2026-12-03 首轮真机）

| 阶段 | 状态 | 结论要点 |
| --- | --- | --- |
| 前置 A2 | ✅ 完成 | 三个危险开关已关并读回：`upload_delete_source=false`、`upload_generate_strm=false`、`strm_reverse_delete=false`；`/tmp/cfg0.canon`（sha256 `d2f17263…`）为改前指纹 |
| 0 基线 | ✅ 通过（4/4） | `BASELINE_STRM=3003`、`BASELINE_TESTOUT=2`、`SUB_CID=3515773356727076347`；70s 内 `strmcount` 不变 |
| 1 上传单边 | ✅ 通过（5/5） | 3 个 `t1-a.*` 全部**真上传**（非秒传，64KB 随机字节生效）落账本；`strmcount` 仍 3003；源未被删 |
| 2 STRM 单边 | ❌ v1 超时作废 → ✅ **v2 通过（4/4），3 秒跑完** | `dirs=1 filesFound=5 added=2 removed=0 errors=0 state=done`；`_iso_测试触发链/t1-a.strm` 199B，含 `pickcode=ctx1kwv1bib0qdb9v`、前缀 `http://10.10.10.3:3667`，与生产 `t1-a.strm` **字节完全相同**；`strmcount` 仍 3004 |
| 3 增量清理对照 | ✅ **③-A 通过（4/4）** | `incremental=false` → orphan 存活、`removed=0`；`=true` → orphan 消失、`removed=1`，日志 `[STRM] 删除失效 STRM：orphan-test.strm` + `失效清理：删除 1`；`intents=0`、墓碑四项 0（空断言）；`strm_incremental` 已还原 `true` |
| 4–7 | ⏸ 未执行 | 隔离映射已拆、`_iso_测试触发链` 已删、`strmcount=3004`，现场可直接继续 |

**当前现场（阶段 3 之后）**：三个危险开关仍为 `false`；`strm_delete_status.running=false`、墓碑四项 0、`intents.total=0`、`confirm_queue.total=0`；云端零动作（本轮**未做任何云端删除**，阶段 3 用本地 orphan 种子替代"网页删 `t1-a.mp4`"，验证的是同一条 `walkRemove` 路径且 `removed` 计数更干净）；`trigger_test.strm` sha256 `792e225e…` 未变、`trigger_test.nfo` `cb6eef5b…` 未变；`strm_mappings` 只剩原 `Strm通道` 一条；ERROR 累计仍为 1（`06:50:22 LINK 取链失败`，本轮无新增）。

> **一条贯穿全局的执行纪律（E4 + E6）**：在当前库规模（745 目录 / 9819 文件）下，**任何 `post strm_sync '{}'` 都视为不可执行**。要么带 `mapping_id` 只跑隔离映射，要么明确写下"本轮跳过、列为未验证项"。凡是判据里含"整树 `.strm` 计数/内容"的，一律改成"隔离目录里那一个文件"，不要为了跑通判据去等小时级任务。

---

## 前置章节 A · 风险评估与前提修正（**本节优先于后面所有阶段**）

> 触发原因：运维采集基线时发现三个危险开关**当前全部为开**，且两条上传映射与 STRM 映射指向同一个云端目录 `3397019246553726638`（`/媒体库/已整理`），三条链路构成闭环。原卡"阶段 0–7 不涉及删除"的假设**在当前配置下不成立**。
> 结论先说：**进测试前必须先关 `strm_reverse_delete`、`upload_delete_source`、`upload_generate_strm` 三项**，关掉后 0–7 才成立。代价是阶段 3 的"墓碑为 0"退化为空断言，该项验证顺延到阶段 8。

### A1. 三开配置下，逐阶段的真实删除行为

判定依据（全部来自代码，不是推测）：

- 删本地源：`_uploadOne` 成功后 `if (config.upload_delete_source) fs.unlinkSync(filePath)`（逐文件，只删成功项）。
- 删本地 `.strm`：`strm_incremental !== false` 时，`walkRemove(targetDir)` 删除**所有**不满足「`expectedByRel` 里有 / 属于别的映射 / mtime 晚于 `syncStartedAt - 5s`」的 `.strm`。**不要求账本里有记录，也不看 `expires`。**
- 删云端：只有 `strm_reverse_delete === true` 时才会发生。两条通道：
  - **E1 事件通道**（`_handleSettledPath`，`.strm` 被删 300ms 后复核）→ 直接建 `armed` 墓碑 → `_drainTombstones` **自动删云端**；
  - **E2 扫描通道**（`_tick` 快照差）→ 连续 2 轮缺失 → 只进 `pending_confirm`，**必须人工确认**才动云端。
  - 同步自身清理会先 `noteSelfUnlink(path)`，事件通道据此跳过（15s 标记）；扫描通道**不查**该标记，所以同步删掉的 `.strm` 仍可能在 2 轮后变成 `pending_confirm`。

| 阶段 | 会不会真删 | 删什么 / 触发点 |
| --- | --- | --- |
| 0 基线采集 | **不会**（只读）。但 `revoff()` 因 `enabled=true` 必然失败，卡在 G-3 / 阶段 0 ① | — |
| 1 上传单边 | **会，且必然** | `upload_delete_source=true` → `t1-a.mp4/.nfo/.srt` 上传后**本地源被删**；`upload_generate_strm=true` → 同时生成 `t1-a.strm`。P1-c/P1-d/P1-e 三条判据全部反向 |
| 2 STRM 单边 | **会删本地文件（非本阶段对象）** | `strm_incremental` 默认为真 → 第一次同步的 `walkRemove` 把 `Strm/测试触发链/trigger_test.strm` 当失效删掉；若生产侧有历史遗留 `.strm`（云端已无）会一并删 |
| 3 增量清理对照 | **会删本地 `.strm`（预期）+ 云端（非预期）** | 3-2/3-3 的同步清理会删 `t1-a.strm`（预期，self-unlink 抑制墓碑）；但 `reverse_delete=true` 时快照通道 2 轮后可能把它记成 `pending_confirm`，`tombstones` 断言随之失真。我们手工删云端 `t1-a.mp4` 是**本阶段唯一被授权的云端删除**（进回收站） |
| 4 闭环验证 | **不会**（前提：阶段 1 已关 `upload_delete_source`）。若漏关 → 上传 `t2-b` 后本地源被删 | — |
| 5 节奏与风控 | **不会**（前提：`upload_generate_strm=false`、`upload_delete_source=false`） | 10 个 `t3-*` 只上传，不生成 `.strm`、不删源 |
| 6 端口与基址 | **可能删本地 `.strm`** | 改端口/基址触发的整树同步同样走 `walkRemove`：任何"云端已无、本地还在、mtime 早于起点 5s"的 `.strm` 都会被清。改端口本身不删云端 |
| 7 签到与通知 | **不会**（无文件操作） | — |

补充一条容易被忽略的**外部风险**：只要上传映射是启用的，测试窗口内任何人往 `link/` 或 `link - other` 丢文件，都会被 watcher 自动上传（`upload_delete_source=true` 时还会删掉本地那份），并因为 `upload_generate_strm=true` 触发一次全量同步。测试期间这两条路径应当视为"禁投区"。

### A2. 前提修正：进测试前必须先关的三项

| 键 | 当前值 | 测试前改为 | 为什么必须关 |
| --- | --- | --- | --- |
| `strm_reverse_delete` | `true` | **`false`** | 它是唯一能自动删云端的通道。开着时：任何 `.strm` 消失（包括我们自己备份/恢复/同步清理）都可能是云端删除的起点；阶段 3 的"墓碑/意图为 0"会被 `pending_confirm` 污染。关掉后 `_tick()` 在函数第一行就 `return`，云端零动作 |
| `upload_delete_source` | `true` | **`false`** | 不关，往 `link/` 放测试文件=当场删本地源；P1-e"源还在"永远为假，且阶段 3 无法用 `t1-a.*` 做对照（源已经没了） |
| `upload_generate_strm` | `true` | **`false`** | 不关，上传成功即逐文件生成 `.strm` 并触发全量同步，阶段 1 的"单边"前提直接不成立（P1-c/P1-d 必假） |

保持不动：`enabled=true`、`watch_enabled=true`、`strm_copy_sidecar`、`strm_intent_*`、`strm_delete_poll_seconds`。`strm_incremental` **记录原值、不改**（它就是阶段 3 的被测变量）。

关掉这三项**不影响**的验证目标：阶段 1 的"上传成功/账本落盘/不生成 `.strm`"、阶段 2 的"云端→本地单向生成"、阶段 4 的"上传→生成"闭环（该阶段会临时把 `upload_generate_strm` 打开）、阶段 5 的节奏与风控、阶段 6 的端口与基址、阶段 7 的签到。

关掉之后**确实会失去**的验证目标（必须写进报告，不要假装验过）：

1. **"同步自清理不落墓碑"**：开关一旦为 false，`_tick()` 直接返回，`tombstones` 恒为 0，阶段 3 的这条断言变成空断言。真正验证它需要 `strm_reverse_delete=true` + 一个可控测试文件，**顺延到阶段 8**。
2. **"删源由开关控制"的对照**：0–7 只能验证"`false` 时源保留"，不能验证"`true` 时会删"。后者是破坏性动作，只能在阶段 8 用一次性拷贝做。

### A3. `trigger_test.strm` 的处置（结论：不复用、不手动移走、让它被同步清理）

**能不能用于测试：不能。** 三条理由：① 内容里的 `file_name=trigger_test.mkv` 与文件名 `.strm` 不对应，`.nfo` 内容为字面 `fake nfo`，无法交叉校验；② `sign` 是应用 HMAC 生成的，手工构造的签名无法保证能过 `verifyRedirectSignature`（复核方式要真机取链，本卡不做）；③ 它随时会被增量清理删掉，作为"稳定观测物"是不合格的对象。它的价值只剩"现场证据"，`cp` 一份到 `$EVID/quarantine/` 即可。

**留在原地会不会被判失效：会，且与 `expires` 无关。** 清理判据只有三条：不在本轮 `expectedByRel`、不属于其他映射、`mtime` 早于 `syncStartedAt - 5s`。`expires` 只被 `_strmContentFresh` 用来决定"要不要重写"，**从不参与"删不删"**。所以 `expires` 还剩 5 天完全不影响结论：只要云端 `/媒体库/已整理` 下没有 `测试触发链/trigger_test.mkv`，**第一次 `strm_incremental=true` 的同步就会把它删掉**（同步会先 `noteSelfUnlink`，所以不写墓碑、不落意图、不动云端；若云端恰好有这个 mkv，则它不会被删，而是被重写成应用生成的合法内容——两种情况都安全）。

**最省事的处置：原地别动。** 具体：

```bash
mkdir -p "$EVID/quarantine"
cp -a "$TEST_OUT/trigger_test.strm" "$EVID/quarantine/trigger_test.strm.evidence"
cp -a "$TEST_OUT/trigger_test.nfo"  "$EVID/quarantine/trigger_test.nfo.evidence"
sha256sum "$TEST_OUT/trigger_test.strm" | tee "$EVID/quarantine/trigger_test.sha256"
```

三个"不要"：

- **不要 `mv` 出目录**、**不要改名**、**不要 `rm`**。任何手动移除都会走 `_handleSettledPath` → 因为账本里没有它（`no_local_record`）→ 落一条 `unresolved` 删除意图。后果：`intents.total` 变 1（阶段 0/3 的 `revoff()` 与应用页状态长期不干净），且 `_projectionBlocked` 会永久否决该路径重建。这条路径**没有 API 可清**，只能改账本文件，别碰。
- 反过来说，**让同步自己删**是唯一"零残留"的移除方式：`walkRemove` 先打 self-unlink 标记再 `unlinkSync`，事件通道 `_consumeSelfUnlink` 直接返回，不落意图、不写墓碑。
- 删掉后 `trigger_test.nfo` 会留下（清理只扫 `.strm`）。这是预期残留，**不要顺手删**，它不影响任何判据。

### A4. 阶段正文的同步修改（**已全部落地，2026-12-03 真机首轮后回写**）

原先记的 6 条待改项，逐条状态：

| # | 事项 | 状态 |
| --- | --- | --- |
| 1 | 阶段 0 ② 表格 `upload_delete_source` 期望值 `true` → `false` | ✅ 已改，并补了 `upload_generate_strm` / `strm_reverse_delete` / `strm_incremental` 三行 + 硬门槛警告 |
| 2 | 阶段 1 ② 删掉"现场改两个开关"，改为前置校验 | ✅ 已改（② 现在是只读 `jq -e` 复核，① 加了三道 `STOP` 门槛） |
| 3 | P1-e 语义改写（只覆盖 `false` 分支） | ✅ 已改，并在判据里注明 `true` 分支顺延阶段 8 |
| 4 | 阶段 3 `tombstones==0` 降为空断言 | ✅ 已改（⑥ 第 3 条 + 阶段头提示） |
| 5 | 阶段 2 加证据保全、`BASELINE_STRM` 采集时点、后续期望减 1 | ✅ 已改归入勘误 E3（`BASE2` 口径）+ ⑧ 的动态自检公式 |
| 6 | 阶段 6 补"整树同步也会 `walkRemove`"风险提示 | ✅ 见下方提示块 |

新增（首轮真机后才发现，不在原清单里）：**E1** `post()` body 解析坑、**E2** `revoff()` 判据恒为假、**E4** 阶段 2/3 必须换成隔离映射口径、**E5** `/api/<action>` 路径、**E6** 全量同步性能缺陷定性。五条都在文末「勘误」章节。

### A5. 未被覆盖、必须在报告里写明的"未验证项"

1. `upload_delete_source=true` 时上传成功会删本地源（破坏性，顺延阶段 8）；
2. `strm_reverse_delete=true` 时"同步自清理不落墓碑"（开关关着，`tombstones` 恒 0，阶段 3 里是空断言，顺延阶段 8）；
3. `strm_incremental=false` 在**整树口径**下的行为（本轮只验了隔离映射口径，全树未跑完）；
4. `trigger_test.strm` 是否会被某次完整全量同步清掉（首轮 job 未走到 `walkRemove` 就被取消，观测顺延）。

---

| 阶段 | 内容 | 分钟 | 改配置？ |
| --- | --- | --- | --- |
| 0 | 基线采集 | 15 | **不改**（只读），但**前置 A2 的三项必须已关** |
| 1 | 上传单边 | 20 | **不改**（三项已在前置关闭；本阶段只校验） |
| 2 | STRM 单边（**v2 隔离映射**，见 E4） | 3（v1 整树口径 = 小时级，已废） | **不改**（只建一条临时映射 `test-isolated`） |
| 3 | 增量清理对照 | 15 | 改 1 个键（两次） |
| 4 | 闭环验证 | 20 | 改 1 个键 |
| 5 | 节奏与风控 | 20 | 改 3 个键 |
| 6 | 端口与播放地址 | 15 | 改 2 个键 |
| 7 | 签到与通知 | 10 | 改 2 个键（其中 1 个只是置同值） |

---

## 0. 一次执行：变量与工具函数（后面所有命令都依赖它）

新开一个 shell 会话，**先把这一整块粘进去**，之后再逐阶段复制命令。

```bash
SOCK=/vol1/@appcenter/p115assistant/app.sock     # E7：@appcenter，不是 @appdata（后者没有这个 socket）
D=/vol1/@appdata/p115assistant
BASE=/vol1/1000/媒体库
CLOUD_CID=3397019246553726638
TEST_SRC="$BASE/link/测试触发链"
TEST_OUT="$BASE/Strm/测试触发链"
EVID=/vol1/p115-test-evidence        # 只放证据：不参与 mapping/上传（E10：这里不在白名单，别拿它当 target_dir/source）
mkdir -p "$EVID"

get(){  curl -s --unix-socket "$SOCK" "http://localhost/api/$1"; }
# 注意 1：路径是 /api/<action>（经 fnOS 网关实测可用）。应用内部的 main.js 对 /action/<x> 也能路由，
#         但网关只放行 /api/*，走 /action/* 会拿到 404「未知动作」——别再改回去。
# 注意 2：所有 POST 必须带 X-Trim-Userid，否则后端直接 403「未授权：写操作仅允许经 fnOS 网关访问」。
#          （main.js 写端点防线：网关头非空 + 来源同源；本地 socket 无 Origin，只需补这个头。）
# 注意 3：body 必须走显式变量 + --data-raw。写成 -d "${2:-{\}}" 会被 bash 解析成「$2 再拼一个 }」，
#         体尾部多出一个右花括号 → 后端一律回 {"success":false,"message":"请求体不是 JSON"}。
post(){
  local _a="$1"; local _b="${2:-}"
  if [ -z "$_b" ]; then _b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$_a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' \
       --data-raw "$_b"
}
# 运行日志是结构化条目，不是纯文本：{t:"HH:MM:SS", l:"INFO", y:"UPLOAD", x:"正文"}
logtail(){ get log_tail | jq -r '.data.lines[] | "\(.t) \(.l) \(.y) \(.x)"'; }
# 等一轮 STRM 生成跑完（job 为 null 或已终态）；最长 10 分钟
sfinish(){ for i in $(seq 60); do
    get strm_job | jq -e '.data.job==null or (.data.job.state=="done") or (.data.job.state=="error") or (.data.job.state=="cancelled")' >/dev/null && return 0
    sleep 10; done; return 1; }
# 读单个配置值：cfgv relay_port
cfgv(){ get get_config | jq -r ".data$1"; }

# 三条队列必须空闲
idle(){   get upload_status | jq -e '.data.active==false and .data.pending==0' >/dev/null; }
jidle(){  get strm_job | jq -e '.data.job==null and .data.queue==0' >/dev/null; }
revoff(){ get strm_delete_status | jq -e '.data.enabled==false
  and .data.tombstones.pending==0 and .data.tombstones.failed==0
  and .data.tombstones.frozen==0 and .data.tombstones.pending_confirm==0
  and .data.intents.total==0
  and ((.data.confirm_queue.total // 0)==0)
  and (((.data.confirm_queue.items // [])|length)==0)' >/dev/null; }

# 计数与快照
strmcount(){ find "$BASE/Strm" -name '*.strm' | wc -l; }
snap(){ TS=$(date +%F-%H%M%S)
  get get_config | jq -S .data > "$EVID/cfg-$TS.json"
  get get_config | jq '{upload_mappings:.data.upload_mappings, strm_mappings:.data.strm_mappings}' > "$EVID/mappings-$TS.json"
  cp -a "$D/p115assistant_config.json" "$EVID/config-$TS.json"
  sha256sum "$D/p115assistant_config.json" | tee -a "$EVID/config.sha256"
  get strm_delete_status > "$EVID/strm-delete-status-$TS.json"
  get upload_status      > "$EVID/upload-status-$TS.json"
  get watcher_status     > "$EVID/watcher-status-$TS.json"
  echo "snapshot: $TS"; }

# 通用停止口令（任何异常，第一件事就是跑它）
STOP(){ post save_config '{"strm_reverse_delete":false}'
        post save_config '{"upload_delete_source":false}'
        post task_cancel '{"kind":"upload"}'
        post strm_cancel '{}'
        echo "STOP 已执行：反向删除关闭 / 删源关闭 / 上传已请求取消 / STRM 已请求取消"; }
```

**三条纪律（写死，不讨论）**

1. **`$TEST_OUT/trigger_test.strm`（207B，来源不明）禁止用于任何与删除相关的验证**。前段 0–7 本身不触发删除，但这条继续有效：不要 `rm` 它、不要 `mv` 它、不要把它当"我方生成物"做对照；阶段 3 的对照对象只能是 `t1-a.strm`。
2. **不要用 `upload_sweep`**。它会扫 `link - other`（3517 条），前段所有上传都用 `upload_once` 指向测试子目录 cid；只有阶段 4 允许走 watcher 自然触发。
3. **`disk_list` 有进程内缓存，没有 TTL，只有应用自己新建/改名/删除目录时才会清**（`_browseCache`，只在 `disk_mkdir`/`disk_rename`/`disk_delete` 里失效）。所以：**同一个 cid 在一个阶段里只允许列一次**，且必须列在"看第一次状态"的位置；**任何"删完后再列一次看没了"的用法都是错的**（会读到旧快照）。本卡已按这条改过：云端"已删/已存在"一律用 STRM 同步结果与本地账本判定，不用第二次 `disk_list` 复核。

---

## 1. 全阶段前置（跑阶段 0 之前逐条勾掉）

| # | 检查命令 | 期望 |
| --- | --- | --- |
| G-1 | `get get_config \| jq -e '.data.enabled==true'` | 退出码 0 |
| G-2 | `get watcher_status \| jq -e '.data.running==true'` | 退出码 0 |
| G-3 | `idle && jidle && revoff` | 退出码 0（三队列空闲、反向删除关、墓碑全 0） |
| G-4 | `ls "$TEST_SRC" \| wc -l` | `0` |
| G-5 | `ls "$TEST_OUT"` | 只有 `trigger_test.nfo`、`trigger_test.strm`（多出别的文件先停下问） |
| G-6 | `df -h /vol1 \| tail -1 \| awk '{print $4}'` | ≥ 100G |

任一不满足：**不要改任何配置**，记录现场后停止。

---

## 阶段 0 · 基线采集（15 min）

**目标**：把当前状态全部落档，后面八个阶段都跟它比。**本阶段一个配置都不改。**

### ① 前置条件

```bash
idle && jidle && revoff && echo "G0-OK"
get watcher_status | jq -e '.data.running==true' >/dev/null && echo "watcher OK"
ls -l --time-style=full-iso "$TEST_SRC" "$TEST_OUT" | tee "$EVID/p0-testdirs-before.txt"
```

三条命令都要打印 OK。任何一条失败 → 停止，不改配置。

### ② 要改的配置

**本阶段不改配置。** 只读落档。下面这些值必须是运维已知值，读出后与右列核对：

| 键 | 期望当前值 | 读法 |
| --- | --- | --- |
| `enabled` | `true` | `cfgv .enabled` |
| `checkin_notify` | `true` | `cfgv .checkin_notify` |
| `feishu_enabled` | `true` | `cfgv .feishu_enabled` |
| `strm_copy_sidecar` | `true` | `cfgv .strm_copy_sidecar` |
| `watch_enabled` | `true` | `cfgv .watch_enabled` |
| `strm_intent_max_entries` | `5000` | `cfgv .strm_intent_max_entries` |
| `strm_delete_poll_seconds` | `10` | `cfgv .strm_delete_poll_seconds` |
| `strm_intent_poll_seconds` | `30` | `cfgv .strm_intent_poll_seconds` |
| `checkin_time_range` | `"06:00-09:00"` | `cfgv .checkin_time_range` |
| `upload_delete_source` | **`false`**（前置 A2 已关，不是阶段 1 才关） | `cfgv .upload_delete_source` |
| `upload_generate_strm` | **`false`**（同上） | `cfgv .upload_generate_strm` |
| `strm_reverse_delete` | **`false`**（同上） | `cfgv .strm_reverse_delete` |
| `strm_incremental` | 记录原值即可，**本轮固定 `true`** | `cfgv .strm_incremental` |

与本表不符的键：**记到 `$EVID/p0-mismatch.md` 并继续**（不影响后续阶段的读数，但回滚以实测值为准）。

> ⚠️ 上表后三行是**硬门槛**，不是"记录即可"：`upload_delete_source` / `upload_generate_strm` / `strm_reverse_delete` 任一为 `true` → 回到前置 A2 先关掉，**不要开跑**。

### ③ 要做的操作

```bash
# 0-1 全量快照（配置 + 状态接口 + config 文件 sha256）
snap

# 0-2 云端目标目录与测试子目录 cid
get "disk_list?cid=$CLOUD_CID" | jq -r '.data.items[] | "\(.id)\t\(.is_dir)\t\(.name)"' | tee "$EVID/p0-cloud-children.txt"
SUB_CID=$(awk -F'\t' '$3=="测试触发链"{print $1}' "$EVID/p0-cloud-children.txt")
# 2026-12-03 实测默认值（云端「测试触发链」子目录）：3515773356727076347
# 解析为空时才回退到默认值；解析出别的值以实测为准，并把差异写进报告
[ -n "$SUB_CID" ] || SUB_CID=3515773356727076347
echo "SUB_CID=${SUB_CID:-<空>}" | tee "$EVID/p0-subcid.txt"

# 0-3 本地目录计数（阶段 2 之后要拿来比）
strmcount | tee "$EVID/p0-strmcount.txt"
find "$TEST_OUT" -maxdepth 1 -type f | wc -l | tee "$EVID/p0-testout-count.txt"
find "$BASE/link" -maxdepth 1 | wc -l | tee "$EVID/p0-link-count.txt"
find "$BASE/link - other" -maxdepth 1 | wc -l | tee "$EVID/p0-linkother-count.txt"

# 0-4 四本账读数（只读文件，不调云端）
for f in strm_delete_intents.json strm_delete_tombstones.json strm_watch_snapshot.json \
         p115assistant_upload_records.json p115assistant_strm_records.json \
         p115assistant_upload_conflicts.json; do
  printf '%-40s %s bytes\n' "$f" "$(stat -c%s "$D/$f" 2>/dev/null || echo missing)"
done | tee "$EVID/p0-ledgers.txt"

# 0-5 影子账本与日志基线
get shadow_report > "$EVID/p0-shadow.json"
logtail | tail -n 200 > "$EVID/p0-logtail.txt"

# 0-6 重叠校验（三个本地目录必须是平级兄弟；有输出即为重叠）
for s in "$BASE/link" "$BASE/link - other"; do
  rs=$(readlink -f "$s"); rt=$(readlink -f "$BASE/Strm")
  case "$rs/" in "$rt"/*) echo "OVERLAP: $rs inside $rt";; esac
  case "$rt/" in "$rs"/*) echo "OVERLAP: $rt inside $rs";; esac
done | tee "$EVID/p0-overlap.txt"
```

### ④ 等多久 / 等什么信号

```bash
sleep 70        # 让一轮 watcher（30s）+ 一轮删除意图扫描（30s）走完
strmcount | tee "$EVID/p0-strmcount-after.txt"
```

要等的信号：70 秒后 `p0-strmcount-after.txt` 与 `p0-strmcount.txt` **数值相同**（表示没有后台任务在偷偷生成/删除）。

### ⑤ 观测点

| 观测面 | 命令 | 记录到 | 基线值（当前） |
| --- | --- | --- | --- |
| 上传队列 | `get upload_status` | `p0`/`upload-status-*.json` | `active=false`、`pending=0`、`risk.limited=false` |
| STRM 队列 | `get strm_job` | 同上 | `job=null`、`queue=0` |
| 反向删除 | `get strm_delete_status` | `strm-delete-status-*.json` | `enabled=false`、`tombstones` 四项全 0、`intents.total=0`、`confirm_queue=[]` |
| 监听 | `get watcher_status` | `watcher-status-*.json` | `running=true`、`interval_ms=30000` |
| 影子账本 | `get shadow_report` | `p0-shadow.json` | `enabled=true`（本期不判内容） |
| 配置 | `get get_config` | `cfg-*.json` | 如上表 |
| 账本 | `ls -l $D/*.json` | `p0-ledgers.txt` | 只记大小，不判 |
| 配置指纹 | `sha256sum $D/p115assistant_config.json` | `config.sha256` | 追加一行（阶段末回滚要它） |

### ⑥ 通过判定（四条全真）

1. `test ! -s "$EVID/p0-overlap.txt"` → 重叠文件为空。
2. `idle && jidle && revoff` 退出码 0。
3. `get get_config | jq -e '.data.upload_delete_source==true or .data.upload_delete_source==false'` 退出码 0，且 `cfgv .strm_reverse_delete` == `false`。
4. `diff <(cat "$EVID/p0-strmcount.txt") <(cat "$EVID/p0-strmcount-after.txt")` 无输出（70s 内 .strm 数量没变）。

### ⑦ 中止条件

| 现象 | 立即动作 |
| --- | --- |
| `p0-overlap.txt` 非空 | `STOP`，**不改任何配置**，把文件发给主持人；这属于现网配置错误 |
| 墓碑任一项 > 0 | `STOP`，把 `strm_delete_status` 全文留档，不发任何删除请求 |
| `watcher_status.running=false` | 停止；先把 `watcher_status` 全文留档，再看 `get_config` 的映射是否为空 |
| 目录不可读 / `ls` 报错 | 停止；记录 `ls` 报错原文，不动配置 |

### ⑧ 复位

**无需复位**（未改配置）。这一步把基线写进 `$EVID/p0-baseline.md`，后面每阶段都要引用。

**2026-12-03 实测默认值**（本节数字作为核对基准；下次采集以实测为准，差异记报告）：

| 变量 | 实测默认值 | 含义 |
| --- | --- | --- |
| `BASELINE_STRM` | **3003** | 阶段 0 时 `$BASE/Strm` 下 `.strm` 总数，**含** `测试触发链/trigger_test.strm` |
| `BASELINE_TESTOUT` | **2** | `$TEST_OUT` 下文件数（`trigger_test.nfo` + `trigger_test.strm`） |
| `SUB_CID` | **3515773356727076347** | 云端「测试触发链」子目录 cid（存在 → 阶段 1 走方案 A） |

```bash
{ echo "BASELINE_STRM=$(cat "$EVID/p0-strmcount.txt")"
  echo "BASELINE_TESTOUT=$(cat "$EVID/p0-testout-count.txt")"
  echo "SUB_CID=${SUB_CID:-3515773356727076347}"
  echo "BASELINE_CONFIG_SHA=$(head -1 "$EVID/config.sha256" | awk '{print $1}')"
} | tee "$EVID/p0-baseline.md"
source "$EVID/p0-baseline.md"      # 后续阶段要用 $BASELINE_STRM
```

> `BASE2`（阶段 2 之后的计数基准）**不在这里定义**，由阶段 2 ⑧ 按实测写入，见勘误 E3。

---

## 阶段 1 · 上传单边（20 min）

**目标**：只让链 A（上传）动起来，验证"上传了、账本落了、**不生成** .strm、**不删**本地源"。

### ① 前置条件

```bash
source "$EVID/p0-baseline.md"
idle && jidle && revoff && echo "P1-pre-OK"
# 硬门槛：两个开关必须已经是 false（前置 A2 关的，不是本阶段改的）
[ "$(cfgv .upload_delete_source)" = "false" ] || { echo "STOP: upload_delete_source 不是 false"; }
[ "$(cfgv .upload_generate_strm)" = "false" ] || { echo "STOP: upload_generate_strm 不是 false"; }
[ "$(cfgv .strm_reverse_delete)" = "false" ]  || { echo "STOP: strm_reverse_delete 不是 false"; }
echo "P1-gate-OK"
test -n "$SUB_CID" || echo "SUB_CID 为空 → 走方案 B"
```

- `SUB_CID` 来自阶段 0 的 `p0-subcid.txt`；为空时本阶段走"方案 B"（见 ③）。
- **E11/E14**：`upload_once` 的 `source` 受 `TRIM_DATA_ACCESSIBLE_PATHS` 白名单约束（本卡用的 `$TEST_SRC=$BASE/link/测试触发链` 在白名单内，OK）；
  且它会按 source 目录名在云端**多建一层同名目录**并放副本 —— 本卡 `source=$TEST_SRC`，最后一级是 `测试触发链`，与 `target_path=/测试触发链` 同名，
  所以**不会**多出额外目录；但若把 source 换成 `.../测试触发链/子目录`，云端就会多出 `测试触发链/子目录/`，同步时也会多生成对应 `.strm`。
- 若 `$TEST_OUT` 已存在 `t1-a.strm`（异常），先停下问，不要继续。

### ② 要改的配置

**本阶段不改配置。** 两个开关在前置 A2 已经关掉，这里只做只读复核：

```bash
get get_config | jq -e '.data.upload_delete_source==false and .data.upload_generate_strm==false and .data.strm_reverse_delete==false' \
  && echo "P1-config-OK"
```

> 历史说明：v1 卡把这两步放在本阶段做，是因为当时误以为现网是 `true` 且必须先降险。实际执行时前置 A2 已先行关闭，重复改一次没有意义，且会让"本阶段没改配置"这一列在总表里失真。
>
> **`upload_delete_source=false` 必须一直保持到阶段 8 之前**，不许中途恢复——它是 0–7 全部阶段"不删源"的前提。

### ③ 要做的操作

```bash
# 1-1 造测试文件：媒体 64KB 随机字节（避免秒传）+ 侧车各一
mkdir -p "$TEST_SRC"
dd if=/dev/urandom of="$TEST_SRC/t1-a.mp4" bs=1024 count=64 status=none
printf 't1 nfo\n'                                  > "$TEST_SRC/t1-a.nfo"
printf '1\n00:00:00,000 --> 00:00:02,000\nt1\n'    > "$TEST_SRC/t1-a.srt"
ls -l "$TEST_SRC" | tee "$EVID/p1-files.txt"

# 1-2 触发上传（方案 A：一次性上传到云端「测试触发链」子目录）
post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}" \
  | tee "$EVID/p1-enqueue.json"
```

**方案 B（仅当 `SUB_CID` 为空时执行，替代 1-2）**：什么都不用调，`t1-a.*` 已落在 `$TEST_SRC`，watcher 会在 30s 轮询 + 60s 稳定期后自动上传（落盘到开始上传 ≥90s）。用 `get watcher_status | jq '.data.watch.mappings'` 确认 `files` 计数包含新文件。

### ④ 等多久 / 等什么信号

```bash
for i in $(seq 30); do idle && break; sleep 10; done
idle && echo "队列已空" || echo "超时 5 分钟仍未空"
```

- 等 `upload_status.active==false && pending==0`。
- **最多等 5 分钟**；方案 B 因为要过 60s 稳定期，同样在 5 分钟内。
- 超时未空 → 走 ⑦。

### ⑤ 观测点

| 观测面 | 命令 | 基线值 |
| --- | --- | --- |
| 上传队列 | `get upload_status` → `active`/`pending`/`risk.limited` | `false`/`0`/`false` |
| 上传账本 | `jq 'keys' $D/p115assistant_upload_records.json` | 阶段 0 无 `t1-a` 键；本阶段结束后应有 ≥1 个含 `t1-a` 的键 |
| 上传账本 pickcode | `jq -r 'to_entries[] \| select(.key\|test("t1-a")) \| .value.pickcode' $D/p115assistant_upload_records.json` | 非空字符串（云端返回的 pickcode） |
| 云端落点 | **不在这里列 `$SUB_CID`**（缓存纪律，见上方第 3 条）。云端是否真有文件，由阶段 2 的 `.strm` 生成结果证明——STRM 同步直读云端目录，不走 `_browseCache` | — |
| STRM 产物 | `strmcount` 与 `ls "$TEST_OUT"` | 必须仍等于 `$BASELINE_STRM`，且 `$TEST_OUT` 无 `t1-a.strm` |
| 本地源 | `test -f "$TEST_SRC/t1-a.mp4"` | 必须存在（没被删） |
| 日志 | `logtail \| grep -E '已上传 t1-a\|上传失败 t1-a'` | 出现 `已上传 t1-a` |

### ⑥ 通过判定（五条全真）

```bash
idle                                                                    # P1-a 队列清空
jq -r 'keys[]' "$D/p115assistant_upload_records.json" | grep -c 't1-a'   # P1-b ≥1
strmcount                                                               # P1-c == $BASELINE_STRM
ls "$TEST_OUT"/t1-a.strm 2>/dev/null | wc -l                            # P1-d == 0
test -f "$TEST_SRC/t1-a.mp4" && echo 1                                  # P1-e == 1
```

| # | 比较式 | 含义 |
| --- | --- | --- |
| P1-a | `active==false && pending==0` | 队列清空 |
| P1-b | `count(t1-a 键) >= 1` | 账本落盘 |
| P1-c | `strmcount == $BASELINE_STRM` | 没多出 .strm |
| P1-d | `ls $TEST_OUT/t1-a.strm \| wc -l == 0` | **单边成立**（解耦开关有效） |
| P1-e | `-f $TEST_SRC/t1-a.mp4` | 源没被删（**仅覆盖 `upload_delete_source=false` 分支**；`=true` 时"上传后删源"这条**本轮不验证**，顺延阶段 8 用一次性拷贝做，报告里必须写明） |

### ⑦ 中止条件

| 现象 | 立即动作 |
| --- | --- |
| P1-d 不为 0（出现 `t1-a.strm`） | `STOP`；把 `get_config` 与 `strm_job` 留档。这说明 `upload_generate_strm` 没落盘，或发生过一次基础连接变更触发的自动生成 |
| `risk.limited==true` 且 10 分钟未恢复 | `STOP`；查 `log_tail` 里的冷却秒数，等冷却结束再重跑本阶段 |
| `upload_once` 返回 `success==false` | 停止；原文抄进报告（常见：`SUB_CID` 失效、目录不可写） |
| P1-e 为假（源被删） | **立刻** `STOP`；这是致命项，本阶段不该出现任何删除 |

### ⑧ 复位

| 键 | 本阶段值 | 阶段末处理 |
| --- | --- | --- |
| `upload_delete_source` | `false` | **保持 `false`**（阶段 8 之前不恢复） |
| `upload_generate_strm` | `false` | **保持 `false`**（阶段 4 才打开） |

测试文件 `t1-a.*` **保留**（阶段 2 要用）。不需要删除任何东西：

```bash
ls "$TEST_SRC"/t1-a.*   # 三个文件都在才算复位完成
```

---

## 阶段 2 · STRM 单边（20 min）

> ⚠️ **本阶段 v1 判据在本书库规模下不可执行，按勘误 E4 的 v2 方案做**（`strm_sync` 没有增量扫描路径，一次同步要遍历 745 目录 / 9819 文件，实测 15 分钟只推进 ~2000 文件，ETA 26 小时）。下方 ①–⑧ 保留作原理说明与应急参考；真正执行请用 E4 的隔离映射方案，判据也从"整树"改成"一个目录一个文件"。

**目标**：只让链 B（STRM 生成）跑一次，验证"能生成、侧车能复制、没有清理、没有墓碑"。

### ① 前置条件

```bash
source "$EVID/p0-baseline.md"
idle && jidle && revoff && echo "P2-pre-OK"
cfgv .upload_generate_strm    # 必须 false（阶段 1 设的）
cfgv .strm_reverse_delete     # 必须 false —— 本阶段出现任何墓碑都算异常
cp -a "$TEST_OUT/t1-a.strm" "$EVID/t1-a.strm.bak" 2>/dev/null || echo "t1-a.strm 还不存在，属正常（阶段 2 才生成）"
```

### ② 要改的配置

**本阶段不改配置。** 只做一次只读校验：

```bash
get get_config | jq -e '.data.upload_generate_strm==false and .data.strm_reverse_delete==false' && echo "P2-config-OK"
```

不成立就停下，不要带着 `upload_generate_strm=true` 跑本阶段。

### ③ 要做的操作

```bash
post strm_sync '{}' | tee "$EVID/p2-enqueue.json"     # 队列里应出现 job_id
```

### ④ 等多久 / 等什么信号

```bash
for i in $(seq 60); do
  get strm_job | jq -e '.data.job!=null and (.data.job.state=="done" or .data.job.state=="error" or .data.job.state=="cancelled")' >/dev/null && break
  sleep 10
done
get strm_job > "$EVID/p2-job.json"; jq '.data.job.state' "$EVID/p2-job.json"
```

- 等 `job.state` 变成 `done`/`error`/`cancelled` 之一。
- **最多 10 分钟**（生产库大于 1 万条时会慢，但超过 10 分钟视为超时）。

### ⑤ 观测点

| 观测面 | 命令 | 基线值 |
| --- | --- | --- |
| 任务结果 | `jq '.data.job \| {state,added,updated,removed,skipped,errors}' $EVID/p2-job.json` | `state=done`、`removed=0`、`errors=0` |
| 产物计数 | `strmcount` | `== $BASELINE_STRM + 1`（实测 3004，等同 `BASE2`） |
| 产物文件 | `ls -l --time-style=full-iso "$TEST_OUT"` | 多出 `t1-a.strm`（侧车开启时还有 `t1-a.srt`/`t1-a.nfo`） |
| .strm 内容 | `head -c 200 "$TEST_OUT/t1-a.strm"` | 端口 = `cfgv .relay_port`，host 见 ⑥ 判据 |
| 墓碑 | `get strm_delete_status \| jq '.data.tombstones'` | 四项全 `0` |
| 日志 | `logtail \| grep -E 'STRM 生成\|整体放弃'` | 无 `整体放弃` |

### ⑥ 通过判定（五条全真）

| # | 比较式 | 含义 |
| --- | --- | --- |
| P2-a | `job.state=="done"` | 正常结束 |
| P2-b | `job.errors==0` | 无错误 |
| P2-c | `strmcount == $BASELINE_STRM + 1`（=3004；`trigger_test.strm` 本期不消失，见 E3）且 `ls $TEST_OUT \| grep -c 't1-a.strm' == 1` | 只多出这一条 .strm |
| P2-d | `job.removed==0` 且 `tombstones` 四项全 0 | 没清理、没墓碑 |
| P2-e | `.strm` 内端口 == `cfgv .relay_port` | 播放地址取自播放代理端口 |

补充（只记录、不判成败）：若 `cfgv .strm_base_url` 非空，`.strm` 的 host 应为该值；host 仍是内网自动检测地址时，把两个值一起抄进报告（对应矩阵 C8 现象）。

### ⑦ 中止条件

| 现象 | 立即动作 |
| --- | --- |
| `job.removed > 0` | **立刻** `post strm_cancel '{}'`，`STOP`，把 `p2-job.json` 与 `log_tail` 留档（矩阵 C4 现场，禁止继续往后跑） |
| 墓碑任一项 > 0 | `STOP`；说明有删除意图被写出，先关反向删除（已经是关的），再查 `intent` 台账 |
| `strmcount > $BASELINE_STRM + 1`（即 >3004） | 立即停；说明产出超出 t1-a 一条，把 `ls` 清单 + `strm_job` 留档，等主持人判定后再继续 |
| `job.state=="error"` 且 `message` 含"基础地址" | 停；先确认 `relay_port` 与 `strm_base_url` 是否合法，再重跑本阶段 |

### ⑧ 复位

**无配置改动，无需复位。** 只需把备份补上（阶段 3 要用）：

```bash
cp -a "$TEST_OUT/t1-a.strm" "$EVID/t1-a.strm.bak"
ls -l "$EVID/t1-a.strm.bak"
```

**关键：把阶段 2 之后的计数基准 `BASE2` 落盘**（勘误 E3）。阶段 2 结束后 `strmcount` 的实测值是 **3004**（`trigger_test.strm` 因 job 未走到 `walkRemove` 而残留），后续阶段一律以它为准：

```bash
{ echo "BASE2=$(strmcount)"
  echo "P2_TRIGGER_STILL_THERE=$(ls "$TEST_OUT"/trigger_test.strm 2>/dev/null | wc -l)"
} | tee -a "$EVID/p0-baseline.md"
source "$EVID/p0-baseline.md"
echo "BASE2=$BASE2（实测默认 3004） trigger_test 还在？$P2_TRIGGER_STILL_THERE"
```

**`trigger_test.strm` 一旦被某次完整全量同步清掉，`BASE2` 就自己减 1**（回到 3003）。每次用 `strmcount` 判定前先跑这段自检：

```bash
n_trigger=$(ls "$TEST_OUT"/trigger_test.strm 2>/dev/null | wc -l)
n_t1a=$(ls "$TEST_OUT"/t1-a.strm 2>/dev/null | wc -l)
echo "动态期望 BASE2 = $((BASELINE_STRM - n_trigger + n_t1a))（t1-a 在=$n_t1a trigger_test 在=$n_trigger）"
```

判据一律写 `$BASE2`，不要写死 3004。

---

## 阶段 3 · 增量清理对照（15 min，只动云端回收站，不动删除通道）

**目标**：证明"`strm_incremental=false` 时不同步清理、`=true` 时清理"，且**清理不产生墓碑**（self-unlink 守卫有效）。

> ⚠️ **本阶段已被勘误 E4 改写为「隔离映射」口径**（原 v1 的 `post strm_sync '{}'` 要跑全树，ETA 小时级，不可执行）。真正执行请用下方 **③-A 快车道**；**③-B 是 v1 原文，只作原理参考，本轮不执行**。
>
> 另一条口径修正：因 `strm_reverse_delete=false`，`_tick()` 直接返回，**`tombstones` 四项恒为 0，属空断言**，不能当作"self-unlink 守卫有效"的证据。本阶段唯一有实证意义的是 `intents.total==0` 与 `removed==1`。

### ① 前置条件

```bash
source "$EVID/p0-baseline.md"
idle && jidle && revoff && echo "P3-pre-OK"
cfgv .strm_reverse_delete     # 必须 false，否则本阶段完全不能做
ORIG_INC=$(cfgv .strm_incremental); echo "ORIG_INC=$ORIG_INC" | tee "$EVID/p3-orig.txt"
test -f "$EVID/t1-a.strm.bak" && echo "备份在"
# 全程唯一一次列 $SUB_CID（缓存纪律）：这条既是「删前存在性确认」，也是最后一次读云端目录
get "disk_list?cid=$SUB_CID" | jq -r '.data.items[] | select(.name=="t1-a.mp4") | .id' | tee "$EVID/p3-cloud-before.txt"
```

最后一条要打印出一个 id（云端 `t1-a.mp4` 存在）。打印为空 → 先补上（`post upload_once` 指向同一 `SUB_CID` 再传一次 `t1-a.mp4`），**但补传后不要重复列目录**（缓存会挡住新文件，看到空反而误判）；以 `upload_status` 队列清空 + 账本新键作为补传成功的证据。

⚠️ **本阶段是唯一列 `$SUB_CID` 的地方**。删完后**不允许**再 `disk_list` 一次去"确认没了"——`_browseCache` 没有 TTL，会原样返回删前的快照，让判定必然失真。删除是否生效，用 3-2/3-3 的 STRM 同步结果（`job.removed`）与本地 `.strm` 消失来证明；人工侧在 115 网页端"回收站"里看一眼即可。

**`trigger_test.strm` 与本阶段无关，不要碰。**

### ② 要改的配置

| 键 | 改前值 | 改后值 | 方式 |
| --- | --- | --- | --- |
| `strm_incremental` | `$ORIG_INC`（①） | `false`（3-2 用） | `post save_config '{"strm_incremental":false}'` |
| `strm_incremental` | `false` | `true`（3-3 用） | `post save_config '{"strm_incremental":true}'` |
| `strm_incremental` | `true` | **`$ORIG_INC`**（⑧） | `post save_config "{\"strm_incremental\":$ORIG_INC}"` |

### ③-A 要做的操作（快车道，隔离映射，推荐）

前置：用勘误 E4 的 2v-1/2v-2 建好 `test-isolated` 映射（source=云端「测试触发链」，target=`$ISO_OUT`）。**这条映射只覆盖一个目录，同步是秒级**，不碰生产 `Strm/`。

```bash
ISO_OUT="$BASE/_iso_测试触发链"      # E10：必须在 Strm 树之外、且在媒体库白名单内
mkdir -p "$ISO_OUT"

# 3-A-0 种入观察对象（来自阶段 2 ⑧ 的备份），mtime 必须早于 syncStartedAt-5s
cp -a "$EVID/t1-a.strm.bak" "$ISO_OUT/t1-a.strm"
touch -d '2 hours ago' "$ISO_OUT/t1-a.strm"
ls "$ISO_OUT" | grep -c 't1-a.strm' | tee "$EVID/p3a-seed.txt"      # 期望 1

# 3-A-1 云端删：在 115 网页端/App 里把「已整理/测试触发链/t1-a.mp4」删到回收站（不是删本地）
#       ！本阶段不要再 disk_list $SUB_CID（_browseCache 无 TTL，会返回删前快照）

# 3-A-2 关增量 → 同步 → 期望不清理
post save_config '{"strm_incremental":false}'
post strm_sync '{"mapping_id":"test-isolated"}'
sfinish
get strm_job > "$EVID/p3-job-off.json"
ls "$ISO_OUT" | grep -c 't1-a.strm' | tee "$EVID/p3-count-off.txt"   # 期望 1

# 3-A-3 开增量 → 同步 → 期望清理掉
post save_config '{"strm_incremental":true}'
post strm_sync '{"mapping_id":"test-isolated"}'
sfinish
get strm_job > "$EVID/p3-job-on.json"
ls "$ISO_OUT" | grep -c 't1-a.strm' | tee "$EVID/p3-count-on.txt"    # 期望 0
get strm_delete_status > "$EVID/p3-delete-status.json"
```

判据（与 ⑥ 同号，只是对象换成 `$ISO_OUT`）：

| # | 比较式 | 含义 |
| --- | --- | --- |
| 3-a | `p3-count-off.txt == 1` 且 `job-off.removed == 0` | `incremental=false` 不清 |
| 3-b | `p3-count-on.txt == 0` 且 `job-on.removed == 1` | `incremental=true` 清掉 1 条 |
| 3-c | `intents.total == 0`（`tombstones` 全 0 属**空断言**，见上方提示） | 清理没落删除意图 |
| 3-d | `logtail \| grep -c '删除 1'` ≥ 1 | 同步完成行记了这次清理 |

**收尾（在阶段 3 ⑧ 里做）**：删掉 `test-isolated` 映射、`strm_incremental` 还原、云端 `t1-a.mp4` 从回收站恢复、生产侧 `$TEST_OUT/t1-a.strm` 回位；**`$ISO_OUT` 目录保留，不要 `rm -rf`**（E15）。

### ③-B 整树口径（v1 原文，ETA 小时级，**本轮不执行**）

```bash
# 3-1 在 115 网页端/App 里把「已整理/测试触发链/t1-a.mp4」删到回收站（不是删本地）
#     删完去网页端「回收站」肉眼确认一条 t1-a.mp4 —— 不要在本地再列一次目录（缓存会骗人）

# 3-2 关增量 → 同步 → 期望不清理
post save_config '{"strm_incremental":false}'
post strm_sync '{}'
for i in $(seq 42); do get strm_job | jq -e '.data.job.state=="done" or .data.job.state=="error"' >/dev/null 2>&1 && break; sleep 10; done
get strm_job > "$EVID/p3-job-off.json"
ls "$TEST_OUT" | grep -c 't1-a.strm' | tee "$EVID/p3-count-off.txt"

# 3-3 开增量 → 同步 → 期望清理掉本地 .strm
post save_config '{"strm_incremental":true}'
post strm_sync '{}'
for i in $(seq 42); do get strm_job | jq -e '.data.job.state=="done" or .data.job.state=="error"' >/dev/null 2>&1 && break; sleep 10; done
get strm_job > "$EVID/p3-job-on.json"
ls "$TEST_OUT" | grep -c 't1-a.strm' | tee "$EVID/p3-count-on.txt"
get strm_delete_status > "$EVID/p3-delete-status.json"
```

### ④ 等多久 / 等什么信号

- 每次同步**最多等 7 分钟**（`seq 42` × 10s）。
- 信号：`job.state` 为 `done`（或 `error`，看判据）。
- 3-2 与 3-3 之间**不要跳过**，顺序就是判据本身：先 false 后 true。

### ⑤ 观测点

| 观测面 | 命令 | 基线值 |
| --- | --- | --- |
| 3-2 任务 | `jq '.data.job \| {state,removed,errors}' $EVID/p3-job-off.json` | `removed==0` |
| 3-2 计数 | `cat $EVID/p3-count-off.txt` | `1` |
| 3-3 任务 | `jq '.data.job \| {state,removed,errors}' $EVID/p3-job-on.json` | `removed==1` |
| 3-3 计数 | `cat $EVID/p3-count-on.txt` | `0` |
| 墓碑 | `jq '.data.tombstones' $EVID/p3-delete-status.json` | 四项全 `0` |
| 意图台账 | `jq '.data.intents.total' $EVID/p3-delete-status.json` | `0` |
| 日志 | `logtail \| grep -c '删除 1'` | ≥1（3-3 之后；完成行格式为 `STRM 同步完成：新增 X，更新 Y，删除 1，跳过…`） |

### ⑥ 通过判定（四条全真）

1. `p3-count-off.txt == 1` 且 `p3-job-off.removed == 0`。
2. `p3-count-on.txt == 0` 且 `p3-job-on.removed == 1`。
3. `intents.total == 0`（**实证项**）；`tombstones` 四项全 `0` 因 `strm_reverse_delete=false`、`_tick()` 不 tick，属**空断言**，只记录不判过。"自清理不落墓碑"整条移到"未验证项 → 阶段 8"。
4. 同步完成行确实记了这次清理（`logtail | grep -c '删除 1'` ≥ 1）。

### ⑦ 中止条件

| 现象 | 立即动作 |
| --- | --- |
| `tombstones.pending > 0` 或 `intents.total > 0` | **致命**：`STOP`；把 `p3-delete-status.json`、`log_tail` 全文留档，禁止继续任何阶段（self-unlink 守卫在真机上失效） |
| `p3-count-on == 1`（true 时没清理） | 停；确认 `strm_incremental` 真的落盘为 `true`（`cfgv .strm_incremental`），再重跑 3-3 |
| `p3-count-off == 0`（false 时反而清了） | 停；检查是否有第二次同步在跑（`get strm_job` 的 `queue>0`），留档后重跑本阶段 |
| 云端 `t1-a.mp4` 已不在回收站（彻底删除） | 停；改成重新上传一个 `t1-a.mp4` 再来一次本阶段（不要用别的文件名，判据写死了） |

### ⑧ 复位

```bash
# 1) 增量恢复到阶段 0 原值（$ORIG_INC 来自 ①）
post save_config "{\"strm_incremental\":$ORIG_INC}"

# 2) 云端：把 t1-a.mp4 从 115 回收站恢复（网页端操作）

# 3) 用隔离映射让它重新生成（秒级），再拷回生产测试目录
post strm_sync '{"mapping_id":"test-isolated"}'; sfinish
cp -a "$ISO_OUT/t1-a.strm" "$TEST_OUT/t1-a.strm"
ls "$TEST_OUT" | grep -c 't1-a.strm'   # 期望 1

# 4) 拆隔离映射（不拆会一直挂在映射列表里，且下次全量同步会遍历它）
post delete_strm_mapping '{"id":"test-isolated"}'
# ⚠️ E15：不要 rm -rf "$ISO_OUT" —— 映射删了但 records 里还有它的键，删目录会触发 sweep 意图。
#    目录留着即可（在 Strm 之外，strmcount 数不到）；要彻底清理请走 8–12 卡附录 A 的三件套。
strmcount     # 期望 == $BASE2
```

复位完成标准：`strm_incremental` 等于阶段 0 记录值、`test-isolated` 映射已删、`t1-a.strm` 回到 `$TEST_OUT`、`strmcount == $BASE2`、`intents.total == 0`。
（`$ISO_OUT` 目录**允许保留**，不构成复位失败项 —— 见 E15。）

---

## 阶段 4 · 闭环验证（20 min）

**目标**：验证"上传成功后会自动生成 .strm"的两条通道（单文件即时 + 队列空闲兜底）。

### ① 前置条件

```bash
source "$EVID/p0-baseline.md"
idle && jidle && revoff && echo "P4-pre-OK"
cfgv .upload_delete_source     # 必须 false（阶段 1 设的，别忘）
ls "$TEST_SRC" | grep -c 't2-b' || echo "t2-b 尚未创建，正常"
```

### ② 要改的配置

| 键 | 改前值 | 改后值 | 方式 |
| --- | --- | --- | --- |
| `upload_generate_strm` | `false`（阶段 1 设的） | `true` | `post save_config '{"upload_generate_strm":true}'` |

```bash
post save_config '{"upload_generate_strm":true}' | tee "$EVID/p4-cfg.json"
cfgv .upload_generate_strm     # 期望 true
```

### ③ 要做的操作

```bash
# 4-1 再造一个媒体，不造侧车（控制变量：这次只上传 mp4）
dd if=/dev/urandom of="$TEST_SRC/t2-b.mp4" bs=1024 count=64 status=none
ls -l --time-style=full-iso "$TEST_SRC" | tee "$EVID/p4-files.txt"

# 4-2 触发上传：走 watcher 自然触发（最接近真实使用）
#     判定窗口从「文件落盘」开始计，60s 稳定期 + 30s 轮询 + 上传 + 5~15s 生成
for i in $(seq 40); do idle && break; sleep 10; done
```

> 可选加速（仅在 watcher 30s 内已经扫到文件时跳过）：`post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}"`。**不要**用 `upload_sweep`。

### ④ 等多久 / 等什么信号

1. 先等上传完成：`idle` 为真，**最多 7 分钟**（含 60s 稳定期）。
2. 上传完成后再等 **≤ 60 秒**，看两个信号谁先到：
   - `$TEST_OUT/t2-b.strm` 出现（单文件即时通道，正常在 5–15s 内）；
   - `log_tail` 出现「已入队」类兜底行（队列清空后 5s 防抖触发的全量生成）。

```bash
sleep 60
ls -l --time-style=full-iso "$TEST_OUT" | tee "$EVID/p4-out.txt"
get log_tail > "$EVID/p4-log-raw.json"
logtail | grep -E '已上传 t2-b|已入队|STRM 生成' | tail -20 | tee "$EVID/p4-log.txt"
get strm_job > "$EVID/p4-job.json"
```

### ⑤ 观测点

| 观测面 | 命令 | 基线值 |
| --- | --- | --- |
| 上传账本 | `jq -r 'keys[]' $D/p115assistant_upload_records.json \| grep t2-b` | ≥1 条 |
| 产物计数 | `strmcount` | `== $BASE2 + 1`（=3005：t1-a + t2-b，`trigger_test.strm` 仍残留） |
| 产物文件 | `ls $TEST_OUT \| grep -c 't2-b.strm'` | `1`（不能是 2） |
| 产物位置 | `ls "$TEST_OUT"/t2-b.strm` | 必须在 `Strm/测试触发链/`，不能在 `Strm/` 根 |
| pickcode 一致 | 账本侧：`jq -r 'to_entries[] \| select(.key\|test("t2-b")) \| .value.pickcode' $D/p115assistant_upload_records.json`；产物侧：`sed -n 's/.*pickcode=\([^\&]*\).*/\1/p' "$TEST_OUT/t2-b.strm"` | 两串**逐字符相同**（云端给的 pickcode 原样落进 `.strm`） |
| 日志 | `grep -c '已上传 t2-b' $EVID/p4-log.txt` | ≥1 |

### ⑥ 通过判定（三条全真 + 一条记录）

1. `strmcount == $BASE2 + 1`（3005）。
2. `ls "$TEST_OUT" | grep -c 't2-b.strm' == 1`，且路径是 `Strm/测试触发链/t2-b.strm`。
3. 上传账本里的 `pickcode` 与 `t2-b.strm` 内容里 `pickcode=` 参数完全一致（上表倒数第二行）。
4. （记录项，不判成败）`grep -c '已入队' $EVID/p4-log.txt`：≥1 说明兜底通道正常；==0 且 `strm_job.job==null` → 在报告里记一条「兜底通道未触发（矩阵 C6）」，本阶段仍算通过。

### ⑦ 中止条件

| 现象 | 立即动作 |
| --- | --- |
| `t2-b.strm` 出现 2 个（含 `Strm/` 根下一个） | `STOP`；相对路径映射异常，把 `find $BASE/Strm -name 't2-b.strm'` 结果留档 |
| `t2-b.strm` 出现在 `Strm/` 根而不是 `Strm/测试触发链/` | `STOP`；同上 |
| 上传 7 分钟未完成 | 停；看 `upload_status.risk.limited`，若为 true 等冷却，否则查 `log_tail` 的失败原因 |
| 生成出的 `.strm` 里端口 ≠ `cfgv .relay_port` | 停；把 `.strm` 内容与配置一起留档（矩阵 C7/C8 现象） |

### ⑧ 复位

`upload_generate_strm` **保持 `true`**（阶段 5 第一步会改回 `false`）。测试文件 `t2-b.mp4`、`t2-b.strm` 保留（阶段 6 要用 `t2-b.strm` 观察端口变化）。

```bash
cfgv .upload_generate_strm    # 期望 true
strmcount                     # 期望 $BASE2 + 1（3005）
```

---

## 阶段 5 · 节奏与风控（20 min）

**目标**：用 10 个文件跑一轮，看间隔/批量是否按档位生效，以及风控触发后的行为。

### ① 前置条件

```bash
source "$EVID/p0-baseline.md"
idle && jidle && revoff && echo "P5-pre-OK"
cfgv .upload_generate_strm     # true（阶段 4 留下的），本阶段要关掉
ORIG_RISK=$(cfgv .upload_risk_profile); ORIG_RATE=$(cfgv .rate_limit_profile)
echo "ORIG_RISK=$ORIG_RISK ORIG_RATE=$ORIG_RATE" | tee "$EVID/p5-orig.txt"
test -n "$SUB_CID" || echo "SUB_CID 为空 → 本阶段中止（需要确定性上传落点）"
```

`SUB_CID` 为空时**本阶段直接跳过并记「跳过」**，不要改用 `upload_sweep`。

### ② 要改的配置

| 键 | 改前值 | 改后值 | 方式 |
| --- | --- | --- | --- |
| `upload_generate_strm` | `true` | `false` | `post save_config '{"upload_generate_strm":false}'` |
| `upload_risk_profile` | **先读** | `aggressive` | `post save_config '{"upload_risk_profile":"aggressive"}'` |
| `rate_limit_profile` | **先读** | `fast` | `post save_config '{"rate_limit_profile":"fast"}'` |

```bash
post save_config '{"upload_generate_strm":false}'
post save_config '{"upload_risk_profile":"aggressive"}'
post save_config '{"rate_limit_profile":"fast"}'
cfgv .upload_risk_profile; cfgv .rate_limit_profile   # 期望 aggressive / fast
```

### ③ 要做的操作

```bash
# 5-1 造 10 个 32KB 文件（前缀 t3-，编号 01..10）
for n in $(seq -w 1 10); do dd if=/dev/urandom of="$TEST_SRC/t3-$n.mp4" bs=1024 count=32 status=none; done
ls "$TEST_SRC" | grep -c '^t3-' | tee "$EVID/p5-filecount.txt"      # 期望 10

# 5-2 一次性上传这 10 个（目标仍是测试子目录，不触发 STRM）
post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}" \
  > "$EVID/p5-enqueue.json"
```

> 注意：`upload_once` 的 `source` 是目录时会把目录里**所有**待传文件都排进去（`t1-a.*` 已传过，会被账本跳过；只有新 `t3-*` 会真传）。若担心混入，可在上传前把 `t1-a.*` 临时移到 `$EVID/hold-t1/`，本阶段结束再移回。

### ④ 等多久 / 等什么信号

```bash
for i in $(seq 60); do idle && break; sleep 10; done
idle && echo "队列已空" || echo "超时 10 分钟"
```

- 10 个文件按 1.5s/个 + 批间暂停，正常 1 分钟内完成；**最多等 10 分钟**。
- 若 `risk.limited==true`：等冷却（日志里有"暂停上传 N 秒"），冷却结束后无需重跑本阶段，直接看判据。

### ⑤ 观测点

| 观测面 | 命令 | 基线值 |
| --- | --- | --- |
| 队列/风控 | `get upload_status \| jq '.data \| {active,pending,risk}'` | 结束态 `active=false`、`pending=0` |
| 账本增量 | `jq -r 'keys[]' $D/p115assistant_upload_records.json \| grep -c 't3-'` | `10` |
| 云端落点 | 用账本代替（缓存纪律）：`jq -r 'keys[]' $D/p115assistant_upload_records.json \| grep -c 't3-'`，并核对每条 `.value.pickcode` 非空 | `10` 且 pickcode 全非空 |
| 没有 .strm | `strmcount` | `== $BASE2 + 1`（3005：t1-a、t2-b 之外不能变） |
| 间隔 | `get log_tail \| jq -r '.data.lines[] \| select(.x\|test("已上传 t3-")) \| .t'` | 相邻时间戳差 ≈1.5s（±0.3s） |
| 风控事件 | `get history \| jq -r '.data.items[] \| select(.type=="risk")'` | 允许出现；出现则记冷却秒数 |

### ⑥ 通过判定（三条全真）

1. `idle` 为真，且 `grep -c 't3-'` 在账本里 == `10`。
2. 账本里 10 条 `t3-*` 的 `pickcode` 全部非空（等价于"云端确实收下了"：pickcode 由云端返回，秒传也会给）。
3. `strmcount == $BASE2 + 1`（3005；本阶段**没有**生成任何 .strm）。

时间间隔只记录不判：把相邻时间戳差值写进报告，用于对照 1.5s 档位。

### ⑦ 中止条件

| 现象 | 立即动作 |
| --- | --- |
| `strmcount` 变了 | `STOP`；`upload_generate_strm` 没生效，先把配置改回 `false` 并重跑本阶段 |
| 10 分钟仍 `pending>0` 且 `risk.limited==true` | `STOP`；等冷却，把冷却时长写进报告，另开时段重跑 |
| `risk.limited==true` 超过 30 分钟 | `STOP`；`post task_cancel '{"kind":"upload"}'`，退出 115 风控冷却后再来 |
| 账本增量少于 10（有文件失败） | 停；把 `logtail` 里失败的 `t3-*` 条目留档 |

### ⑧ 复位

| 键 | 恢复为 |
| --- | --- |
| `upload_risk_profile` | 阶段 0 记录的原值 |
| `rate_limit_profile` | 阶段 0 记录的原值 |
| `upload_generate_strm` | 保持 `false`（阶段 6 不用它，阶段末统一回滚） |

```bash
post save_config "{\"upload_risk_profile\":\"$ORIG_RISK\",\"rate_limit_profile\":\"$ORIG_RATE\"}"
echo "risk=$(cfgv .upload_risk_profile)  rate=$(cfgv .rate_limit_profile)  期望：$ORIG_RISK / $ORIG_RATE"
```

---

## 阶段 6 · 端口与播放地址（15 min，需要盯人）

**目标**：改端口后 `.strm` 里的播放地址跟着变；改到被占用端口时验证"配置不回滚"（矩阵 C7）；`strm_base_url` 只取 host（C8）。

### ① 前置条件

```bash
source "$EVID/p0-baseline.md"
idle && jidle && revoff && echo "P6-pre-OK"
OLDPORT=$(cfgv .relay_port); OLDURL=$(cfgv .strm_base_url)
echo "OLDPORT=$OLDPORT OLDURL=$OLDURL" | tee "$EVID/p6-orig.txt"
test -f "$TEST_OUT/t2-b.strm" && echo "观察对象 t2-b.strm 在"
head -c 200 "$TEST_OUT/t2-b.strm" | tee "$EVID/p6-strm-before.txt"
```

`t2-b.strm` 是观察对象（阶段 4 生成）。**不要用 `trigger_test.strm` 当观察对象**——它来源不明，内容变化无法归因。

> ⚠️ **改端口/基址会触发整树同步**（`save_config` 的 `linkChanged` 分支，`server.js:2624-2646`），而整树同步的写阶段末尾是 `walkRemove`：任何"云端已无、本地还在、mtime 早于 `syncStartedAt-5s`"的 `.strm` 都会被清掉。所以本阶段执行期间：
> - **不要**在 `$BASE/Strm` 下手工删/移/改名任何 `.strm`（会被记成"失效"而连坐）；
> - 判定"变化只有 `t2-b.strm` 的播放地址"之前，先 `ls -l --time-style=full-iso` 留一份全树清单，事后 `diff` 一遍，确认没有别的 `.strm` 消失；
> - 本阶段如果又碰上整树同步跑不动（`scrapes_skipped` 暴涨、速率掉到个位数文件/分钟，见 E6），**直接放弃整树口径**，改用 E4 的隔离映射验端口注入（改 `relay_port` 后同步 `test-isolated`，看 `$ISO_OUT/t1-a.strm` 的端口变没变），判据等价而耗时秒级。

### ② 要改的配置

| 键 | 改前值 | 改后值 | 方式 |
| --- | --- | --- | --- |
| `relay_port` | `$OLDPORT`（读） | `13667`（6-2），若被占用则 `13669` | `post save_config '{"relay_port":13667}'` |
| `relay_port` | `13667` | `13668`（6-3 占用测试） | `post save_config '{"relay_port":13668}'` |
| `relay_port` | `13668` | `$OLDPORT`（6-4 复位） | `post save_config "{\"relay_port\":$OLDPORT}"` |
| `strm_base_url` | `$OLDURL`（读，可能为空） | `"https://nas.example.com:8443/foo"`（6-5） | `post save_config '{"strm_base_url":"https://nas.example.com:8443/foo"}'` |
| `strm_base_url` | 上面的测试值 | `$OLDURL`（6-5 末复位） | `post save_config "{\"strm_base_url\":\"$OLDURL\"}"` |

选端口规则（确定性，不做主观挑）：先试 `13667`；`ss -ltn | grep -q ':13667 '` 为真则改用 `13669`；`13669` 也被占用 → **本阶段中止**，不要试第三个。

### ③ 要做的操作

```bash
# 6-1 选端口并改
NEWPORT=13667
if ss -ltn | grep -q ':'"$NEWPORT"' '; then NEWPORT=13669; fi
echo "NEWPORT=$NEWPORT" | tee "$EVID/p6-newport.txt"
ss -ltn | grep -q ':'"$NEWPORT"' ' && { echo "13667/13669 都被占用，本阶段中止"; }
post save_config "{\"relay_port\":$NEWPORT}" | tee "$EVID/p6-save.json"
sleep 3; sfinish && echo "生成已完成" || echo "等生成超时（10 分钟）"
curl -s -m 3 -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:$NEWPORT/" | tee "$EVID/p6-newport-http.txt"
head -c 200 "$TEST_OUT/t2-b.strm" | tee "$EVID/p6-strm-after-port.txt"

# 6-2 记下当前生成统计（改动端口会自动触发一次同步，这里只留证，不重复同步）
get strm_job | jq '.data.job | {id,state,added,updated,removed,errors}' | tee "$EVID/p6-job-port.json"
strmcount

# 6-3 故意改到被占用端口
python3 -c "import socket,time;s=socket.socket();s.bind(('0.0.0.0',13668));s.listen(1);time.sleep(240)" &
HOLDPID=$!
sleep 1
post save_config '{"relay_port":13668}' | tee "$EVID/p6-conflict-save.json"
sleep 3; sfinish; sleep 2
head -c 200 "$TEST_OUT/t2-b.strm" | tee "$EVID/p6-strm-conflict.txt"
curl -s -m 3 -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:13668/" | tee "$EVID/p6-conflict-http.txt"

# 6-4 复位端口
post save_config "{\"relay_port\":$OLDPORT}" > "$EVID/p6-restore.json"
sleep 3; sfinish
curl -s -m 3 -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:$OLDPORT/" | tee "$EVID/p6-restore-http.txt"
head -c 200 "$TEST_OUT/t2-b.strm" | tee "$EVID/p6-strm-restored.txt"
kill $HOLDPID 2>/dev/null

# 6-5 strm_base_url 只取 host（协议端口路径都被丢弃，见 ⑤ 表）
post save_config '{"strm_base_url":"https://nas.example.com:8443/foo"}' > "$EVID/p6-baseurl-save.json"
sleep 3; sfinish
strmcount
head -c 200 "$TEST_OUT/t2-b.strm" | tee "$EVID/p6-strm-baseurl.txt"
post save_config "{\"strm_base_url\":\"$OLDURL\"}" > "$EVID/p6-baseurl-restore.json"
sleep 3; sfinish
head -c 200 "$TEST_OUT/t2-b.strm" | tee "$EVID/p6-strm-final.txt"
```

### ④ 等多久 / 等什么信号

- 每次 `save_config` 之后：`sleep 3`（让重绑定与新配置落盘）→ `sfinish`（等这次自动触发的 STRM 同步跑到终态，最多 10 分钟）→ 再读 `.strm`。
- 为什么不能只 `sleep 8`：改端口/基址会自动触发**整棵映射树**的同步，跑完才能看到重写后的 `.strm`；固定睡 8 秒会把"还在生成"误读成"没跟着变"。
- `sfinish` 返回非 0（10 分钟没终态）→ 走 ⑦。
- 若 8 秒后 `.strm` 内容没变，等 **30 秒**再读一次；仍没变 → 走 ⑦（不能用"可能没刷新"含糊过去）。

### ⑤ 观测点

| 观测面 | 命令 | 基线值 |
| --- | --- | --- |
| 配置生效 | `cfgv .relay_port` | 与刚写入的值相同 |
| 新端口可用 | `curl -m 3 -o /dev/null -w '%{http_code}' http://127.0.0.1:$NEWPORT/` | 非 `000`（有响应，`000`=连不上） |
| .strm 端口 | `grep -o ':[0-9]\{4,5\}/' $EVID/p6-strm-after-port.txt` | 出现 `:$NEWPORT/` |
| 占用场景提示 | `jq -r '.message' $EVID/p6-conflict-save.json` | `配置已保存；播放代理端口 13668 绑定失败（可能被占用），将在应用重启后生效` |
| 占用场景 .strm | `cat $EVID/p6-strm-conflict.txt` | 端口已是 `13668`（配置不回滚 = C7） |
| base_url 场景 | `cat $EVID/p6-strm-baseurl.txt` | 期望整行以 `http://nas.example.com:<relay_port>/api/v1/plugin/P115LiteAssistant/redirect?` 开头：**协议强制 `http`、端口取 `relay_port`、路径 `/foo` 被丢弃**（实现只从 `strm_base_url` 里取 hostname） |
| 复位后 | `cat $EVID/p6-strm-final.txt` | 端口/host 与 `p6-strm-before.txt` 一致 |

### ⑥ 通过判定（四条全真）

1. 6-1：`cfgv .relay_port == $NEWPORT` 且 `p6-newport-http.txt` 不是 `000` 且 `.strm` 里出现 `:$NEWPORT/`。
2. 6-3：`p6-conflict-save.json` 的 `message` 同时含「绑定失败」「重启后生效」，且 `.strm` 端口为 `13668`（复现 C7：配置不回滚）。
3. 6-5：`.strm` 的 host 为 `nas.example.com`、端口仍为 `relay_port`、协议仍为 `http`（复现 C8：只取 host）。
4. 6-4/6-5 复位后：`.strm` 与 `p6-strm-before.txt` 完全一致，且旧端口 HTTP 不是 `000`。

### ⑦ 中止条件

| 现象 | 立即动作 |
| --- | --- |
| 复位后旧端口 HTTP 为 `000` | 立即重启应用（应用中心重启），重启后再验一次；仍 `000` → 停止并上报（C7 残留态） |
| 13667 与 13669 都占用 | 本阶段中止，不改任何端口，记录 `ss -ltn` 输出 |
| `sfinish` 10 分钟没等到终态，或等到终态后 `.strm` 内容仍没跟着变 | 停止；把 `p6-*.txt`、`get strm_job`、`cfgv .relay_port` 一起留档（属 C7/C8 变体） |
| 改端口后 `upload_status` 或 `strm_job` 出现异常任务 | `STOP`；等队列清空再继续 |

### ⑧ 复位

```bash
post save_config "{\"relay_port\":$OLDPORT}" >/dev/null
post save_config "{\"strm_base_url\":\"$OLDURL\"}" >/dev/null
sleep 3; sfinish
echo "relay_port=$(cfgv .relay_port)  strm_base_url=$(cfgv .strm_base_url)" | tee "$EVID/p6-reset.txt"
diff <(cat "$EVID/p6-strm-before.txt") <(head -c 200 "$TEST_OUT/t2-b.strm") && echo "RESET-OK"
```

`strm_base_url` 原值为空时，`post save_config '{"strm_base_url":""}'` 等价于清空，`cfgv` 会返回空串，属正常。

---

## 阶段 7 · 签到与通知（10 min）

**目标**：签到能不能按时段触发、手动再点一次会不会重复通知、非法时段会不会被拒。

### ① 前置条件

```bash
source "$EVID/p0-baseline.md"
idle && jidle && revoff && echo "P7-pre-OK"
NOW=$(date +%H:%M); echo "NOW=$NOW"
ORIG_CE=$(cfgv .checkin_enabled); ORIG_TR=$(cfgv .checkin_time_range)
echo "ORIG_CE=$ORIG_CE ORIG_TR=$ORIG_TR" | tee "$EVID/p7-orig.txt"
get history | jq '[.data.items[]|select(.type=="checkin")]|length' | tee "$EVID/p7-count-base.txt"
cfgv .checkin_notify         # true
```

> 签名里要把 `ORIG_CE`/`ORIG_TR` 抄进 `p0-baseline.md`，⑧ 复位直接用这两个变量，**不要硬写 `06:00-09:00`/`false`**（原值可能是别的）。

飞书群需要有第二个人在场确认消息条数（本阶段唯一的人工观测点）。

### ② 要改的配置

| 键 | 改前值 | 改后值 | 方式 |
| --- | --- | --- | --- |
| `checkin_enabled` | **先读**（可能 false） | `true` | `post save_config '{"checkin_enabled":true,...}'` |
| `checkin_time_range` | `"06:00-09:00"` | `"00:00-23:59"`（7-1） | 同上一条命令一起写 |
| `checkin_notify` | `true` | `true`（不改，只是显式带上） | 同上 |
| `checkin_time_range` | `"00:00-23:59"` | `"abc"`（7-3 非法值） | `post save_config '{"checkin_time_range":"abc"}'` |
| `checkin_time_range` | `"abc"` | `"06:00-09:00"`（7-4 复位） | `post save_config '{"checkin_time_range":"06:00-09:00"}'` |
| `checkin_enabled` | `true`（7-1 强制） | **`$ORIG_CE`**（7-4 写回，⑧ 再核一次） | `post save_config "{\"checkin_enabled\":$ORIG_CE}"` |

### ③ 要做的操作

```bash
# 7-1 把时段包住整天，等一个 tick（60s）
post save_config '{"checkin_enabled":true,"checkin_time_range":"00:00-23:59"}' \
  | tee "$EVID/p7-cfg.json"
sleep 70
get history | jq -r '.data.items[] | select(.type=="checkin") | "\(.ts)\t\(.ok)\t\(.skipped//false)\t\(.detail)"' | head -5 \
  | tee "$EVID/p7-checkin.txt"
logtail | grep '签到' | tail -10 | tee "$EVID/p7-log.txt"
# 7-1b 手动之前先数条数（这一步必须在 7-2 之前，否则会被手动那条污染）
get history | jq '[.data.items[]|select(.type=="checkin")]|length' | tee "$EVID/p7-count-after-auto.txt"

# 7-2 手动再点一次（当日已签 → 应走「今日已签到（跳过）」且不推送）
post checkin_now '{}' | tee "$EVID/p7-manual.json"
get history | jq '[.data.items[]|select(.type=="checkin")]|length' | tee "$EVID/p7-count-after-manual.txt"

# 7-3 非法时段（后端是否拒 / 是否原样落盘）
post save_config '{"checkin_time_range":"abc"}' | tee "$EVID/p7-invalid-save.json"
cfgv .checkin_time_range | tee "$EVID/p7-invalid-value.txt"

# 7-4 复位（原值来自 ①）
post save_config "{\"checkin_time_range\":\"$ORIG_TR\",\"checkin_enabled\":$ORIG_CE}" | tee "$EVID/p7-reset.json"
```

> **7-3 的观测边界（写清楚，别过度解读）**：当日签到现在已经成功，`_checkinCheckedDate` 已置位、`_checkinDoneToday()` 为真，之后的 tick 会**在读时段之前**就早退。所以 7-3 之后"不再产生签到"这件事**不能**用来证明非法时段被拒——两者在日志上长得一模一样。7-3 只能证明一件事：**非法值是否被原样接受**。要验证窗口解析失败导致"该签不签"，只能在跨日或重启后另开一次窗口观察，本阶段不做。

### ④ 等多久 / 等什么信号

- 7-1：等 **70 秒**（签到 tick 60s + 余量）。
- 7-3：**不等**（原因见 ③ 末尾的观测边界说明）。
- 信号：`history` 里 `type=checkin` 的条数变化，或 `logtail` 里出现「每日签到」。注意两种合法结果：
  - 今日还没签 → 多 1 条 `ok:true`、`skipped` 为 false；
  - 今日已签（`_checkinDoneToday()` 为真）→ 条数不变，日志出现「每日签到：今日已签到，跳过」。
  两种情况都算通过，判据用条数增量 ≤1，不用"必须新增"。

### ⑤ 观测点

| 观测面 | 命令 | 基线值 |
| --- | --- | --- |
| 签到条数增量 | `cat $EVID/p7-count-after-auto.txt` 减 `cat $EVID/p7-count-base.txt` | `0`（今日已签、跳过）或 `1`（今日首签） |
| 手动触发 | `jq -r '.message' $EVID/p7-manual.json` | 含「今日已签到」或「签到完成」 |
| 手动那次的账本 | `cat $EVID/p7-count-after-manual.txt` 减 `p7-count-after-auto` | `1`（手动调用会 append 一条 `skipped:true` 记录），且飞书无新消息 |
| 非法时段是否被拒 | `jq '.success' $EVID/p7-invalid-save.json` | `true`（后端接受非法值 = C10 复现） |
| 非法值是否落盘 | `cat $EVID/p7-invalid-value.txt` | `abc` |
| 复位 | `cfgv .checkin_time_range` / `cfgv .checkin_enabled` | `$ORIG_TR` / `$ORIG_CE` |

### ⑥ 通过判定（四条全真）

1. `p7-checkin.txt` 至少 1 行，且 `p7-count-after-auto.txt - p7-count-base.txt ≤ 1`（若等于 1，该条 `ok` 必须为 true）。
2. `p7-manual.json` 的 `message` 含「今日已签到」或「签到完成」；飞书群**没有**收到第 2 条（收到 → 记 C11 无去重，本阶段仍算通过，但必须写进报告）。
3. `p7-invalid-save.json.success == true` 且 `p7-invalid-value.txt == "abc"`（非法值被原样接受 = C10 复现）。
4. 复位后 `cfgv .checkin_time_range == $ORIG_TR` 且 `cfgv .checkin_enabled == $ORIG_CE`。

### ⑦ 中止条件

| 现象 | 立即动作 |
| --- | --- |
| `p7-count-after-auto - p7-count-base ≥ 2` | `post save_config '{"checkin_enabled":false}'`，`STOP`；一个 tick 只该签一次，去重失效属缺陷 |
| 7-1 后 3 分钟内既没新记录、日志里也没有「今日已签到，跳过」 | 停；核对 `checkin_enabled` 真为 true、`NOW` 落在 `00:00-23:59` 内、应用确实在跑（`get status`） |
| 非法时段 `"abc"` 导致应用异常（`get_config` 读失败） | 立刻 `post save_config "{\"checkin_time_range\":\"$ORIG_TR\"}"`，重启应用，停止本阶段 |

### ⑧ 复位

```bash
post save_config "{\"checkin_time_range\":\"$ORIG_TR\",\"checkin_enabled\":$ORIG_CE}" >/dev/null
echo "checkin_enabled=$(cfgv .checkin_enabled)  range=$(cfgv .checkin_time_range)" | tee "$EVID/p7-reset-verify.txt"
echo "期望：checkin_enabled=$ORIG_CE  range=$ORIG_TR"
```

（7-4 已经把两个键写回原值，⑧ 这里是**幂等再确认**：值不对就照上面重写一次。）

---

## 回滚到基线（前段全部做完后执行一次）

### 累计改动清单

| # | 键 | 阶段 0 原值 | 阶段内被改成 | 回滚目标 | 由哪个阶段改的 |
| --- | --- | --- | --- | --- | --- |
| 1 | `upload_delete_source` | `true` | `false` | **`true`**（见下方安全闸） | 阶段 1 |
| 2 | `upload_generate_strm` | 阶段 0 记录值 | `false` → `true` → `false` | 阶段 0 记录值 | 阶段 1/4/5 |
| 3 | `strm_incremental` | 阶段 0 记录值 | `false` → `true` | 阶段 0 记录值 | 阶段 3 |
| 4 | `upload_risk_profile` | 阶段 0 记录值 | `aggressive` | 阶段 0 记录值 | 阶段 5 |
| 5 | `rate_limit_profile` | 阶段 0 记录值 | `fast` | 阶段 0 记录值 | 阶段 5 |
| 6 | `relay_port` | 阶段 0 记录值 | 13667/13669 → 13668 | 阶段 0 记录值 | 阶段 6 |
| 7 | `strm_base_url` | 阶段 0 记录值（可能为空串） | `https://nas.example.com:8443/foo` | 阶段 0 记录值 | 阶段 6 |
| 8 | `checkin_enabled` | 阶段 0 记录值 | `true`（7-1 强制打开）→ 7-4 已写回原值 | 阶段 0 记录值 | 阶段 7 |
| 9 | `checkin_time_range` | 阶段 0 记录值（`$ORIG_TR`，运维确认 `06:00-09:00`） | `00:00-23:59` → `abc` → 7-4 已写回原值 | 阶段 0 记录值 | 阶段 7 |
| — | `checkin_notify` | `true` | `true`（未变） | 无需改 | 阶段 7 仅显式重写同值 |

**回滚要改回 9 项**（第 10 项未变）。

### 安全闸（回滚第 1 项之前必须过）

```bash
idle && jidle && revoff && echo "SAFE-OK"
test ! -s "$EVID/p0-overlap.txt" && echo "OVERLAP-CLEAN"
```

两条都真才允许把 `upload_delete_source` 写回 `true`。任一条不真 → **保持 `false`**，并在报告里写明「第 1 项未回滚，原因：<哪条不成立>」。

### 一次性回滚脚本

```bash
# 先把阶段 0 的原值装进变量（从 cfg-*.json 里取，别手抄）
CFG0=$(ls -t "$EVID"/cfg-*.json | tail -1)
v(){ jq -r ".$1" "$CFG0"; }
echo "原值：delete_source=$(v upload_delete_source) generate_strm=$(v upload_generate_strm) incremental=$(v strm_incremental)"
echo "      risk=$(v upload_risk_profile) rate=$(v rate_limit_profile) port=$(v relay_port) url=$(v strm_base_url) checkin=$(v checkin_enabled)"

# 1) 先做非危险项（8 项）
post save_config "$(jq -nc --argjson p "$(v relay_port)" \
  --arg u "$(v strm_base_url)" --arg r "$(v upload_risk_profile)" \
  --arg q "$(v rate_limit_profile)" --argjson i "$(v strm_incremental)" \
  --argjson g "$(v upload_generate_strm)" --argjson c "$(v checkin_enabled)" \
  '{relay_port:$p, strm_base_url:$u, upload_risk_profile:$r,
    rate_limit_profile:$q, strm_incremental:$i, upload_generate_strm:$g,
    checkin_enabled:$c}')" | tee "$EVID/rollback-1.json"

# 2) 时段回阶段 0 原值（$ORIG_TR，别硬写 06:00-09:00）
post save_config "{\"checkin_time_range\":\"$ORIG_TR\"}" | tee "$EVID/rollback-2.json"

# 3) 危险项：只有安全闸两条都真才执行
post save_config "{\"upload_delete_source\":$(v upload_delete_source)}" | tee "$EVID/rollback-3.json"

# 4) 等一轮，确认没有意外任务
sleep 70; idle && jidle && revoff && echo "ROLLBACK-QUEUES-IDLE"
```

### 验证已恢复

```bash
# 主判据：归一化对比「配置接口」的 19+隐藏键，无差异才算恢复
jq -S . "$CFG0" > /tmp/cfg0.canon
get get_config | jq -S .data > /tmp/cfgnow.canon
diff /tmp/cfg0.canon /tmp/cfgnow.canon && echo "CONFIG-RESTORED"

# 辅助判据：文件 sha256（只能作参考，见下方说明）
sha256sum "$D/p115assistant_config.json" | tee -a "$EVID/config.sha256"
head -1 "$EVID/config.sha256"
```

**关于 sha256 的准确说明（重要）**：`p115assistant_config.json` 里的 `cookie`、`tokens`、`fnos_password`、`feishu_webhook` 四个字段是 Fernet 加密存储，**每次保存都用新的随机 IV**（`store.js` 里 `crypto.randomBytes(16)`）。所以：**只要有任何一次 `save_config`，文件 sha256 就一定和阶段 0 不同**——这不代表没恢复。

判定口径：
- **通过** = `CONFIG-RESTORED` 出现（`get_config` 归一化 diff 为空）；sha256 只作"确实写过盘"的旁证，抄进报告，不做通过条件。
- 若 sha256 相同：说明一次都没保存成功，反倒要查 `rollback-*.json` 是否全是 `success:true`。

### 收尾（不改配置）

```bash
STOP      # 反向删除/删源确认关闭、两条队列确认无任务
get strm_delete_status | jq '.data.tombstones'   # 期望四项全 0
get upload_status | jq '.data | {active,pending}'
strmcount                                        # 与 $BASELINE_STRM 的关系写进报告
```

---

## 勘误（2026-12-03 真机首轮后回写）

> 本节优先级高于正文任何位置。冲突时以本节为准。

### E1 · `post()` 的 body 构造有 bash 解析坑（已修，helper 块）

**现场**：运维第一次改配置就全线失败，后端一律回 `{"success":false,"message":"请求体不是 JSON"}`，一度被误判成权限问题（实际不是 403）。

**原因**：`-d "${2:-{\}}"` 里 `${2:-{\}}` 的默认值 `{\}` 在部分 shell 下被拆成「`$2` 的值」+「一个字面 `}`」，最终 body 尾部多出一个右花括号，`JSON.parse` 必然失败。

**已改为**（见「0. 变量与工具函数」）：

```bash
post(){
  local _a="$1"; local _b="${2:-}"
  if [ -z "$_b" ]; then _b='{}'; fi
  curl -s -X POST --unix-socket "$SOCK" "http://localhost/api/$_a" \
       -H 'Content-Type: application/json' -H 'X-Trim-Userid: ops-cli' \
       --data-raw "$_b"
}
```

自检（必跑，10 秒）：任取一个幂等写操作，返回 `success:true` 才算 helper 正常：

```bash
post save_config '{"strm_reverse_delete":false}' | tee "$EVID/e1-postcheck.json"
jq -e '.success==true' "$EVID/e1-postcheck.json" && echo "POST-HELPER-OK"
```

### E2 · `revoff()` 判据恒为假（已修，helper 块）

**现场**：每个阶段的 ① 全部过不了，看起来像"反向删除没关干净"。

**原因**：`(.data.confirm_queue|length)==0` —— `confirm_queue` 是对象 `{"total":0,"items":[]}`（`pendingConfirmList()` 的返回），`length` 得 **2**，永远不成立。

**已改为**：`((.data.confirm_queue.total // 0)==0) and (((.data.confirm_queue.items // [])|length)==0)`。自检：

```bash
get strm_delete_status | jq '{enabled:.data.enabled, tomb:.data.tombstones, intents:.data.intents.total, cq:.data.confirm_queue.total}'
revoff && echo "REVOFF-OK"
```

### E3 · 计数基线：阶段 2 之后是 **3004**，不是 3003

**现场事实**：阶段 2 的 job 被取消时仍在 `phase=write`，`walkRemove`（第 4 步增量清理）在写阶段之后，**根本没执行**，所以 `Strm/测试触发链/trigger_test.strm` **仍在**。此时 `strmcount = 3003 + 1(t1-a.strm) = 3004`。

**口径修正**：

| 变量 | 值 | 何时定义 | 用在哪些阶段 |
| --- | --- | --- | --- |
| `BASELINE_STRM` | **3003** | 阶段 0 ⑧（含 `trigger_test.strm`） | 阶段 1、阶段 2 ⑥ |
| `BASE2` | **3004** | 阶段 2 ⑧（实测写入，见下） | 阶段 3 ⑧、阶段 4、阶段 5、阶段 6 |

```bash
# 阶段 2 ⑧ 执行（已写进正文）
{ echo "BASE2=$(strmcount)"; echo "P2_TRIGGER_STILL_THERE=$(ls "$TEST_OUT"/trigger_test.strm 2>/dev/null | wc -l)"; } \
  | tee -a "$EVID/p0-baseline.md"
```

**注意**：`trigger_test.strm` 的清理**顺延到下一次完整的全量同步**（只要那次 job 真的走完第 4 步）。它一旦被清掉，`BASE2` 就应回到 3003（= `BASELINE_STRM`）。所以：

- 判据里写 `$BASE2`，**不要写死 3004**；
- 每次以 `strmcount` 判定前先 `ls "$TEST_OUT"/trigger_test.strm`，在 vs 不在，决定用 3004 还是 3003；
- 报告里必须写明"本轮结束时 `trigger_test.strm` 在/不在"。

### E4 · 阶段 2 判据不可执行 → v2：用「隔离映射」把全量变成单目录

**为什么 v1 不行**：`strm_sync` **没有增量扫描路径**。`strm_incremental` 只控制两件事——`updated/added` 的计数归类（`server.js:4827`）和本地失效清理（`server.js:4908`）——**不控制扫描范围**。任何一次 `strm_sync` 都会：① 用 `getDirList` 递归遍历整棵云端树（`server.js:4610-4668`，745 目录）；② 对 `expectedByRel` 里全部 9819 个条目走写循环（`server.js:4810-4875`）；③ 每个条目还要过一遍同目录的刮削侧车（见 E5 的性能分析）。本库规模下这不是"20 分钟阶段"，是小时级。

**解法**：`strmSync(payload)` 支持 `mapping_id` 过滤（`server.js:4370-4374`），所以给测试单独建一条**只覆盖测试子目录**的映射，同步就变成 1 个目录、1~2 个文件，秒级完成，且完全不碰生产 `Strm/`。

```bash
# 2v-1 建隔离输出目录（生产 Strm 树之外；必须在媒体库白名单内 —— 见 E10）
ISO_OUT="$BASE/_iso_测试触发链"
mkdir -p "$ISO_OUT"

# 2v-2 建隔离映射：source=云端「测试触发链」，target=上面这个空目录
post save_strm_mapping "$(jq -nc \
  --arg cid "$SUB_CID" --arg td "$ISO_OUT" \
  '{id:"test-isolated", name:"测试-隔离", source_cid:$cid,
    source_name:"/媒体库/已整理/测试触发链", target_dir:$td, enabled:true}')" \
  | tee "$EVID/p2v-mapping.json"

# 2v-3 只跑这一条映射
post strm_sync '{"mapping_id":"test-isolated"}' | tee "$EVID/p2v-enqueue.json"
sfinish && get strm_job | jq '.data.job | {state,phase,errors,added,removed,skipped}' | tee "$EVID/p2v-job.json"
ls -l "$ISO_OUT" | tee "$EVID/p2v-out.txt"
```

**判据（v2，四条全真）**：

| # | 比较式 | 含义 |
| --- | --- | --- |
| P2v-a | `job.state=="done"` 且 `job.errors==0` | 单目录同步跑完 |
| P2v-b | `ls "$ISO_OUT" \| grep -c 't1-a.strm' == 1` | 云端 `t1-a.mp4` 被正确投影成本地 `.strm` |
| P2v-c | `strmcount`（整树）不变（仍 `$BASE2`）；`records == strmcount + 隔离目录 .strm 数`（E13） | 隔离映射没有写到生产 `Strm/` 下 |
| P2v-d | `.strm` 内容含 `pickcode=` 且前缀是 `http://<host>:<relay_port>` | 基址拼装正确 |

**增量清理的对照（原来放在阶段 3，可以在这里做，零云端动作）**：往隔离目录放一个"孤儿" `.strm`，用 `strm_incremental` 的 false/true 跑两轮：

```bash
printf 'http://127.0.0.1:1/orphan\n' > "$ISO_OUT/orphan-test.strm"
touch -d '2 hours ago' "$ISO_OUT/orphan-test.strm"     # 必须早于 syncStartedAt-5s，否则被 grace 跳过

post save_config '{"strm_incremental":false}'
ORIG_INC=$(cfgv .strm_incremental)      # 先记原值，收尾要还原
post strm_sync '{"mapping_id":"test-isolated"}'; sfinish
ls "$ISO_OUT" | grep -c 'orphan-test.strm' | tee "$EVID/p2v-orphan-off.txt"   # 期望 1

post save_config '{"strm_incremental":true}'
post strm_sync '{"mapping_id":"test-isolated"}'; sfinish
ls "$ISO_OUT" | grep -c 'orphan-test.strm' | tee "$EVID/p2v-orphan-on.txt"    # 期望 0
get strm_job | jq '.data.job | {removed,cleanup_skipped}' | tee "$EVID/p2v-removed.json"   # removed>=1
```

**收尾（必须做，否则隔离映射会一直在）**：

```bash
post delete_strm_mapping '{"id":"test-isolated"}'
post save_config "{\"strm_incremental\":$ORIG_INC}"     # 原值来自阶段 3 ①

# ⚠️ 真机勘误（E15）：这里原本是 rm -rf "$ISO_OUT"，它已经踩坑两次 ——
#    delete_strm_mapping 不清 records，删目录后关闭态扫描器会把"记录在、文件不在"
#    推成 source=sweep 的 pending 意图（见 generated/115pan-orphan-records-defect.md）。
#    正确做法（停机窗口，三件一起做）：
#      ① stop 应用 → ② 备份 records/intents → ③ 从 records 里删掉 mapping_id=="test-isolated" 的键
#      → ④ 清 intents 对应条目 → ⑤ start → ⑥ sleep 35 后确认 intents 仍为 0 → ⑦ 此时才可删目录
#    不值得为一次性测试目录开停机窗口时：**目录留着**（它在 Strm 之外，strmcount 数不到）。
echo "保留 $ISO_OUT（不要 rm -rf）；如需彻底清理见上方三件套"
ls "$BASE/Strm/测试触发链"                              # 生产测试目录原样（t1-a.strm / trigger_test.strm 都还在）
```

> 取消 `strm_sync` 用 `post strm_cancel '{}'`；取消后 job 状态是 `cancelled`，**不会**执行 `walkRemove`，所以任何"清理类"判据都拿不到结果——这也是 E3 里 `trigger_test.strm` 残留的直接原因。

### E5 · 接口路径：`/api/<action>`（不是 `/action/<action>`）

`main.js` 的路由对两者都认（含 `/action/` 就切段，否则取最后一段），但 **fnOS 网关只放行 `/api/*`**：走 `/action/*` 一律 404「未知动作」。全文已统一为 `/api/<action>`（helper 里一处定义，正文不重复拼 URL）。

自检：

```bash
get get_config | jq -e '.success==true' >/dev/null && echo "GET-PATH-OK"
```

### E6 · 阶段 2 性能异常的定性结论（供工程侧）

**配置改动不是触发源**：`save_config` 里会触发自动同步的只有 `strm_base_url` / `relay_port`（`server.js:2624-2646` 的 `linkChanged`）。`upload_delete_source` / `upload_generate_strm` / `strm_reverse_delete` 都不在该判断里——改它们不会发起同步。`upload_generate_strm` 只在**下一次上传完成后**调度一次全量同步（`server.js:5301-5320`，5s 防抖）。

**真正的放大点**：

1. 没有增量扫描（E4），每次同步都是全树；
2. 写阶段的侧车循环是 `文件数 × 同目录侧车数`：刮削分支**没有同名过滤**（`server.js:4866-4870`），字幕分支有（`server.js:4863-4866`）；
3. 每个侧车判定的第一步是 `fs.statSync`（`server.js:5009-5013`），**本地缺失或大小不符就走 `downloadFile`**（`client.js:1623-1656`：先 `getDownloadUrl` 再下载），而 `download_link` 在所有 profile 下都是 **1 QPS**（`limiter.js:40-58`）；
4. 下载失败的侧车**没有负缓存**：同目录每个媒体文件都会再试一次。

结论：这是**结构性缺陷**（不是本轮特殊配置造出来的），只是本库 9819 文件 + 需要补下载的侧车把它放大到 26 小时量级。建议报工程侧三条：① `strm_incremental` 名副其实（按 `mtime`/`synced_at` 跳过未变目录）；② 刮削分支按 base 过滤 + 目录级去重（同一侧车每轮最多一次）；③ 失败侧车加负缓存/熔断。

---

## 真机勘误（阶段 8 跑完后回写 · E7–E15）

> 来源：阶段 8 真机执行时暴露的 8 处"卡与实际不符"（E7–E14），加一条本轮连带修正（E15）。
> **同一类错误不要只改一处**：本卡与 `115pan-validation-steps-8-12.md` 已同步改过，8–12 卡的「附录 E」是这张表的完整版。

| # | 卡里原来写的 | 实际（真机） | 本卡已改的位置 |
| --- | --- | --- | --- |
| **E7** | `SOCK=/vol1/@appdata/p115assistant/app.sock` | **`/vol1/@appcenter/p115assistant/app.sock`**；`@appdata` 下没有这个 socket → `get`/`post` 全空返回 | §0 助手块 |
| **E8** | `mkiso` 用 `source_path` | 映射对象的字段是 **`source_name`**（写错不报错、但不存源路径） | 勘误 E4 的 `2v-2` |
| **E9** | `grep ... "$D"/logs/*` | 没有 `logs/` 目录；只有 **`$D/run-log.ndjson`**（结构化 `{t,l,y,x}`）与 **`$D/app.log`** | 本卡用 `logtail`（走 API），无需改；8–12 卡已改为 `rloggrep` |
| **E10** | （8–12 卡铁律）隔离目录 `/vol1/p115-test-evidence/iso-pN/` | **该路径不在 `TRIM_DATA_ACCESSIBLE_PATHS` 白名单**，`save_strm_mapping` 直接拒 → 隔离目录必须放 `/vol1/1000/媒体库/_iso_pN`（在媒体库下、`Strm` 之外） | E4 `2v-1`、阶段 3 ③-A 的 `ISO_OUT` |
| **E11** | — | `upload_once` 的 `source` 受**同一套**白名单约束 | 阶段 1 ①（本卡 `$TEST_SRC` 本就在白名单内，无需改，已加警示） |
| **E12** | `cq:(.data.confirm_queue\|length)` | `confirm_queue` 是 `{total,items}` 对象，`\|length` 恒为 2 → 用 **`.total`**（本卡的 `revoff()` 早已用 `.total`，属正确写法） | 本卡无需改（仅保留说明） |
| **E13** | `records == strmcount` | 有隔离映射活着时**必然不等**：`records` 记所有映射，`strmcount` 只数生产 `Strm` 树 → 判据改为 **`records == strmcount + 隔离目录 .strm 数`** | P2v-c 与阶段 2/3 的计数口径 |
| **E14** | （缺）`upload_once` 的行为说明 | 它按 `source` **最后一级目录名**在云端多建一层同名目录并放副本，且**忽略 `target_path` 多层结构** | 阶段 1 ① 已加说明（本卡 source 末级与目标同名，不产生额外层） |
| **E15** | `rm -rf "$ISO_OUT"`（E4 收尾、阶段 3 ⑧） | 删映射**不清 `records`**，`rm -rf` 后关闭态扫描器把"记录在、文件不在"推成 `source=sweep` 的 `pending` 意图（已踩两次） | E4 收尾、阶段 3 ⑧ —— 改为"目录保留"或走 8–12 卡附录 A 三件套 |

**改完后的自检口径**（本卡所有 bash 块已重跑 `bash -n`，全部通过）：

```bash
# 只查「本勘误表之前」的正文（勘误表自己当然会出现这些字样）
BODY(){ awk '/^## 真机勘误（阶段 8 跑完后回写/{exit} {print}' 115pan-validation-steps-0-7.md; }

CODE(){ BODY | grep -v '^[[:space:]]*#' | grep -v '^[[:space:]]*>'; }   # 去注释行 + 去引用块说明

CODE | grep -n 'appdata/p115assistant/app.sock'   # 期望 0 行
CODE | grep -n 'source_path'                      # 期望 0 行
CODE | grep -n 'rm -rf "\$ISO_OUT"'               # 期望 0 行（只允许出现在警示注释里）
CODE | grep -n 'Strm/_iso_'                       # 期望 0 行
CODE | grep -n 'confirm_queue|length'             # 期望 1 行：E2 勘误段的**说明文字**（记录旧 bug），不是可执行代码
CODE | grep -nE '\$ISO([^_]|$)'                   # 期望 0 行（本卡只有 $ISO_OUT，没有裸 $ISO）
```
