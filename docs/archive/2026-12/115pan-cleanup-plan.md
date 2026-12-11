# 115 网盘助手 · 测试资产清理方案（阶段 10 后）

> **状态：待审。本文档不执行任何操作，只出方案。**
> 生成时间：2026-12-03 07:0x（NAS 本地）
> 执行方式：主持人逐条批注后，由运维按 §7 的顺序执行。

---

## 0. 一句话结论

**分两批做：先在应用运行时用 `disk_delete` 删 52 个云端测试文件，然后立刻停机做"删映射 + 清 records + 清 intents"，最后启动验证。**

**不能反过来**（先停机就没法调 `disk_delete`），**也不能只删云端不删映射**（映射还在 → 下次同步 `walkRemove` 会删本地 `.strm` 并记 `scan` 意图，比现在更乱）。

---

## 1. 现状快照（只读采集，`07:0x`）

| 项 | 值 |
|---|---|
| 版本 | 1.6.7 / `d17d64cf…` / 271034 |
| pid | 2356143 |
| `strm_reverse_delete` | **false**（已关） |
| `strm_incremental` | true |
| `strmcount` | **3013** |
| `records` | **3150** |
| `intents` | **3**（`deleted`×2 + `absent`×1） |
| 墓碑四项 | 全 0 |
| `confirm_queue.total` | 0 |
| `guard_degraded` | 51（10-4 累计值，非异常） |
| ERROR | 5 |
| 删除计数 | 16 |
| 映射 | **6 条** |
| 云端 `测试触发链/` | **70 个条目**（`disk_list` 缓存视图） |

---

## 2. 云端文件清单（`测试触发链/` 下 70 个条目）

### 2.1 分类表

| 类别 | 文件 | 数量 | 来源阶段 | 后续 11/12 需要？ | 建议 |
|---|---|---|---|---|---|
| **A. 熔断测试批量文件** | `p10-b1.mp4` … `p10-b51.mp4` | **51** | 阶段 10-4 | **不需要** | **删（P0）** |
| **B. 1.6.7 验收产物** | `p167-b.mp4` | 1 | 1.6.7 §5.2 | 不需要 | **删（P1）** |
| **C. 探测目录** | `_flush_probe/`（空） | 1 | 1.6.6 P0-2 / P3 | 不需要 | **删（P2）** |
| **D. 阶段 5 批量测试** | `t3-01.mp4` … `t3-10.mp4` | 10 | 阶段 5 | 不需要 | **建议保留**（体积小，且是"常规媒体"样本） |
| **E. 阶段 4/6 观察对象** | `t1-a.mp4` / `.nfo` / `.srt`、`t2-b.mp4` | 4 | 阶段 4/6 | 不需要 | **建议保留**（阶段 6 用它验过端口注入，未来回归可复用） |
| **F. 阶段 9 结构** | `p9sub/`（含 `deepA/`、`deepB/`，`deepB` 空、`deepA` 有 `p9-a.mp4`） | 1 目录 | 阶段 9 | **可能要用**（11/12 若需多层结构） | **保留** |
| **G. 用户资产** | `trigger_test.mkv` / `trigger_test.nfo` | 2 | 历史遗留 | — | **绝对不碰** |

**小计**：A+B+C = **53 个条目**可删；D+E+F+G = **17 个条目**保留。

删完 `测试触发链/` 从 70 → **17 个条目**。

### 2.2 `p10-guard.mp4` 与 `p166-ttl`

- `p10-guard.mp4`：**已在 10-5 被用户删除**（进回收站），不在清单里
- `p166-ttl`：不在 `07:0x` 的缓存视图里（用户已删，或缓存未刷新）

### 2.3 云端删除方式

**必须用 `disk_delete` 应用接口**，理由（按主持人的硬要求 + 我的补充）：

1. 网页端批量删会让**关闭态扫描器（`_strmIntentSweeper`）一次性推几十条意图** —— 那是 51 条 `sweep` 意图，比现在乱得多
2. `disk_delete` 会调 `_invalidateBrowseCache()`（1.6.6 之后失败路径也刷），**顺便把缓存刷干净**，为后续验证提供新鲜数据
3. 155 个条目逐条调用太慢，**用批量一次传多个 `file_ids`**（`diskDelete` 支持数组）

---

## 3. 隔离映射清单

| 映射 id | 名称 | target_dir | 对应阶段 | 后续需要？ | 建议 |
|---|---|---|---|---|---|
| `1789673693134-34469` | **Strm通道** | `/vol1/1000/媒体库/Strm` | **生产** | — | **绝对不许动** |
| `p8-iso` | 校验-p8-iso | `/vol1/1000/媒体库/_iso_p8` | 阶段 8 | 否 | **删** |
| `p9-iso` | 校验-p9-iso | `/vol1/1000/媒体库/_iso_p9` | 阶段 9 | 否（目录留） | **删** |
| `p167-iso` | 校验-p167 | `/vol1/1000/媒体库/_iso_p167` | 1.6.7 验收 | 否 | **删** |
| `p10-iso` | 校验-p10-iso | `/vol1/1000/媒体库/_iso_p10` | 阶段 10 | 否 | **删** |
| `p10b-iso` | 校验-p10b-iso | `/vol1/1000/媒体库/_iso_p10b` | 阶段 10-4 | 否 | **删** |

**`p166probe-iso` 已经在 1.6.6 验收后删除**（`delete_strm_mapping` 成功），但它的 **14 条 records 孤儿还在**（见 §4）。

**删完剩 1 条映射：`Strm通道`。**

---

## 4. `records` 清理方案

### 4.1 当前分布（3150 条）

| 前缀 | 条数 | 状态 |
|---|---|---|
| `1789673693134-34469` | **3013** | **生产，绝对不动** |
| `p10b-iso` | 66 | 映射将删 → 记录应删 |
| `p167-iso` | 15 | 同上 |
| `p10-iso` | 15 | 同上 |
| `p9-iso` | 14 | 同上 |
| `p166probe-iso` | **14** | **映射已删，记录是孤儿** |
| `p8-iso` | 13 | 映射将删 → 记录应删 |

**要清的总数 = 66+15+15+14+14+13 = 137 条**，清完 `records` = **3013 = `strmcount`** ✅

### 4.2 清理方式

```jq
with_entries(select(.key | startswith("1789673693134-34469:") | not))
```

即**白名单保留生产前缀，其余全删** —— 比"黑名单删 6 个前缀"更安全（不会漏掉未来新增的孤儿）。

**校验**：`jq -e 'keys|length==3013 and (keys|map(startswith("1789673693134-34469:"))|all)'`

---

## 5. `intents` 那 3 条

```
deleted   tombstone  /vol1/1000/媒体库/_iso_p8/p8-del.strm
deleted   tombstone  /vol1/1000/媒体库/_iso_p167/p167-a.strm
absent    tombstone  /vol1/1000/媒体库/_iso_p10/p10-guard.strm
```

**全部是正常终态，没有半成品。**

**两个选项**：

| 选项 | 做法 | 优点 | 缺点 |
|---|---|---|---|
| **A（建议）** | **全清**（`entries` 变空对象） | `revoff()` 判据能过，阶段 11 前置检查不再红 | 失去"三条终态就在账本里"的直接证据 |
| B | 留着 | 证据留在原地 | 阶段 11 每次前置都要解释一遍；且 `intents.total != 0` 会让 `revoff()` 一直失败 |

**证据不会丢**：`$EVID` 下已有 `st-p8-e1-after.json`、`st-p9b-after-confirm.json`、`st-p10-absent.json` 三份快照，加上 `patches/backup/` 里的账本备份。**我建议 A。**

如果选 B，阶段 11 的 `revoff()` 要临时降级成「墓碑 0 + cq 0」。

---

## 6. 保留项（明确不删）

### 6.1 云端

| 项 | 理由 |
|---|---|
| `trigger_test.mkv` / `.nfo` | 用户资产，历史遗留，**任何情况下不碰** |
| `p9sub/`（`deepA` + `deepB` + 里面的 `p9-a.mp4`） | 阶段 9 建立的多层结构，11/12 若需"隔离目录内嵌套"可直接复用 |
| `t1-a.mp4/.nfo/.srt`、`t2-b.mp4` | 阶段 4/6 的观察对象，未来端口回归测试可复用 |
| `t3-01~10.mp4` | 阶段 5 批量测试样本，10 个 32KB 文件，占空间可忽略 |

### 6.2 本地隔离目录（**全部保留，一个都不 `rm -rf`**）

```
/vol1/1000/媒体库/_iso_p8           13 .strm
/vol1/1000/媒体库/_iso_p9           14 .strm（含 p9sub/deepA、deepA.old、deepB、deepB.old）
/vol1/1000/媒体库/_iso_p166probe    14 .strm（映射已删，纯孤儿）
/vol1/1000/媒体库/_iso_p167         15 .strm
/vol1/1000/媒体库/_iso_p10          15 .strm
/vol1/1000/媒体库/_iso_p10b         66 .strm
```

**理由**：这些目录在 `Strm` 树之外，`strmcount` 数不到它们，留着不影响任何判据。**`rm -rf` 会立刻触发 sweeper 推意图**（两次踩坑教训）。

### 6.3 本地源目录（保留）

```
/vol1/1000/媒体库/_p9src        2 个文件
/vol1/1000/媒体库/_p167src      2 个文件
/vol1/1000/媒体库/_p10src       1 个文件
/vol1/1000/媒体库/_p10bsrc      51 个文件
/vol1/1000/媒体库/_p166probe    1 个文件
/vol1/1000/媒体库/link/测试触发链/_p8src   4 个文件
```

### 6.4 生产 `Strm` 树

**3013 个 `.strm` 一个不动。**

---

## 7. 执行步骤（三阶段，顺序不能错）

### 阶段 1：删云端文件（应用运行中）

```bash
# 1.0 先取全量 file_id（一次 disk_list，之后不再列同一个 cid）
get "disk_list?cid=3515773356727076347" > "$EVID/cleanup-before.json"

# 1.1 提取要删的 id：p10-b* (51) + p167-b.mp4 (1) + _flush_probe (1) = 53 个
IDS=$(jq -c '[.data.items[] | select(.name|test("^p10-b[0-9]+\\.mp4$|^p167-b\\.mp4$|^_flush_probe$")) | .id]' \
      "$EVID/cleanup-before.json")
echo "$IDS" | jq 'length'    # 期望 53

# 1.2 批量删除（diskDelete 支持 file_ids 数组，一次调用）
post disk_delete "{\"file_ids\":$IDS}" | tee "$EVID/cleanup-cloud-del.json"
#   期望 {"success":true,"message":"已删除 53 项"}

# 1.3 立刻验证 + 立刻停机（不给 _tick 抓到的窗口）
sleep 2
# ──→ 直接进阶段 2 的 stop
```

**为什么删云端不会推意图**：`_tick` 的快照扫的是**本地 `.strm`**，不扫云端；云端少了文件不会让本地快照变化。推意图的是 `walkRemove`（同步时），而下一步就停机了。

### 阶段 2：停机 + 改三个文件（一次窗口做完）

```bash
DK="docker run --rm --entrypoint /usr/trim/bin/appcenter-cli ..."
timeout 60 $DK stop p115assistant
sleep 4
pgrep -af "node.*p115assistant/server/main.js"   # 必须为空

BAK="$DATA_DIR/patches/backup/cleanup-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$BAK"
cp -a "$DATA_DIR/p115assistant_config.json"        "$BAK/"
cp -a "$DATA_DIR/p115assistant_strm_records.json"  "$BAK/"
cp -a "$DATA_DIR/strm_delete_intents.json"         "$BAK/"
sha256sum "$BAK"/* | tee "$BAK/SOURCE.sha256"

# 2.1 改 config：只保留生产映射
jq '.strm_mappings |= map(select(.id=="1789673693134-34469"))' \
   "$DATA_DIR/p115assistant_config.json" > /tmp/cfg.cleanup.json
jq -e '.strm_mappings|length==1' /tmp/cfg.cleanup.json && \
jq -e '.upload_mappings|length==2' /tmp/cfg.cleanup.json
#   注意：upload_mappings（媒体库 / 媒体库2）必须原样保留 2 条

# 2.2 改 records：白名单保留生产前缀
jq 'with_entries(select(.key | startswith("1789673693134-34469:")))' \
   "$DATA_DIR/p115assistant_strm_records.json" > /tmp/records.cleanup.json
jq -e 'keys|length==3013' /tmp/records.cleanup.json

# 2.3 改 intents（按 §5 选项 A：全清）
jq '.entries |= {}' "$DATA_DIR/strm_delete_intents.json" > /tmp/intents.cleanup.json
jq -e '.entries|length==0 and .schema==1' /tmp/intents.cleanup.json

# 2.4 三个都过了再原子替换（顺序：records → config → intents）
for f in records config intents; do :; done
cp -a /tmp/records.cleanup.json "$DATA_DIR/p115assistant_strm_records.json.new"
chown --reference="$DATA_DIR/p115assistant_strm_records.json" \
      "$DATA_DIR/p115assistant_strm_records.json.new"
mv -f "$DATA_DIR/p115assistant_strm_records.json.new" \
      "$DATA_DIR/p115assistant_strm_records.json"

cp -a /tmp/cfg.cleanup.json "$DATA_DIR/p115assistant_config.json.new"
chown --reference="$DATA_DIR/p115assistant_config.json" \
      "$DATA_DIR/p115assistant_config.json.new"
mv -f "$DATA_DIR/p115assistant_config.json.new" "$DATA_DIR/p115assistant_config.json"

cp -a /tmp/intents.cleanup.json "$DATA_DIR/strm_delete_intents.json.new"
chown --reference="$DATA_DIR/strm_delete_intents.json" \
      "$DATA_DIR/strm_delete_intents.json.new"
mv -f "$DATA_DIR/strm_delete_intents.json.new" "$DATA_DIR/strm_delete_intents.json"
```

### 阶段 3：启动 + 验证

```bash
docker run --rm --entrypoint sh ... -c '/usr/trim/bin/appcenter-cli start p115assistant'
sleep 12

# 3.1 接口
get get_config | jq -c '{fv:.data.function_version, maps:(.data.strm_mappings|length)}'
#   期望 fv=1.6.7、maps=1

get strm_delete_status | jq -c '{intents:.data.intents.total, tomb:.data.tombstones,
                                 gd:.data.guard_degraded, cq:(.data.confirm_queue.total//0)}'
#   期望 intents=0、墓碑全 0、cq=0

# 3.2 计数一致性
rcount   # 期望 3013
strmcount # 期望 3013
#   records == strmcount，且不再需要 Σ隔离（映射只剩生产一条）

# 3.3 云端条目数（disk_delete 已刷缓存，这次是新鲜的）
get "disk_list?cid=3515773356727076347" | jq '.data.items|length'
#   期望 17

# 3.4 等 35 秒再读一次 intents，确认没有被 sweeper 补记
sleep 35
icount   # 期望 0

# 3.5 60 秒后复查 records 没被回写
jq 'keys|length' "$DATA_DIR/p115assistant_strm_records.json"   # 期望 3013
```

**验证通过标准**：

```
映射数        1
records       3013
strmcount     3013
records == strmcount
intents       0（且 35 秒后仍 0）
墓碑四项       全 0
guard_degraded 0（开关关着且重启后 baseline 重置）
云端条目       17
ERROR         5（不变）
```

---

## 8. 风险与依赖（我识别到的 5 条）

### R1. 阶段 1 与阶段 2 之间如果有整树同步触发 → 会删本地 `.strm` 并记 `scan` 意图

**触发源**：只有 `save_config` 改 `relay_port` / `strm_base_url` 才会触发整树同步；本方案不改这两个键，所以**不会自动触发**。

**残余风险**：如果用户在网页端点「检查功能更新」，或者应用自己因别的原因调度了一次同步。

**缓解**：`disk_delete` 完成后 **2 秒内**执行 `stop`。

### R2. 删云端文件后，`_iso_p10b` 等目录的 66 个 `.strm` 变成"云端不存在"的孤儿

**会不会有害**：不会 —— 这些目录不在 `Strm` 树下，`walkRemove` 只扫自己映射的 `targetDir`；映射删了之后更没人管它们。

**但**：如果有人后来重新建了同 target_dir 的映射并跑同步，`walkRemove` 会一次性删掉这 66 个并记 66 条 `scan` 意图（进 `pending_confirm`）。**这是唯一的下游风险**，处理方式是：**不要再对 `_iso_p10b` 建映射**，或者建之前先把目录移走。

### R3. `p166probe-iso` 的 14 条孤儿 records

**已经存在**（映射在 1.6.6 验收后删了，records 没删）。这次的 `with_entries` 白名单会一并清掉。**这正好是阶段 11"孤儿 records 预防演练"的一个现成案例** —— 建议在阶段 11 报告里引用这 14 条作为"删映射不清 records 会留孤儿"的实证。

### R4. 删映射后 `strm_mappings` 数组只剩 1 条，但隔离目录还在

`_iso_p8` … `_iso_p10b` 六个目录合计 **137 个 `.strm`** 成为纯孤儿文件（无映射、无 records）。

**不影响任何判据**（不在 `Strm` 树）。**留着还是删掉由主持人定** —— 我倾向于留着，因为 `rm -rf` 会触发 sweeper（已验证两次）。

### R5. `guard_degraded=51` 不会因为清理而重置

它是运行时累计值，存在内存里；**重启后会随 `baseline_at` 重置为 0**。方案里阶段 2 会重启，所以启动后应该是 0。如果启动后仍是 51，说明重启没生效或者有持久化，需要另查。

---

## 9. 需要主持人批注的 6 个决策点

| # | 决策 | 我的建议 |
|---|---|---|
| D1 | 云端删哪几类？ | **A+B+C（53 个）**；D/E/F/G 保留 |
| D2 | 隔离映射删几条？ | **删 5 条**（`p8/p9/p167/p10/p10b-iso`），只留生产 |
| D3 | `p9sub/` 云端结构留不留？ | **留**（11/12 可能要用多层结构） |
| D4 | `intents` 3 条清不清？ | **清**（证据已在 `$EVID` 和账本备份里） |
| D5 | 6 个隔离目录留不留？ | **全留**，不 `rm -rf` |
| D6 | `_iso_p10b` 的 66 个孤儿 `.strm` 要不要特殊处理？ | **不处理**，但记入"不要再对 `_iso_p10b` 建映射"的约束 |

---

## 10. 回滚

任何一步失败 → 用 `$BAK` 三个文件原样 `cp -a` 回去 → `start`。

```bash
BAK=<步骤 2 里生成的目录>
cp -a "$BAK/p115assistant_config.json"       "$DATA_DIR/"
cp -a "$BAK/p115assistant_strm_records.json" "$DATA_DIR/"
cp -a "$BAK/strm_delete_intents.json"        "$DATA_DIR/"
docker run --rm --entrypoint sh ... -c '/usr/trim/bin/appcenter-cli start p115assistant'
```

**云端被删的 53 个文件**：都在 115 回收站里，可逐个恢复。但**恢复后不要再让它们进入任何映射**（否则会重新生成 `.strm` 和 records）。

---

## 11. 执行完毕后的预期状态

```
映射          1 条（Strm通道）
records       3013
strmcount     3013
records == strmcount ✅
intents       0
墓碑四项       全 0
guard_degraded 0（重启重置）
云端条目       17
ERROR         5
删除计数       16
隔离目录       6 个全在（137 个孤儿 .strm）
本地源         5 个目录全在
生产 Strm      3013 个 .strm 完好
```
