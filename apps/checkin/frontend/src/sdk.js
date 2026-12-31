/** fnOS micro_app SDK 接入：宿主主题同步 + 运行环境识别。 */
import TrimApp from '@trimjs/web-app'

let sdk = null
let themeUnsubscribe = null

export function initSdk() {
  try {
    sdk = new TrimApp({ appName: 'checkin' })
    if (typeof sdk.ready === 'function') {
      sdk.ready().then(() => {
        if (sdk.isStandaloneWeb && typeof sdk.reconnectHost === 'function') {
          sdk.reconnectHost().catch(() => {})
        }
      }).catch(() => {})
    }
    // 仅在飞牛宿主 WebView 内订阅系统主题；独立网页不订阅。
    if (sdk.isWeb === true && sdk.isStandaloneWeb === false && typeof sdk.$on === 'function') {
      themeUnsubscribe = sdk.$on('os/theme', (theme) => {
        if (theme && typeof theme === 'object') {
          document.documentElement.dataset.theme = theme.mode || theme.theme || 'dark'
        }
      })
    }
  } catch (e) {
    console.warn('[checkin] 初始化飞牛 SDK 失败', e)
  }
  return sdk
}

export function getSdk() {
  return sdk
}

export function disposeSdk() {
  if (typeof themeUnsubscribe === 'function') themeUnsubscribe()
  themeUnsubscribe = null
}
