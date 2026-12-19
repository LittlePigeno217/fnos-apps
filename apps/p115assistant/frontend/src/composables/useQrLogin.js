import { reactive } from 'vue'
import QRCode from 'qrcode'
import { api } from '../api'
import { setAuth } from './useAuth'
import { refreshDrive } from './useDrive'

export const qrLogin = reactive({
  visible: false,
  clientType: 'alipaymini',
  canvasVisible: false,
  loadingVisible: true,
  loadingText: '获取二维码…',
  errText: '',
  hint: '',
})

let canvasEl = null
let qrPolling = false
let qrTimer = null

export function setQrCanvas(el) {
  canvasEl = el
}

function showQrErr(msg) {
  qrLogin.errText = msg
}

function hideQrErr() {
  qrLogin.errText = ''
}

async function renderQrCanvas(content) {
  if (!content) {
    qrLogin.loadingVisible = false
    showQrErr('二维码内容为空')
    return
  }
  if (!canvasEl) {
    qrLogin.loadingVisible = false
    showQrErr('二维码渲染失败：画布未就绪')
    return
  }
  try {
    const width = Math.min(240, Math.max(180, Number(canvasEl.width) || 240))
    await QRCode.toCanvas(canvasEl, content, { width, margin: 1, errorCorrectionLevel: 'M' })
    qrLogin.canvasVisible = true
    qrLogin.loadingVisible = false
    hideQrErr()
  } catch (e) {
    console.error('QR 渲染失败:', e)
    qrLogin.loadingVisible = false
    showQrErr('二维码渲染失败：' + (e.message || e))
  }
}

export function openQr() {
  qrLogin.visible = true
  hideQrErr()
  qrLogin.canvasVisible = false
  qrLogin.loadingVisible = true
  qrLogin.loadingText = '获取二维码…'
  qrLogin.hint = '请选择登录方式'
  qrPolling = false
  if (qrTimer) {
    clearTimeout(qrTimer)
    qrTimer = null
  }
  fetchQr()
}

export function closeQr() {
  qrPolling = false
  if (qrTimer) {
    clearTimeout(qrTimer)
    qrTimer = null
  }
  qrLogin.visible = false
}

export function selectQrMethod(ct) {
  qrLogin.clientType = ct
  fetchQr()
}

export async function fetchQr() {
  qrLogin.loadingVisible = true
  qrLogin.loadingText = '获取二维码…'
  qrLogin.canvasVisible = false
  hideQrErr()
  if (qrTimer) {
    clearTimeout(qrTimer)
    qrTimer = null
  }
  let lastErr = ''
  for (let retry = 0; retry < 2; retry++) {
    if (retry > 0) await new Promise((r) => setTimeout(r, 1500))
    const r = await api.qrcode(qrLogin.clientType)
    if (r.success && r.data && r.data.content) {
      qrLogin.hint = '请使用对应的 115 客户端扫描二维码'
      renderQrCanvas(r.data.content)
      qrPolling = true
      pollLogin(3000)
      return
    }
    lastErr = r.message || '获取二维码失败'
  }
  qrLogin.loadingVisible = false
  showQrErr(lastErr)
}

async function pollLogin(ms) {
  if (!qrPolling) return
  try {
    const r = await api.checkLogin()
    const st = r && r.success && r.data ? r.data.status : null
    if (st === 2) {
      qrPolling = false
      if (qrTimer) {
        clearTimeout(qrTimer)
        qrTimer = null
      }
      qrLogin.visible = false
      setAuth('已登录', true)
      refreshDrive()
      return
    }
    if (st === -2) {
      qrPolling = false
      showQrErr('二维码已过期，请点刷新二维码')
      return
    }
    if (st === 1) {
      qrLogin.hint = '已扫码，请在手机上确认…'
    } else if (st === 0) {
      qrLogin.hint = '等待扫码…'
    } else if (r && !r.success) {
      qrLogin.hint = '正在检查登录状态…'
    }
  } catch (e) {}
  if (qrPolling && ms) qrTimer = setTimeout(() => pollLogin(ms), ms)
}
