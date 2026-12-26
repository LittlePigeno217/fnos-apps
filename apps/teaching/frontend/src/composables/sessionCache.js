/**
 * 会话清理登记处。
 *
 * api.js 的 clearToken() 不直接 import posterTitle / detailCache（会形成循环依赖），
 * 由这两个模块各自注册清理回调；登出/令牌失效时统一清掉内存缓存，
 * 避免切账号后旧页面数据或旧译文残留。
 */
const handlers = new Set()

export function onSessionCleared(fn) {
  if (typeof fn !== 'function') return () => {}
  handlers.add(fn)
  return () => handlers.delete(fn)
}

export function notifySessionCleared() {
  for (const fn of [...handlers]) {
    try {
      fn()
    } catch {
      /* 单个模块清理异常不影响登出流程 */
    }
  }
}
