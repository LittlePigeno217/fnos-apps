/**
 * 订阅数据与动作（唯一数据入口）。
 *
 * 从 SubsView 抽出：墙面卡片、定时配置、单条/批量管理都走这里；
 * 所有写动作成功后统一 load() 刷新，错误集中 toast，组件不重复提示。
 *
 * 墙面按下载状态分组（订阅中 / 已订阅）：不参与去重（仍按 keyword），也不影响定时调度。
 * 卡片是否已下载取「任一来源已完成」即 true。
 */
import { ref, computed } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import { queueMissing } from './coverQueue'
import { ensureSubBadges } from './useSubBadges'

/** 墙面状态页签值：全部 / 订阅中（还没下载好）/ 已订阅（已下载完成）。 */
export const TAB_ALL = 'all'
export const TAB_ACTIVE = 'active'
export const TAB_DONE = 'done'

export const INTERVALS = [
  { v: 1800, label: '30 分钟' },
  { v: 3600, label: '1 小时' },
  { v: 10800, label: '3 小时' },
  { v: 21600, label: '6 小时' },
  { v: 43200, label: '12 小时' },
  { v: 86400, label: '24 小时' },
]

export const PER_ROUND = [
  { v: 3, label: '3 个' },
  { v: 5, label: '5 个' },
  { v: 10, label: '10 个' },
  { v: 20, label: '20 个' },
]

/** 卡片所属状态页签：已下载完成 → 已订阅，其余 → 订阅中。 */
export function tabOf(card) {
  return card?.downloaded ? TAB_DONE : TAB_ACTIVE
}

const TERMINAL_LABEL = {
  downloaded: '已下载',
  in_library: '已入库',
  active: '正在下载',
}

/** 订阅是否已处于终态（已下载 / 已入库 / 下载处理中），用于拦截新增后的自动检查。 */
function terminalReason(s) {
  if (!s) return ''
  if (s.in_library) return 'in_library'
  if (s.downloaded) return 'downloaded'
  const st = String(s.dl_state || '')
  if (['queued', 'pushing', 'downloading', 'paused'].includes(st)) return 'active'
  return ''
}

function terminalLabel(reason) {
  return TERMINAL_LABEL[String(reason || '')] || '已处理'
}

/** 按订阅列表构造卡片墙数据（一张卡 = 一个番号，可附带多个来源）。 */
function buildCards(list) {
  const map = new Map()
  const pending = []

  for (const s of list) {
    const kw = String(s.keyword || '').trim()
    const subDownloaded = !!s.downloaded
    const isNew = Number(s.new_count || 0) > 0
    const items = (s.items || []).filter((it) => String(it?.number || '').trim())

    if (!items.length) {
      if (kw) {
        // 占位卡默认文案：从未检查 → 待检查；查过有原始命中但无可识别番号 → 有结果；查过无命中 → 0 个种子
        const lastCheck = s.last_check || ''
        const lastHit = Number(s.last_hit || 0)
        const statusText = !lastCheck
          ? '待检查'
          : lastHit > 0
            ? '有结果'
            : '0 个种子'
        pending.push({
          number: kw,
          title: '',
          seeders: 0,
          has_sub: false,
          is_uncensored: false,
          cover: '',
          torrents: 0,
          empty: true,
          isNew: false,
          sources: [kw],
          downloaded: subDownloaded,
          in_library: !!s.in_library,
          last_check: lastCheck,
          hit: lastHit,
          statusText,
        })
      }
      continue
    }

    for (const it of items) {
      const num = String(it.number).trim()
      const prev = map.get(num)
      if (!prev) {
        map.set(num, {
          ...it,
          number: num,
          torrents: 1,
          has_sub: !!it.has_sub,
          is_uncensored: !!it.is_uncensored,
          empty: false,
          sources: [kw],
          downloaded: !!it.downloaded,
          in_library: !!it.in_library,
          isNew,
        })
        continue
      }

      prev.torrents += 1
      prev.has_sub = prev.has_sub || !!it.has_sub
      prev.is_uncensored = prev.is_uncensored || !!it.is_uncensored
      prev.isNew = prev.isNew || isNew
      prev.downloaded = prev.downloaded || !!it.downloaded
      prev.in_library = prev.in_library || !!it.in_library
      if (kw && !prev.sources.includes(kw)) prev.sources.push(kw)
      // 做种多的当主展示（保留已合并的来源与下载状态）
      if (Number(it.seeders || 0) > Number(prev.seeders || 0)) {
        const t = prev.torrents
        const src = prev.sources
        const nw = prev.isNew
        const dl = prev.downloaded || !!it.downloaded
        const inLib = prev.in_library || !!it.in_library
        map.set(num, {
          ...it,
          number: num,
          torrents: t,
          has_sub: prev.has_sub || !!it.has_sub,
          is_uncensored: prev.is_uncensored || !!it.is_uncensored,
          sources: src,
          downloaded: dl,
          in_library: inLib,
          isNew: nw,
          empty: false,
        })
      }
    }
  }

  const ready = [...map.values()]
  const extra = []
  for (const p of pending) {
    const hit = map.get(p.number)
    if (hit) {
      // 同番号已有快照卡：任一来源已下载完成 / 已入库都算已处理
      if (p.downloaded) hit.downloaded = true
      if (p.in_library) hit.in_library = true
    } else {
      extra.push(p)
    }
  }

  ready.sort(
    (a, b) =>
      (b.isNew ? 1 : 0) - (a.isNew ? 1 : 0) ||
      Number(b.seeders || 0) - Number(a.seeders || 0),
  )
  return [...ready, ...extra]
}

export function useSubs() {
  const subs = ref([])
  const status = ref({ conf: {} })
  const categories = ref([])
  const loading = ref(true)
  const loadError = ref('')
  const busy = ref(false)
  const checking = ref(false)
  const checkingIds = ref(new Set())
  const activeTab = ref(TAB_ACTIVE)
  const wallQuery = ref('')

  const enabled = computed(() => !!status.value?.conf?.enabled)
  const autoCount = computed(() => subs.value.filter((s) => !!s.auto_check).length)
  const interval = computed(() => Number(status.value?.conf?.interval || 21600))
  const perRound = computed(() => Number(status.value?.conf?.max_per_round || 5))
  const lastRun = computed(() => status.value?.last_run || '')
  const lastResult = computed(() => status.value?.last_result || {})

  function setWallQuery(v) {
    wallQuery.value = String(v ?? '')
  }

  function clearWallQuery() {
    wallQuery.value = ''
  }

  /** 卡片墙（按当前状态页签筛选，再按墙面搜索关键词过滤）。 */
  const cards = computed(() => {
    const all = buildCards(subs.value)
    const f = activeTab.value
    const base = f === TAB_ALL ? all : all.filter((c) => tabOf(c) === f)
    const q = wallQuery.value.trim().toLowerCase()
    if (!q) return base

    // 来源订阅关键词 → 备注映射，供墙面搜索匹配备注
    const noteByKw = new Map()
    for (const s of subs.value) {
      const kw = String(s.keyword || '').trim()
      if (kw) noteByKw.set(kw, String(s.note || ''))
    }

    return base.filter((c) => {
      if (String(c.number || '').toLowerCase().includes(q)) return true
      if (String(c.title || '').toLowerCase().includes(q)) return true
      const sources = Array.isArray(c.sources) ? c.sources : []
      return sources.some((k) => {
        if (String(k || '').toLowerCase().includes(q)) return true
        return String(noteByKw.get(k) || '').toLowerCase().includes(q)
      })
    })
  })

  /** 当前墙面过滤结果数（仅给界面层读屏播报用，不显示可见统计）。 */
  const wallMatchCount = computed(() => cards.value.length)

  function setCheckingId(id, on) {
    const next = new Set(checkingIds.value)
    if (on) next.add(id)
    else next.delete(id)
    checkingIds.value = next
  }

  /** 新增订阅后的自动检查串行队列，避免并发压站点。 */
  let autoCheckQueue = Promise.resolve()

  /** 执行单条自动检查（不占 busy，只占该订阅的 checking 集合）。 */
  async function runAutoCheck(id, kw) {
    if (!id) return
    setCheckingId(id, true)
    try {
      const r = await api.checkSub(id)
      const total = Number(r?.total || 0)
      const added = Number(r?.new || 0)
      if (r?.skipped) {
        toast(`${kw}：${terminalLabel(r.reason)}，跳过检查`, 'info')
      } else if (total === 0) {
        toast(`${kw}：暂时没找到种子`, 'info')
      } else if (added > 0) {
        toast(`${kw}：找到 ${total} 条种子，${added} 条新资源`, 'ok', 4000)
      } else if (r?.first) {
        toast(`${kw}：找到 ${total} 条种子`, 'info')
      } else {
        toast(`${kw}：找到 ${total} 条种子，没有新的`, 'info')
      }
      await load()
    } catch (e) {
      toast(
        `已订阅 ${kw}，检查失败：${e.message || '未知原因'}；稍后可再检查`,
        'err',
        5000,
      )
    } finally {
      setCheckingId(id, false)
    }
  }

  /** 把新订阅 id 排进自动检查队列，逐个执行。 */
  function enqueueAutoCheck(id, kw) {
    autoCheckQueue = autoCheckQueue.then(() => runAutoCheck(id, kw))
  }

  async function load() {
    if (!subs.value.length) loading.value = true
    loadError.value = ''
    try {
      const [d, st] = await Promise.all([api.listSubs(), api.subsStatus()])
      const list = d?.subs || []
      subs.value = list
      status.value = st || { conf: {} }
      categories.value = []

      // 补封面：有快照的用快照项，没快照的也按番号补
      const all = []
      for (const s of list) {
        const items = (s.items || []).filter((it) => String(it?.number || '').trim())
        if (items.length) all.push(...items)
        else if (s.keyword) all.push({ number: String(s.keyword).trim(), cover: '' })
      }
      queueMissing(all)
    } catch (e) {
      loadError.value = e.message || '读取订阅失败'
    } finally {
      loading.value = false
    }
  }

  /** 保存定时配置（间隔 / 每轮数量 / 总开关走 toggleScheduler）。 */
  async function saveConf(patch) {
    if (busy.value) return false
    busy.value = true
    try {
      await api.saveSubsConf(patch)
      await load()
      return true
    } catch (e) {
      toast(e.message || '保存失败', 'err')
      return false
    } finally {
      busy.value = false
    }
  }

  async function toggleScheduler() {
    if (busy.value) return
    const next = !enabled.value
    const prev = status.value
    // 乐观更新开关，失败回滚
    status.value = {
      ...(status.value || {}),
      conf: { ...(status.value?.conf || {}), enabled: next },
    }
    busy.value = true
    try {
      await api.saveSubsConf({ enabled: next })
      await load()
      toast(next ? '已开启定时检查' : '已关闭定时检查', 'ok')
    } catch (e) {
      status.value = prev
      toast(e.message || '保存失败', 'err')
    } finally {
      busy.value = false
    }
  }

  /** 添加订阅：返回 { ok, existed, sub }；新增成功后排队自动检查一次。 */
  async function add(keyword) {
    const kw = String(keyword || '').trim()
    if (!kw || busy.value) return { ok: false, existed: false, sub: null }
    busy.value = true
    try {
      const r = await api.addSub(kw, '')
      void ensureSubBadges(true)
      const existed = !!r?.existed
      let sub = r?.sub || null
      if (existed) {
        if (!sub) {
          sub =
            subs.value.find(
              (s) => String(s.keyword || '').trim() === kw,
            ) || null
        }
        // 重复添加不弹 toast，由界面层展示行内提示 +「查看订阅」入口
      } else {
        const reason = terminalReason(sub)
        if (reason) {
          toast(`已订阅 ${kw}：${terminalLabel(reason)}，不自动检查`, 'info', 4000)
        } else {
          toast(`已订阅 ${kw}，正在检查…`, 'ok')
        }
      }
      await load()
      if (!existed && sub?.id && !terminalReason(sub)) enqueueAutoCheck(sub.id, kw)
      return { ok: true, existed, sub }
    } catch (e) {
      toast(e.message || '添加失败', 'err')
      return { ok: false, existed: false, sub: null }
    } finally {
      busy.value = false
    }
  }

  async function removeSub(s) {
    if (!s?.id || busy.value) return false
    busy.value = true
    try {
      await api.delSub(s.id)
      void ensureSubBadges(true)
      toast(`已删除 ${s.keyword || ''}`, 'ok')
      await load()
      return true
    } catch (e) {
      toast(e.message || '操作失败', 'err')
      return false
    } finally {
      busy.value = false
    }
  }

  async function toggleAuto(s) {
    if (!s?.id || busy.value) return false
    const prev = s.auto_check
    const next = !prev
    s.auto_check = next ? 1 : 0
    try {
      await api.setSubAuto(s.id, next)
      await load()
      return true
    } catch (e) {
      s.auto_check = prev
      toast(e.message || '操作失败', 'err')
      return false
    }
  }

  async function checkOne(s) {
    if (!s?.id || checking.value) return false
    const kw = String(s.keyword || '')
    checking.value = true
    setCheckingId(s.id, true)
    try {
      // 单条手动检查：显式重检终态订阅（force=true）
      const r = await api.checkSub(s.id, true)
      const total = Number(r?.total || 0)
      const added = Number(r?.new || 0)
      if (r?.skipped) {
        toast(`${kw}：${terminalLabel(r.reason)}，跳过检查`, 'info')
      } else if (added > 0) {
        toast(`${kw}：发现 ${added} 条新资源`, 'ok', 4000)
      } else if (total === 0) {
        toast(`${kw}：没有找到结果`, 'info')
      } else if (r?.first) {
        toast(`${kw}：首次检查，找到 ${total} 条结果`, 'info')
      } else {
        toast(`${kw}：找到 ${total} 条结果，没有新的`, 'info')
      }
      await load()
      return true
    } catch (e) {
      toast(e.message || '检查失败', 'err')
      return false
    } finally {
      setCheckingId(s.id, false)
      checking.value = false
    }
  }

  async function checkAll() {
    if (checking.value) return false
    checking.value = true
    try {
      const r = await api.checkSubs()
      const checked = Number(r?.checked || 0)
      const skipped = Number(r?.skipped || 0)
      if (checked === 0 && r?.reason) {
        toast(String(r.reason), 'info', 4000)
      } else if (checked === 0 && skipped > 0) {
        toast(`没有需要检查的订阅，跳过 ${skipped} 个已处理订阅`, 'info', 4000)
      } else {
        const hit = Number(r?.hit || 0)
        const fresh = Number(r?.new || 0)
        toast(
          `检查了 ${checked} 个，${hit} 个有结果` +
            (fresh ? `，${fresh} 个有新资源` : '') +
            (skipped ? `，跳过 ${skipped} 个已处理订阅` : ''),
          hit ? 'ok' : 'info',
          4000,
        )
      }
      await load()
      return true
    } catch (e) {
      toast(e.message || '检查失败', 'err')
      return false
    } finally {
      checking.value = false
    }
  }

  /** 新命中已读：只清展示角标（new_count），不动快照与 ids 去重基线。 */
  async function markRead(id) {
    if (!id) return false
    const s = subs.value.find((x) => x.id === id)
    if (s && Number(s.new_count || 0) <= 0) return false
    try {
      await api.markSubRead(id)
      if (s) s.new_count = 0
      return true
    } catch (e) {
      return false
    }
  }

  /** 更新单条订阅的备注。 */
  async function updateSub(id, patch) {
    if (!id || busy.value) return false
    const p = { ...(patch || {}) }
    if ('note' in p) p.note = String(p.note ?? '').trim()
    busy.value = true
    try {
      await api.updateSub(id, p)
      if ('note' in p) toast('备注已保存', 'ok')
      await load()
      return true
    } catch (e) {
      toast(e.message || '操作失败', 'err')
      return false
    } finally {
      busy.value = false
    }
  }

  /** 批量操作：auto / delete。 */
  async function batchSubs(ids, action, extra = {}) {
    const idList = (Array.isArray(ids) ? ids : []).filter(Boolean)
    if (!idList.length || busy.value) return false
    busy.value = true
    try {
      const res = await api.batchSubs(idList, action, extra || {})
      const affected = Number(res?.affected || 0)
      const failed = Number(res?.failed || 0)
      if (failed > 0) {
        toast(`已处理 ${affected} 个，${failed} 个失败`, 'err', 4000)
      } else if (action === 'auto') {
        toast(
          extra?.auto
            ? `已开启 ${affected} 个订阅的定时检查`
            : `已关闭 ${affected} 个订阅的定时检查`,
          'ok',
        )
      } else if (action === 'delete') {
        void ensureSubBadges(true)
        toast(`已删除 ${affected} 个订阅`, 'ok')
      }
      await load()
      return true
    } catch (e) {
      toast(e.message || '操作失败', 'err')
      return false
    } finally {
      busy.value = false
    }
  }

  return {
    // 状态
    subs,
    status,
    categories,
    loading,
    loadError,
    busy,
    checking,
    checkingIds,
    activeTab,
    wallQuery,
    wallMatchCount,
    enabled,
    autoCount,
    interval,
    perRound,
    lastRun,
    lastResult,
    cards,
    // 动作
    load,
    setWallQuery,
    clearWallQuery,
    saveConf,
    toggleScheduler,
    add,
    removeSub,
    toggleAuto,
    checkOne,
    checkAll,
    markRead,
    updateSub,
    batchSubs,
    tabOf,
  }
}
