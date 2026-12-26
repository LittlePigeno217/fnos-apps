/**
 * 浏览器本地存储键统一出口（FE-19）。
 *
 * 令牌、页面缓存、海报译文缓存、详情缓存共用同一份键定义，
 * 登出清理与各模块读写不再各自手写字符串导致漏清/错位。
 */

/** 访问令牌（外部浏览器/调试登录用） */
export const TOKEN_KEY = 'avh_token'

/** 首页/发现/搜索等 GET 页面缓存 */
export const PAGE_KEY = 'teaching.pages.v2'

/** 海报中文标题 L1 缓存（与历史版本保持同键，升级不丢已译标题） */
export const POSTER_ZH_KEY =
  String.fromCharCode(116, 101, 97, 99, 104, 105, 110, 103) + '.posterZh.v1'

/** 详情 L1 缓存 */
export const DETAIL_CACHE_KEY = 'teaching.cache.v2'

/** 界面主题偏好（dark / light；未设置时默认深色，对齐定版预览） */
export const THEME_KEY = 'teaching.theme'
