/**
 * 缺封面补图队列。
 *
 * 历史
 * ----
 * 最初照原插件 common.ts 写成「严格串行 + 每次只排 3 个」。
 * 实测（2026-12-06）：后端单张补图约 900ms（要走 javdb 子进程 + 站点请求），
 * 严格串行补 31 张要近 30 秒 —— 用户看到的就是「一大批图裂着」。
 *
 * 现在的策略
 * ----------
 * 1. **一次排满**：队列里有多少缺图就排多少，不再每次只塞 3 个；
 * 2. **并发 3 路**：同时跑 3 个请求。后端 `_fill_cover` 自带 2.2s 站点限流
 *    和 kv 缓存，并发压不出问题，但延迟直接降到 1/3；
 * 3. **补到即回填**：每个请求回来就更新对应那张卡，不重建列表
 *    （用户可能正点着「下载」，重绘会点空）；
 * 4. **失败不重试**：补不到的记空串，避免同一个番号反复打站点。
 *
 * 为什么不做成前端直连图床：javdb/dmm 的图很多网络直连不通，
 * 必须走后端代理（也顺带规避了 referrer 和 CORS）。
 */
import { ref } from 'vue'
import { api } from '../api'

/**
 * 同时在跑的补图请求数。
 *
 * 实测（2026-12-06）后端单张约 1.0-1.9s，瓶颈在 DMM/javdb 的网络往返，
 * 不是 CPU。6 路并发实测 6 张 11.1s（≈1.85s/张），基本线性不排队，
 * 40 张约 13s 补完。再高收益递减，且会对站点不友好。
 */
const CONCURRENCY = 6

const queue = []
const tried = new Set()
let inflight = 0
/**
 * 代际令牌：每次 resetCoverQueue() 递增。
 * 旧代际的在途请求回来后只归还并发额度，绝不回写 covers ——
 * 否则切筛选后上一次的补图结果会把新列表的封面覆盖掉。
 */
let generation = 0

/**
 * 补图结果：number → 封面地址。响应式，模板里直接 `covers[num]` 取。
 * 补不到的也记成空串，避免反复重试同一个番号。
 */
export const covers = ref({})

/** 队列里还有多少活（调试用）。 */
export const pending = ref(0)

/**
 * 把一批缺图番号排进队列。
 *
 * @param {Array<{number?: string, cover?: string}>} items 列表项
 */
export function queueMissing(items) {
  const list = Array.isArray(items) ? items : []
  for (const it of list) {
    const num = String(it?.number || '').trim()
    if (!num) continue
    if (it?.cover) continue // 已有图不用补
    if (tried.has(num)) continue // 补过（含失败的）不再排
    tried.add(num)
    queue.push(num)
  }
  pending.value = queue.length
  void pump()
}

/** 消费队列：最多 CONCURRENCY 路并发。 */
async function pump() {
  while (inflight < CONCURRENCY && queue.length) {
    const num = queue.shift()
    const gen = generation
    pending.value = queue.length + inflight
    inflight += 1
    void fillOne(num, gen)
  }
  if (!inflight) pending.value = queue.length
}

async function fillOne(num, gen) {
  try {
    const d = await api.ptSquareCover(num)
    if (gen !== generation) return // 旧代际结果作废，不回写
    const url = String(d?.cover || '')
    // 补不到也记空串：不再重复请求同一个番号
    covers.value = { ...covers.value, [num]: url }
  } catch {
    if (gen !== generation) return
    // 补图失败不打扰用户，下次刷新可再试
    covers.value = { ...covers.value, [num]: '' }
  } finally {
    inflight -= 1
    pending.value = queue.length + inflight
    // 旧代际请求只归还并发额度；若新队列因此腾出槽位，继续推进新队列
    if (queue.length) void pump()
  }
}

/** 清掉「补过」的记忆（切筛选/刷新列表时用，让新一批能重新排）。 */
export function resetCoverQueue() {
  generation += 1 // 让 reset 之前发出的在途请求结果作废
  queue.length = 0
  tried.clear()
  covers.value = {}
  pending.value = inflight
}

/** 取某个番号的补图结果（undefined = 尚未补）。 */
export function coverOfNumber(num) {
  return covers.value[String(num || '')]
}
