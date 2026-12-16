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
    // 先等 SDK 就绪再读 isStandaloneWeb：首次点击时同步读可能还没初始化，会误判环境
    if (typeof sdk?.ready === 'function') await sdk.ready()
  } catch (e) {
    console.warn('[dirPicker] 初始化飞牛 SDK 失败：', e)
    return { ok: false, path: '', msg: FALLBACK_MSG }
  }

  // 独立浏览器（非飞牛客户端）没有原生选择器通道，降级提示手动填写。
  if (sdk?.isStandaloneWeb) {
    return { ok: false, path: '', msg: FALLBACK_MSG }
  }

  try {
    const res = await sdk.pickUserFile({
      directory: true,
      title,
      okText: '选择',
    })
    const paths = res?.data || []
    const picked = paths.find((p) => typeof p === 'string' && p.trim())
    if (picked) return { ok: true, path: picked.trim(), msg: '' }
    return { ok: false, path: '', msg: '' } // 用户取消
  } catch (e) {
    console.warn('[dirPicker] 原生选择器调用失败：', e)
    return { ok: false, path: '', msg: '打开目录选择器失败，请手动填写路径' }
  }
}
