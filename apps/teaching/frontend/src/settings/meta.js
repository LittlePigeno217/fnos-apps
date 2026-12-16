/**
 * 设置分组定义。
 *
 * 层级：我的 → 设置 → [分组] → 具体面板
 *
 * 分组的划分依据是「回答不同的问题」：
 *   下载   —— 怎么挑片、下到哪
 *   数据源 —— 去哪儿找资源
 *   系统   —— 运行状态、通知与维护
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
        label: '下载规则',
        desc: '中字偏好、画质门槛、触发频率',
        icon: 'slider',
      },
      {
        k: 'download',
        label: '下载设置',
        desc: '搜索范围、BT 兜底、投递目标',
        icon: 'download',
      },
      {
        k: 'downloader',
        label: '下载器',
        desc: 'qBittorrent / Transmission 地址与账号',
        icon: 'download',
      },
      {
        k: 'scrape',
        label: '刮削',
        desc: '自动生成 NFO + 封面、归档到媒体库',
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
        desc: 'Cookie / API Key、启用、代理',
        icon: 'server',
      },
      {
        k: 'bt',
        label: 'BT 资源',
        desc: 'Jackett / Prowlarr / 其它',
        icon: 'link',
      },
      {
        k: 'proxy',
        label: '网络代理',
        desc: '需要梯子的站点走这里',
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
        label: 'JavDB 与运行',
        desc: '登录态、代理、缓存',
        icon: 'gear',
      },
      {
        k: 'translate',
        label: '标题翻译',
        desc: '日文片名译成中文（详情页「译成中文」按钮）',
        icon: 'text',
      },
      {
        k: 'cache',
        label: '缓存',
        desc: '占用上限、清理',
        icon: 'slider',
      },
      {
        k: 'about',
        label: '关于',
        desc: '版本、组件状态',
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
  { v: 'off', label: '关闭' },
  { v: 'fallback', label: 'PT 无候选时兜底' },
  { v: 'always', label: '与 PT 同时搜索' },
]

/** 触发方式 */
export const TRIGGER_OPTIONS = [
  { v: 'notify', label: '发现候选后待确认' },
  { v: 'auto', label: '自动下单' },
]
