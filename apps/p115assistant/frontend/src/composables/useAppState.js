import { ref, nextTick } from 'vue'

export const TITLES = {
  drive: '网盘',
  upload: '上传',
  signin: '签到',
  link: 'STRM',
  records: '日志',
  dup: '查重',
  settings: '设置',
}

export const activeTab = ref('drive')

export async function gotoSettingsUpload() {
  activeTab.value = 'settings'
  await nextTick()
  const grp = document.getElementById('advUploadExt')
  if (grp && grp.scrollIntoView) grp.scrollIntoView({ block: 'start' })
}
