import { reactive } from 'vue'
import { api } from '../api'
import { applyCounts } from './useUpload'

export const capsule = reactive({
  hidden: true,
  watchText: '',
  watchHidden: true,
  uploadText: '',
  uploadHidden: true,
  riskText: '',
  riskHidden: true,
})

export async function updateStatusCapsule() {
  const [w, u] = await Promise.all([
    api.watcherStatus().catch(() => null),
    api.uploadStatus().catch(() => null),
  ])
  let segs = 0
  const wr = !!(w && w.success && w.data && w.data.running)
  capsule.watchText = wr ? '● 监听中' : ''
  capsule.watchHidden = !wr
  if (wr) segs++
  const ud = u && u.success ? u.data : null
  const act = ud ? Number(ud.active) || 0 : 0
  const pend = ud ? Number(ud.pending) || 0 : 0
  capsule.uploadText = act + pend > 0 ? `⇧ 上传 ${act}${pend > 0 ? `+${pend}` : ''}` : ''
  capsule.uploadHidden = act + pend === 0
  if (act + pend > 0) segs++
  applyCounts(act, pend)
  const rk = (ud && ud.risk) || (w && w.success && w.data && w.data.risk) || null
  if (rk && rk.limited) {
    const min = Math.ceil((rk.remaining_ms || 0) / 60000)
    capsule.riskText = `🛡 风控暂停 ${min}分`
    capsule.riskHidden = false
    segs++
  } else {
    capsule.riskText = ''
    capsule.riskHidden = true
  }
  capsule.hidden = segs === 0
}
