/**
 * 影片详情的**模块级**缓存 —— 跨组件卸载存活。
 *
 * ⚠️ 为什么需要（2026-12-08 用户反馈「原插件打开详情页很丝滑」）
 * ------------------------------------------------------------
 * 我们的详情抽屉每次打开都 `detail.value = null` 然后等 /api/detail，
 * 而 javdb 冷查询实测 5~6 秒（热门片命中 javdb 缓存也要 0.6~1 秒）。
 * 用户重复打开同一部片，每次都要重新等 —— 这就是「不丝滑」的来源。
 *
 * 原插件（composables/detailCache.ts）的做法：
 *   `CACHE['detail:'+number] = {data, t}` 模块作用域 Map，
 *   打开抽屉先读缓存**立刻画**，命中就不转圈。
 *
 * 这里照抄同一思路，但简化了两点：
 *   1. 不用 reactive(Map) —— 我们不是靠它触发重绘，
 *      而是把缓存内容当初始值塞进 ref，响应式由 ref 自己管。
 *   2. 不做实例作用域（原插件有多实例分身的场景，我们没有）。
 *
 * 缓存策略：
 *   · TTL 30 分钟 —— 详情基本不变，但太久了演员/评分会过时
 *   · 容量上限 60 条 —— 防止翻一晚上片子把内存吃满（LRU 淘汰）
 *   · 只缓存成功结果 —— 失败不缓存，否则一次网络抖动会让这部片
 *     半小时内反复命中错误
 */

/** 缓存条目：{ data, t } —— t 是写入时间戳（ms） */
const cache = new Map()

/** 缓存有效期（ms）。30 分钟：详情变化很慢，但也不能永久。 */
const TTL = 30 * 60 * 1000

/** 容量上限。超出后淘汰最旧的（Map 保持插入顺序，取第一个即可）。 */
const MAX = 60

/** 缓存键：番号优先，没番号才用 javdb 内部 id。 */
function keyOf(number, mid) {
  const n = String(number || '').trim().toUpperCase()
  if (n) return `n:${n}`
  const m = String(mid || '').trim()
  if (m) return `m:${m}`
  return ''
}

/**
 * 读缓存。
 *
 * :return: 详情对象；没有或已过期返回 null
 */
export function getDetail(number, mid) {
  const k = keyOf(number, mid)
  if (!k) return null
  const hit = cache.get(k)
  if (!hit) return null
  if (Date.now() - hit.t > TTL) {
    cache.delete(k)
    return null
  }
  return hit.data
}

/**
 * 写缓存（只存成功结果）。
 *
 * 顺手做 LRU：超容量就删最早插入的那条。
 */
export function putDetail(number, mid, data) {
  const k = keyOf(number, mid)
  if (!k || !data || typeof data !== 'object') return

  // 已存在先删再插 —— 保证 Map 里的顺序是「最近写入在后」，
  // 这样淘汰时删第一个就是最久没更新的。
  cache.delete(k)
  cache.set(k, { data, t: Date.now() })

  while (cache.size > MAX) {
    const oldest = cache.keys().next().value
    cache.delete(oldest)
  }
}

/** 删一条（详情页「重新抓取」用）。 */
export function dropDetail(number, mid) {
  const k = keyOf(number, mid)
  if (k) cache.delete(k)
}

/** 清空（设置页「清理缓存」用）。 */
export function clearDetailCache() {
  cache.clear()
}

/** 当前缓存条数（调试用）。 */
export function detailCacheSize() {
  return cache.size
}
