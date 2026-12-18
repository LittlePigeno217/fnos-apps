/**
 * 设置分组定义。
 *
 * 层级：设置 → 具体面板（分组名只作归类，卡片直接铺在设置页）
 *
 * 分组回答不同的问题：
 *   下载   —— 怎么挑片、下到哪、下完怎么处理
 *   数据源 —— 去哪儿找资源
 *   系统   —— 运行状态与维护
 *
 * ⚠️ 2026-12-08：原「媒体库」分组已整个移除
 * ------------------------------------------------------------
 * 用户明确要求去掉媒体库设置（不需要这部分代码）。
 * 该组原有两项：「媒体服务器」（已删）和「通知推送」。
 * 「通知推送」是独立功能（下载完成推送到 Telegram 等），与媒体库无关，
 * 所以移到「系统」组保留 —— 否则会剩下一个只有一项的分组，很怪。
 *
 * 契约来源：原插件 `components/settings/panels.ts` + 7 个 Panel.vue（2026-12-04）。
 */

export const GROUPS = [
  {
    slug: 'g-download',
    title: '下载',
    items: [
      {
        k: 'rule',
        label: '订阅规则',
        icon: 'slider',
      },
      {
        k: 'downloader',
        label: '下载配置',
        icon: 'download',
      },
      {
        k: 'scrape',
        label: '刮削设置',
        icon: 'film',
      },
    ],
  },
  {
    slug: 'g-source',
    title: '数据源',
    items: [
      {
        k: 'sites',
        label: 'PT 站点',
        icon: 'server',
      },
      {
        k: 'bt',
        label: 'BT 资源',
        icon: 'link',
      },
      {
        k: 'proxy',
        label: '代理设置',
        icon: 'link',
      },
    ],
  },
  {
    slug: 'g-system',
    title: '系统',
    items: [
      {
        k: 'general',
        label: '运行状态',
        icon: 'gear',
      },
      {
        k: 'translate',
        label: '标题翻译',
        icon: 'text',
      },
      {
        k: 'cache',
        label: '缓存管理',
        icon: 'slider',
      },
      {
        k: 'log',
        label: '运行日志',
        icon: 'info',
      },
      {
        k: 'about',
        label: '关于应用',
        icon: 'info',
      },
    ],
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
    rules: ['FREE & SEED', 'FREE', 'ANY'],
    hint: '免费且做种多的排最前，其次是其它免费种子。',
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
