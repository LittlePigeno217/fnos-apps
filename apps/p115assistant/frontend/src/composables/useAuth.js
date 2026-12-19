import { ref, computed } from 'vue'
import { api, call } from '../api'
import { clientTypeName, clientTypeHint } from '../utils/format'
import { confirmAction, showNotice } from './useDialog'
import { showToast } from './useToast'

export const statusData = ref(null)
export const lastAuthStatus = ref(null)
export const qrAuthExpired = ref(false)

let refreshDriveHandler = null
export function setRefreshDriveHandler(fn) {
  refreshDriveHandler = fn
}

export function authStateOf(d) {
  if (!d || typeof d !== 'object' || typeof d.authenticated !== 'boolean') return 'unknown'
  if (d.authenticated === false || d.auth_mode === 'none') return 'abnormal'
  if (d.authenticated === true && (d.auth_mode === 'open' || d.auth_mode === 'cookie')) return 'normal'
  return 'unknown'
}

export const showQrBtn = computed(() => qrAuthExpired.value || authStateOf(lastAuthStatus.value) === 'abnormal')

export function setAuth(text, on) {
  lastAuthStatus.value = on ? { authenticated: true, auth_mode: 'cookie' } : { authenticated: false }
  qrAuthExpired.value = false
  statusData.value = on
    ? { authenticated: true, user_id: String(text || '').replace(/^已登录（用户 |）$/g, '') }
    : null
}

export const account = computed(() => {
  const d = statusData.value
  if (!d || !d.authenticated) {
    return {
      avatar: '?',
      name: '未登录',
      fullName: '未登录',
      label: '未登录',
      sub: '115 网盘助手 · 点登录',
      btnTitle: '账号 · 未登录',
      ctName: '',
      ctLine: '',
      ctHint: '',
      loginMode: '',
    }
  }
  const uid = d.user_id || ''
  const fullName = uid ? '用户 ' + uid : '已登录'
  const rawCt = String(d.client_type || d.login_client_type || '').trim()
  const ctName = clientTypeName(rawCt)
  const hint = ctName ? clientTypeHint(ctName, rawCt) : ''
  const mode = d.auth_mode === 'open' ? '令牌登录' : d.auth_mode === 'cookie' ? '扫码登录' : '已登录'
  return {
    avatar: uid ? uid.slice(0, 2) : '115',
    name: fullName,
    fullName,
    label: fullName,
    sub: '115 网盘助手 · ' + mode,
    btnTitle: '账号 · ' + fullName + (ctName ? ' · ' + ctName : ''),
    ctName,
    ctLine: ctName ? '登录客户端：' + ctName : '',
    ctHint: hint,
    loginMode: mode,
  }
})

export async function loadStatus() {
  const s = await api.status()
  if (s.success && s.data) {
    lastAuthStatus.value = s.data
    statusData.value = s.data
  } else {
    lastAuthStatus.value = null
    statusData.value = null
  }
}

export async function acctLogout() {
  const ok = await confirmAction({
    title: '退出登录',
    desc:
      '将清除本应用保存的 115 登录信息（1 个账号）。\n' +
      '退出后上传、STRM 生成、取链都会暂停，直到重新登录。\n' +
      '能恢复：重新扫码登录即可，网盘文件与本地文件都不受影响。',
    okText: '退出登录',
  })
  if (!ok) return
  const r = await call('logout', 'POST', {})
  await showNotice(
    r.message || (r.success ? '已退出登录' : '退出失败'),
    r.success ? '已退出登录' : '退出登录失败'
  )
  qrAuthExpired.value = false
  lastAuthStatus.value = { authenticated: false }
  statusData.value = null
  if (refreshDriveHandler) refreshDriveHandler()
}
