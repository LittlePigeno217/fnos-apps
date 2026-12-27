/**
 * 设置页 9 个分区定义（设置页单页全列，顶部吸顶筛选栏只做跳转定位）。
 * 分区标题统一名词短语；入口行标签统一「XX设置」句式，详细编辑走原面板。
 */
export const GROUPS = [
  {
    key: 'appearance',
    slug: 'g-appearance',
    title: '外观主题',
    items: [],
  },
  {
    key: 'downloader',
    slug: 'g-downloader',
    title: '下载器',
    items: [
      {
        k: 'downloader',
        summary: 'downloader',
        label: '下载器与保存位置设置',
        icon: 'download',
      },
    ],
  },
  {
    key: 'rules',
    slug: 'g-rules',
    title: '订阅规则',
    items: [
      {
        k: 'rules',
        summary: 'rules',
        label: '订阅规则明细设置',
        icon: 'list',
      },
    ],
  },
  {
    key: 'scrape',
    slug: 'g-scrape',
    title: '刮削',
    items: [
      {
        k: 'scrape',
        label: '刮削与命名设置',
        icon: 'film',
      },
    ],
  },
  {
    key: 'translate',
    slug: 'g-translate',
    title: '翻译',
    items: [
      {
        k: 'translate',
        label: '翻译来源与密钥',
        icon: 'language',
      },
    ],
  },
  {
    key: 'library',
    slug: 'g-library',
    title: '媒体库',
    items: [
      {
        k: 'library',
        label: '媒体库来源设置',
        icon: 'library',
      },
    ],
  },
  {
    key: 'sites',
    slug: 'g-sites',
    title: 'PT 站点',
    items: [
      {
        k: 'sites',
        label: 'PT 站点与代理',
        icon: 'server',
      },
    ],
  },
  {
    key: 'javdb',
    slug: 'g-javdb',
    title: 'JavDB 与缓存',
    items: [
      {
        k: 'system',
        label: 'JavDB 与缓存维护',
        icon: 'gear',
      },
    ],
  },
  {
    key: 'update',
    slug: 'g-update',
    title: '功能热更',
    items: [],
  },
]

/** 分辨率选项（与原插件 RulePanel 一致） */
export const RES_OPTIONS = [
  { v: '1080p', label: '1080p 优先' },
  { v: '2160p', label: '4K 优先' },
  { v: 'only4k', label: '仅 4K' },
]

/** BT 源检索时机 */
export const BT_MODE_OPTIONS = [
  { v: 'off', label: '不搜 BT' },
  { v: 'fallback', label: 'PT 没找到再搜' },
  { v: 'always', label: '和 PT 一起搜' },
]

/** 触发方式 */
export const TRIGGER_OPTIONS = [
  { v: 'notify', label: '等我确认' },
  { v: 'auto', label: '直接下载' },
]

/**
 * AV 订阅优先级规则（与后端 core/rule_defaults.py 的 RULE_PRESETS 保持一致）。
 * 一行一条，越靠上越优先；& 同时满足，! 排除。
 */
export const RULE_TOKENS = ['FREE', 'CNSUB', 'UNCENSORED', 'AI', 'PT', '1080P', '4K', 'SEED', 'ANY']

/** 卡片式点选用的人话标签 */
export const TOKEN_LABELS = {
  FREE: '免费',
  CNSUB: '中字',
  UNCENSORED: '无码',
  AI: 'AI 破解',
  PT: 'PT 站',
  '1080P': '1080p',
  '4K': '4K',
  SEED: '做种多',
  ANY: '其余都保留',
}

export const RULE_PRESETS = [
  {
    id: 'free',
    label: '免费优先',
    rules: ['FREE & SEED', 'FREE'],
    hint: '免费且做种多的排最前，其次是其它免费种子；没有免费种就不自动下载，等下次检查。手动点资源推送不受影响。',
  },
  {
    id: '1080p',
    label: '1080p 优先',
    rules: ['FREE & SEED & 1080P', 'FREE & 1080P', 'FREE', '1080P & CNSUB', '1080P', 'ANY'],
    hint: '免费且做种多的 1080p 优先，其次是其它免费种子。',
  },
  {
    id: 'av',
    label: '无码 / AI 优先',
    rules: ['FREE & SEED & UNCENSORED', 'FREE & SEED & AI', 'FREE & UNCENSORED', 'FREE & AI', 'FREE', 'UNCENSORED', 'AI', 'ANY'],
    hint: '免费且做种多的无码或破解版优先，其次是其它免费种子。',
  },
]

/** 前端同口径校验：返回错误数组，空数组表示合法。 */
export function validateRuleLines(lines) {
  const errors = []
  if (!Array.isArray(lines)) return [{ message: '规则必须是数组' }]
  const list = lines.filter((l) => String(l).trim() !== '')
  if (list.length > 30) errors.push({ message: '规则最多 30 行' })
  list.forEach((line, idx) => {
    const text = String(line).trim()
    if (!text) return
    if (text.length > 200) {
      errors.push({ message: `第 ${idx + 1} 行：太长了（最多 200 字）` })
      return
    }
    const parts = text.split('&').map((p) => p.trim())
    if (parts.length > 12) {
      errors.push({ message: `第 ${idx + 1} 行：一行最多 12 个条件` })
      return
    }
    const toks = []
    for (const part of parts) {
      if (!part) {
        errors.push({ message: `第 ${idx + 1} 行：& 前后不能有空条件` })
        continue
      }
      const neg = part.startsWith('!')
      const raw = neg ? part.slice(1).trim() : part
      const up = raw.toUpperCase()
      const tok = RULE_TOKENS.includes(up) ? up : ''
      if (!tok) {
        errors.push({
          message: `第 ${idx + 1} 行：不认识「${raw}」，可用：${RULE_TOKENS.join(' / ')}`,
        })
        continue
      }
      toks.push(neg ? `!${tok}` : tok)
    }
    const pos = toks.filter((t) => !t.startsWith('!'))
    const negSet = toks.filter((t) => t.startsWith('!')).map((t) => t.slice(1))
    if (toks.includes('!ANY')) errors.push({ message: `第 ${idx + 1} 行：!ANY 不允许` })
    if (toks.length > 1 && pos.includes('ANY')) {
      errors.push({ message: `第 ${idx + 1} 行：ANY 只能单独写一行` })
    }
    if (new Set(pos).size !== pos.length) {
      errors.push({ message: `第 ${idx + 1} 行：同一行重复写了条件` })
    }
    for (const t of pos) {
      if (negSet.includes(t)) {
        errors.push({ message: `第 ${idx + 1} 行：同一行里既有 ${t} 又有 !${t}` })
      }
    }
    if (pos.includes('1080P') && pos.includes('4K')) {
      errors.push({ message: `第 ${idx + 1} 行：1080P 和 4K 不能同时选` })
    }
  })
  return errors
}
