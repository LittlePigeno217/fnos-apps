/**
 * 海报角标统一计算（发现 / 广场 / 演员 / 搜索 / 订阅 / 下载 六页共用）。
 *
 * 约定：
 *   · 左上角标顺序固定：清晰度（4K/1080P/720P）→ 中字 → 无码 → AI → 版本数（N 版）
 *   · 右上促销标：折扣字段（FREE / 折扣）优先，其次条目标记的 NEW
 *   · 字段有就显示、没有就不占位，所有页面只通过这里产出 badgeItems / promo，
 *     再交给 PosterCard 的 :badge-items / :promo props 渲染。
 */

const RES_CLASS = {
  '4K': 'badge-res-4k',
  '1080P': 'badge-res-1080',
  '720P': 'badge-res-720',
}

function asObject(v) {
  return v && typeof v === 'object' ? v : {}
}

/** 清晰度角标：4K / 1080P / 720P，字段为空或未知则不出 */
export function resLabel(item) {
  const best = asObject(item?.best)
  const bestParsed = asObject(best.parsed)
  const t0 = Array.isArray(item?.torrents) ? asObject(item.torrents[0]) : {}
  const t0Parsed = asObject(t0.parsed)
  const parsed = asObject(item?.parsed)
  const raw = [
    best.resolution,
    bestParsed.resolution,
    t0.resolution,
    t0Parsed.resolution,
    parsed.resolution,
    item?.resolution,
  ].find((v) => String(v || '').trim())
  const r = String(raw || '').trim().toLowerCase()
  if (!r) return ''
  if (r === '4k' || r === '2160p' || r === 'uhd') return '4K'
  if (r === '1080p' || r === '1080') return '1080P'
  if (r === '720p' || r === '720') return '720P'
  return ''
}

/**
 * 左上角标列表。
 * options.status：下载页等页面已有的状态徽标 { text, tone }，放在最前面。
 */
export function posterBadgeItems(item, options = {}) {
  const out = []

  if (options.status?.text) {
    out.push({
      text: options.status.text,
      cls: ['card-state', options.status.tone || ''].filter(Boolean).join(' '),
    })
  }

  const best = asObject(item?.best)
  const bestParsed = asObject(best.parsed)
  const t0 = Array.isArray(item?.torrents) ? asObject(item.torrents[0]) : {}
  const t0Parsed = asObject(t0.parsed)
  const parsed = asObject(item?.parsed)

  const res = resLabel(item)
  if (res) out.push({ text: res, cls: `badge-res ${RES_CLASS[res]}` })

  const hasSub = !!(
    item?.cnsub ||
    item?.has_cnsub ||
    item?.has_sub ||
    best.has_sub ||
    bestParsed.has_sub ||
    t0.has_sub ||
    t0Parsed.has_sub
  )
  if (hasSub) out.push({ text: '中字', cls: 'badge-cnsub' })

  const isUncensored = !!(
    item?.is_uncensored ||
    best.is_uncensored ||
    bestParsed.is_uncensored ||
    t0.is_uncensored ||
    t0Parsed.is_uncensored
  )
  if (isUncensored) out.push({ text: '无码', cls: 'badge-uncensored' })

  const crack = String(item?.crack || '').trim()
  const isAi = !!(
    item?.is_ai ||
    best.is_ai ||
    bestParsed.is_ai ||
    parsed.is_ai ||
    t0.is_ai ||
    t0Parsed.is_ai
  )
  if (crack || isAi) out.push({ text: crack || 'AI', cls: 'badge-crack' })

  const count = Number(
    item?.torrent_count ?? (Array.isArray(item?.torrents) ? item.torrents.length : 0),
  )
  if (count > 1) out.push({ text: `${count} 版`, cls: 'badge-count' })

  return out
}

/** 右上角标：促销（FREE / 折扣）优先，没有促销字段时保留 NEW 标记 */
export function posterPromo(item) {
  const best = asObject(item?.best)
  const t0 = Array.isArray(item?.torrents) ? asObject(item.torrents[0]) : {}
  const t0Parsed = asObject(t0.parsed)
  const label = String(
    item?.discount_label ||
      best.discount_label ||
      t0.discount_label ||
      t0Parsed.discount_label ||
      '',
  ).trim()
  if (label) {
    return { text: label, cls: label.toUpperCase() === 'FREE' ? 'is-free' : 'is-cut' }
  }
  if (item?.new_magnets || item?.isNew || item?.is_new) {
    return { text: 'NEW', cls: 'is-new' }
  }
  return null
}
