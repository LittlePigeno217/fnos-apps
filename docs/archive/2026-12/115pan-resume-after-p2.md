# 阶段 2 处置与续跑指令（给运维）

> 结论：**取消那个 v1 job**，阶段 2 改用隔离映射重跑（秒级）。取消不会造成任何未验证损失。

---

## 1. 决定：取消（Option A）

理由三条，都是硬的：

1. **它已经不是在测"能不能生成"，而是在测"9879 个文件能不能刮完"**。P2 要证的就一件事：云端 `t1-a.mp4` 能被投影成本地 `t1-a.strm`。这一条在第 1 分钟就已经证成了（`t1-a.strm` 已落地、`errors=0`、`removed=0`），后面 14 分钟全是在遍历无关的生产文件。等它跑完拿不到任何额外信息。
2. **26 小时 ETA 期间基线是活的**。job 在跑、`strmcount` 在变、队列不空闲，阶段 3 的 `idle && jidle` 门槛永远过不了。留着它等于整条流水线停摆。
3. **取消无损可重跑**。v1 判据已被 E4 判为不可执行，重跑也不会走 v1；v2 隔离映射 3 分钟内跑完，且结果等价甚至更严（隔离目录里只有一个文件，判据不会被他人的 `.strm` 干扰）。

**唯一代价**：`trigger_test.strm` 的清理继续顺延（本来就没发生），以及 `walkRemove` 在真机上的行为这轮仍然没验——这条本来就已列为"未验证项 4"，顺延阶段 8。

### 取消命令

```bash
source "$EVID/p0-baseline.md" 2>/dev/null
post strm_cancel '{}' | tee "$EVID/p2-cancel.json"
for i in $(seq 12); do
  st=$(get strm_job | jq -r '.data.job.state // "null"'); echo "state=$st"
  [ "$st" = "cancelled" ] || [ "$st" = "done" ] || [ "$st" = "error" ] || [ "$st" = "null" ] && break
  sleep 5
done
get strm_job > "$EVID/p2-job-cancelled.json"
```

取消后**必须**确认三件事，缺一条就停：

```bash
get strm_job | jq -e '(.data.job==null) or (.data.job.state=="cancelled")' && echo "JOB-STOPPED"
get strm_delete_status | jq '{enabled:.data.enabled, running:.data.running, tomb:.data.tombstones, intents:.data.intents.total, cq:.data.confirm_queue.total}'
ls -l "$TEST_OUT"/trigger_test.strm && echo "trigger_test 仍在（预期）"
```

期望：`running=false`、墓碑四项 0、`intents.total=0`、`confirm_queue.total=0`、`trigger_test.strm` 仍在。**不需要**任何回滚（本轮没改配置）。

---

## 2. 阶段 2 重跑：v2 隔离映射（3 分钟）

照着执行卡 `115pan-validation-steps-0-7.md` 的 **勘误 E4** 做，判据直接用 E4 那张表：

| # | 判据 | 期望 |
| --- | --- | --- |
| P2v-a | `job.state=="done"` 且 `job.errors==0` | 单目录同步跑完 |
| P2v-b | `ls "$ISO_OUT" \| grep -c 't1-a.strm' == 1` | 云端 → 本地投影成立（**这就是阶段 2 要证的全部**） |
| P2v-c | `strmcount` 仍 == `$BASE2` | 隔离映射没写到生产 `Strm/` |
| P2v-d | `.strm` 内容含 `pickcode=` 且前缀是 `http://<host>:<relay_port>` | 基址拼装正确 |

跑完**立刻拆**（不拆会挂在映射列表里，下次全量还会遍历它）：

```bash
post delete_strm_mapping '{"id":"test-isolated"}'
rm -rf "$ISO_OUT"
```

---

## 3. 顺序上的一个建议

v2 跑通后，**阶段 3 也走同一条隔离映射**（卡里已改成 ③-A 快车道），不要再回去跑整树。阶段 3 的核心判据是"`incremental=false` 不清 / `=true` 清 1 条 / `intents` 不涨"，隔离目录里种一个 `t1-a.strm` 就能验，且 `removed==1` 的计数比全树干净（全树里 `removed` 会被 `trigger_test.strm` 之类的残留污染）。

阶段 6 改端口同样会触发整树同步——那时候别等，按卡里阶段 6 的提示改用隔离映射验端口注入。

---

## 4. 报给工程侧的三条（E6 已写在卡里）

1. `strm_incremental` 名不副实：它只控「计数归类」和「本地失效清理」，**不控扫描范围**，每次同步都是全树递归（`server.js:4610-4668`）。
2. 写阶段的刮削侧车循环**没有同名过滤**（`server.js:4866-4870`），复杂度是 `文件数 × 同目录侧车数`；字幕分支有过滤（同一处 4863-4866）。这是 `scrapes_skipped` 累计 7.9 万次的主因。
3. 侧车缺失会走 `downloadFile`（`client.js:1623-1656`），而 `download_link` 全 profile **1 QPS**（`limiter.js:40-58`），失败**没有负缓存** → 同目录每个媒体文件都重试一次。三条叠加 = 26 小时。
