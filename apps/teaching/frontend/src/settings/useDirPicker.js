// 目录选择器：调用飞牛原生目录选择器（pickUserFile, directory:true），
// 让用户可以浏览并选中任意目录（包括尚未授权给本应用的目录）。
//
// 用法：pickDirectory(title?, current?) -> { ok, path, msg }
//   ok=true  用户选了目录，path 为选中路径
//   ok=false 取消 / 独立浏览器不支持，msg 为提示文案
import TrimApp from '@trimjs/web-app'

/** 独立浏览器 / SDK 不可用时的统一降级文案 */
const FALLBACK_MSG = '请在飞牛客户端内点选目录，或在此手动填写路径'

let _sdk = null
function getSdk() {
  if (!_sdk) _sdk = new TrimApp({ appName: 'teaching' })
  return _sdk
}

/**
 * SDK 初始化完成后宿主通道可能还没发现完。
 * 在飞牛客户端里如果首帧被判成独立网页，主动重连一次宿主再继续。
 */
async function ensureHost(sdk) {
  if (!sdk) return
  if (typeof sdk.ready === 'function') await sdk.ready()
  if (sdk.isStandaloneWeb && typeof sdk.reconnectHost === 'function') {
    try {
      await sdk.reconnectHost()
    } catch (e) {
      console.warn('[dirPicker] 重连飞牛宿主失败：', e)
    }
  }
}

/**
 * 打开系统文件管理器并跳到指定目录。
 * 与 pickDirectory 同一套 SDK 初始化/环境判断；独立浏览器里给明确提示。
 */
export async function openFolder(path) {
  const p = String(path || '').trim()
  if (!p) return { ok: false, path: '', msg: '这条记录没有保存路径' }

  let sdk
  try {
    sdk = getSdk()
    await ensureHost(sdk)
  } catch (e) {
    console.warn('[dirPicker] 初始化飞牛 SDK 失败：', e)
    return { ok: false, path: '', msg: '请在飞牛客户端内打开目录' }
  }

  try {
    let res = await sdk.openFileManager(p)
    // 返回 null 表示没连上宿主；重连一次再试，避免首帧误判成独立网页。
    if (res === null && typeof sdk.reconnectHost === 'function') {
      await sdk.reconnectHost()
      res = await sdk.openFileManager(p)
      if (res === null) throw new Error('没有连接到飞牛宿主')
    }
    return { ok: true, path: p, msg: '' }
  } catch (e) {
    console.warn('[dirPicker] 打开目录失败：', e)
    return { ok: false, path: '', msg: '打开目录失败，请检查路径是否存在' }
  }
}

/**
 * 弹一个飞牛原生目录选择器。
 * @param {string} title 标题
 * @param {string} current 当前已填路径（保留参数兼容，选中以原生选择器结果为准）
 * @returns {Promise<{ok:boolean, path:string, msg:string}>}
 *
 * 注意：本函数不抛异常，任何失败都归一成 { ok:false, msg }，
 * 调用方直接读 r.ok / r.msg 即可。
 */
export async function pickDirectory(title = '选择目录', current = '') {
  let sdk
  try {
    // 构造可能抛（宿主环境缺 SDK 注入），纳入 try 走统一降级
    sdk = getSdk()
    await ensureHost(sdk)
  } catch (e) {
    console.warn('[dirPicker] 初始化飞牛 SDK 失败：', e)
    return { ok: false, path: '', msg: FALLBACK_MSG }
  }

  try {
    let res = await sdk.pickUserFile({
      directory: true,
      title,
      okText: '选择',
    })
    // 返回 null 表示没连上宿主；重连一次再试。
    if (res === null && typeof sdk.reconnectHost === 'function') {
      await sdk.reconnectHost()
      res = await sdk.pickUserFile({
        directory: true,
        title,
        okText: '选择',
      })
    }
    const paths = res?.data || []
    const picked = paths.find((p) => typeof p === 'string' && p.trim())
    if (picked) return { ok: true, path: picked.trim(), msg: '' }
    return { ok: false, path: '', msg: '' } // 用户取消
  } catch (e) {
    console.warn('[dirPicker] 原生选择器调用失败：', e)
    return { ok: false, path: '', msg: '打开目录选择器失败，请手动填写路径' }
  }
}
