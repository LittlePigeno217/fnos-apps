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
