/**
 * API 客户端：fnOS 网关以 /app/checkin 前缀转发，后端中间件会剥掉前缀。
 * 统一响应 {ok:true,data} / {ok:false,error:{code,message}}。
 */
export const APP_PREFIX = '/app/checkin'
export const UI_HEADER = 'X-Checkin-UI'

export function apiUrl(path = '') {
  return APP_PREFIX + '/api' + path
}

export async function api(path, options = {}) {
  const { method = 'GET', body } = options
  const headers = { Accept: 'application/json', [UI_HEADER]: '1' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const token = localStorage.getItem('checkin_auth_token') || ''
  if (token) headers.Authorization = `Bearer ${token}`

  const res = await fetch(apiUrl(path), {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: 'same-origin',
  })
  let payload = null
  try {
    payload = await res.json()
  } catch {
    throw new Error(`服务响应异常（HTTP ${res.status}）`)
  }
  if (!res.ok || payload?.ok === false) {
    throw new Error(payload?.error?.message || `请求失败（HTTP ${res.status}）`)
  }
  return payload.data
}

export const getStatus = () => api('/status')
export const getConfig = () => api('/config')
export const saveRightForum = (data) => api('/config/right_forum', { method: 'POST', body: data })
export const testRightForum = (data = {}) => api('/checkin/test', { method: 'POST', body: data })
export const runRightForum = (data = {}) => api('/checkin/run', { method: 'POST', body: data })
