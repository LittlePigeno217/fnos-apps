<script setup>
import { reactive, ref, onMounted, watch } from 'vue'

const PREFIX = '/app/avhelper'
const tab = ref('search')
const message = ref('')
const isError = ref(false)
const busy = ref(false)
const searchText = ref('')
const updateInfo = ref(null)

const searchBusy = ref(false)
const searchResults = ref([])
const searchMessages = ref([])
const searched = ref(false)
const pushing = reactive({})

const downloadTasks = ref([])
const tasksBusy = ref(false)
const tasksLoaded = ref(false)

const scrapeForm = reactive({ code: '', title: '', sourcePath: '', downloadImage: false })
const scrapeBusy = ref(false)
const scrapeResult = ref(null)
const scrapeSourcesText = ref('')
const scrapeProxyInput = ref('')

const config = reactive({
  version: 1,
  sites: [],
  btSources: [],
  downloader: { host: '', port: 8080, username: '', hasPassword: false, enabled: false, _password: '', _clearPassword: false },
  mediaRoot: '',
  downloadDir: '',
  archiveDir: '',
  scrape: { enabled: false, sources: [], hasProxy: false },
  rules: { minSeeders: 0, preferChinese: true },
})

function notify(text, error = false) {
  message.value = text
  isError.value = error
}

async function api(path, options = {}) {
  const opts = {
    ...options,
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
  }
  let res
  try {
    res = await fetch(PREFIX + path, opts)
  } catch (e) {
    throw new Error('无法连接后端：' + e.message)
  }
  let body
  try {
    body = await res.json()
  } catch (e) {
    throw new Error('后端返回不是 JSON（HTTP ' + res.status + '）')
  }
  if (!res.ok || body.ok === false) {
    throw new Error(body.error?.message || '请求失败（HTTP ' + res.status + '）')
  }
  return body.data
}

function decorate() {
  config.sites.forEach((s) => {
    s._apiKey = ''
    s._cookie = ''
    s._clearApiKey = false
    s._clearCookie = false
  })
  config.btSources.forEach((b) => { b._new = false })
  config.downloader._password = ''
  config.downloader._clearPassword = false
  config.scrape = config.scrape || { enabled: false, sources: [], hasProxy: false }
  config.scrape.sources = Array.isArray(config.scrape.sources) ? config.scrape.sources : []
  config.scrape.hasProxy = !!config.scrape.hasProxy
  scrapeSourcesText.value = config.scrape.sources.join(',')
  scrapeProxyInput.value = ''
}

function parseSources(text) {
  return String(text || '')
    .split(/[,，\s]+/)
    .map((s) => s.trim().toLowerCase())
    .filter(Boolean)
}

async function loadConfig() {
  try {
    const data = await api('/api/config')
    Object.assign(config, data)
    config.downloader = config.downloader || {}
    decorate()
    notify('配置已加载')
  } catch (e) {
    notify(e.message, true)
  }
}

function addSite() {
  config.sites.push({ id: '', name: '', type: 'mteam', enabled: true, baseUrl: '', hasApiKey: false, hasCookie: false })
  decorate()
}
function removeSite(i) { config.sites.splice(i, 1) }
function addBt() { config.btSources.push({ id: '', name: '', url: '', enabled: true }); decorate() }
function removeBt(i) { config.btSources.splice(i, 1) }

async function saveConfig() {
  busy.value = true
  try {
    const sites = config.sites.map((s) => {
      const out = { id: s.id, name: s.name, type: s.type, enabled: s.enabled, baseUrl: s.baseUrl }
      if (s._apiKey) out.apiKey = s._apiKey
      else if (s._clearApiKey) out.apiKey = ''
      if (s._cookie) out.cookie = s._cookie
      else if (s._clearCookie) out.cookie = ''
      return out
    })
    const downloader = { ...config.downloader }
    if (downloader._password) downloader.password = downloader._password
    else if (downloader._clearPassword) downloader.password = ''
    delete downloader._password
    delete downloader._clearPassword
    const scrape = { enabled: !!config.scrape.enabled, sources: parseSources(scrapeSourcesText.value) }
    if (scrapeProxyInput.value.trim()) scrape.proxy = scrapeProxyInput.value.trim()
    await api('/api/config', {
      method: 'PUT',
      body: JSON.stringify({ ...config, sites, downloader, scrape }),
    })
    await loadConfig()
    notify('配置已保存；敏感信息只保存布尔状态，不回显明文')
  } catch (e) {
    notify(e.message, true)
  } finally {
    busy.value = false
  }
}

async function clearProxy() {
  busy.value = true
  try {
    await api('/api/config', { method: 'PUT', body: JSON.stringify({ scrape: { proxy: '' } }) })
    scrapeProxyInput.value = ''
    await loadConfig()
    notify('代理已清除')
  } catch (e) {
    notify(e.message, true)
  } finally {
    busy.value = false
  }
}

async function testDownloader() {
  busy.value = true
  try {
    const body = {
      host: config.downloader.host,
      port: config.downloader.port,
      username: config.downloader.username,
    }
    if (config.downloader._password) body.password = config.downloader._password
    const data = await api('/api/config/test-downloader', { method: 'POST', body: JSON.stringify(body) })
    notify(data.message || '下载器连接测试完成')
  } catch (e) {
    notify(e.message, true)
  } finally {
    busy.value = false
  }
}

async function checkUpdate() {
  busy.value = true
  try {
    updateInfo.value = await api('/api/update/check')
    notify(updateInfo.value.up_to_date ? '已是最新功能版本' : '发现新版本：v' + updateInfo.value.remote_version)
  } catch (e) {
    notify(e.message, true)
  } finally {
    busy.value = false
  }
}

async function applyUpdate() {
  if (!window.confirm('应用热更后会自动重启，确定继续？')) return
  busy.value = true
  try {
    const data = await api('/api/update/apply', { method: 'POST', body: '{}' })
    notify(data.message || '热更请求已提交', false)
    if (data.restarting) {
      window.setTimeout(() => { notify('应用正在重启，稍后刷新页面即可看到新版本') }, 800)
    }
  } catch (e) {
    notify(e.message, true)
  } finally {
    busy.value = false
  }
}

/* ---------- 搜索 ---------- */

function itemKey(item) {
  return String(item.siteId) + ':' + String(item.torrentId)
}

async function search() {
  const keyword = searchText.value.trim()
  if (!keyword) {
    notify('请输入番号或关键词', true)
    return
  }
  searchBusy.value = true
  try {
    const data = await api('/api/search', {
      method: 'POST',
      body: JSON.stringify({ keyword, page: 1 }),
    })
    searchResults.value = Array.isArray(data?.items) ? data.items : []
    searchMessages.value = Array.isArray(data?.messages) ? data.messages : []
    searched.value = true
    notify(searchResults.value.length ? '搜索完成，共 ' + searchResults.value.length + ' 条结果' : '没有找到匹配的资源，换个关键词试试')
  } catch (e) {
    searched.value = false
    searchResults.value = []
    searchMessages.value = []
    notify(e.message, true)
  } finally {
    searchBusy.value = false
  }
}

async function pushDownload(item) {
  const key = itemKey(item)
  if (pushing[key]) return
  pushing[key] = true
  try {
    const body = { siteId: item.siteId, torrentId: item.torrentId, title: item.title }
    if (config.downloadDir) body.savePath = config.downloadDir
    const data = await api('/api/download/push', { method: 'POST', body: JSON.stringify(body) })
    const title = data?.title || item.title || '资源'
    notify('已推送下载：' + title + (data?.message ? '（' + data.message + '）' : ''))
    tasksLoaded.value = false
  } catch (e) {
    notify(e.message, true)
  } finally {
    pushing[key] = false
  }
}

/* ---------- 下载任务 ---------- */

const STATE_LABELS = {
  downloading: '下载中',
  uploading: '做种中',
  stalledDL: '等待中',
  stalledUP: '做种等待',
  pausedDL: '已暂停',
  pausedUP: '已完成',
  queuedDL: '排队中',
  queuedUP: '排队中',
  checkingDL: '校验中',
  checkingUP: '校验中',
  moving: '移动中',
  error: '错误',
  missingFiles: '文件缺失',
  unknown: '未知',
}

function stateLabel(state) {
  return STATE_LABELS[state] || state || '未知'
}

function progressPercent(task) {
  const p = Number(task.progress)
  if (!Number.isFinite(p)) return 0
  return Math.max(0, Math.min(100, Math.round(p * 1000) / 10))
}

async function loadTasks() {
  tasksBusy.value = true
  try {
    const data = await api('/api/download/tasks')
    downloadTasks.value = Array.isArray(data?.tasks) ? data.tasks : []
    tasksLoaded.value = true
  } catch (e) {
    notify(e.message, true)
  } finally {
    tasksBusy.value = false
  }
}

watch(tab, (next) => {
  if (next === 'download' && !tasksLoaded.value) loadTasks()
})

/* ---------- 刮削 ---------- */

async function runScrape() {
  const code = scrapeForm.code.trim()
  const title = scrapeForm.title.trim()
  const sourcePath = scrapeForm.sourcePath.trim()
  if (!code && !title && !sourcePath) {
    notify('请至少填写番号、标题或源文件路径之一', true)
    return
  }
  const body = { downloadImage: scrapeForm.downloadImage }
  if (code) body.code = code
  if (title) body.title = title
  if (sourcePath) body.sourcePath = sourcePath
  scrapeBusy.value = true
  scrapeResult.value = null
  try {
    const data = await api('/api/scrape/run', { method: 'POST', body: JSON.stringify(body) })
    scrapeResult.value = data || null
    if (data?.metadata?.error) {
      notify('刮削未成功：' + data.metadata.error)
    } else {
      notify('刮削完成' + (data?.archived ? '，已归档' : ''))
    }
  } catch (e) {
    notify(e.message, true)
  } finally {
    scrapeBusy.value = false
  }
}

function archivedText(archived) {
  if (archived == null) return ''
  if (typeof archived === 'string') return archived
  try {
    return JSON.stringify(archived, null, 2)
  } catch (e) {
    return String(archived)
  }
}

/* ---------- 展示辅助 ---------- */

function formatSize(bytes) {
  const n = Number(bytes)
  if (!Number.isFinite(n) || n <= 0) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = n
  let i = 0
  while (value >= 1024 && i < units.length - 1) {
    value /= 1024
    i += 1
  }
  return (i === 0 ? value.toFixed(0) : value.toFixed(value >= 100 ? 0 : 1)) + ' ' + units[i]
}

function prettyJson(value) {
  if (value == null) return ''
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch (e) {
    return String(value)
  }
}

onMounted(loadConfig)
</script>

<template>
  <header class="card">
    <div class="row">
      <div>
        <h1>AVHelper 影片助手</h1>
        <div class="muted">多源检索 · 候选对比 · 推送 qBittorrent · 刮削归档</div>
      </div>
      <span class="badge">功能热更已启用</span>
    </div>
  </header>

  <nav class="tabs">
    <button :class="{ active: tab === 'search' }" @click="tab = 'search'">搜索</button>
    <button :class="{ active: tab === 'download' }" @click="tab = 'download'">下载</button>
    <button :class="{ active: tab === 'settings' }" @click="tab = 'settings'">设置</button>
  </nav>

  <section v-if="tab === 'search'" class="card">
    <h2>资源检索</h2>
    <div class="row">
      <input v-model="searchText" placeholder="输入番号或关键词，例如 ABP-001" :disabled="searchBusy" @keyup.enter="search" />
      <button class="primary" :disabled="searchBusy" @click="search">{{ searchBusy ? '搜索中…' : '搜索' }}</button>
    </div>

    <div v-if="searchMessages.length" class="hint">{{ searchMessages.join('\n') }}</div>

    <div v-if="searched && !searchResults.length" class="empty">没有找到匹配的资源，换个番号或关键词再试试。</div>

    <div v-for="item in searchResults" :key="itemKey(item)" class="item">
      <div class="result-head">
        <span class="tag">{{ item.siteName || item.siteId || '未知站点' }}</span>
        <span v-if="item.discountLabel" class="tag warn">{{ item.discountLabel }}</span>
        <span v-if="item.category" class="tag">{{ item.category }}</span>
      </div>
      <div class="result-title">{{ item.title }}</div>
      <div v-if="item.subtitle" class="muted">{{ item.subtitle }}</div>
      <div class="row stats">
        <span class="stat">大小 {{ formatSize(item.size) }}</span>
        <span class="stat">做种 {{ item.seeders ?? '—' }}</span>
        <span class="stat">下载 {{ item.leechers ?? '—' }}</span>
      </div>
      <div class="row" style="margin-top:10px">
        <button class="primary" :disabled="pushing[itemKey(item)]" @click="pushDownload(item)">
          {{ pushing[itemKey(item)] ? '推送中…' : '推送下载' }}
        </button>
      </div>
    </div>
  </section>

  <section v-else-if="tab === 'download'" class="card">
    <h2>下载任务</h2>
    <div class="row">
      <button :disabled="tasksBusy" @click="loadTasks">{{ tasksBusy ? '刷新中…' : '刷新任务' }}</button>
      <span class="muted">状态来自 qBittorrent，进度与体积为当前快照</span>
    </div>

    <div v-if="tasksLoaded && !downloadTasks.length" class="empty">暂无下载任务。去搜索页推送一个资源试试。</div>

    <div v-for="task in downloadTasks" :key="task.hash" class="item">
      <div class="result-title">{{ task.name || task.hash }}</div>
      <div class="row stats">
        <span class="tag">{{ stateLabel(task.state) }}</span>
        <span class="stat">{{ progressPercent(task) }}%</span>
        <span class="stat">{{ formatSize(task.size) }}</span>
        <span class="stat">已下载 {{ formatSize(task.downloaded) }}</span>
      </div>
      <div class="progress"><span :style="{ width: progressPercent(task) + '%' }"></span></div>
      <div v-if="task.savePath" class="muted mono">保存到 {{ task.savePath }}</div>
    </div>
  </section>

  <section v-else class="card">
    <h2>站点与下载器</h2>

    <h3>PT 站点</h3>
    <div v-for="(s, i) in config.sites" :key="i" class="item">
      <div class="grid">
        <div class="col"><label>名称</label><input v-model="s.name" placeholder="例如 M-Team" /></div>
        <div class="col"><label>类型</label>
          <select v-model="s.type">
            <option value="mteam">M-Team（API Key）</option>
            <option value="rousi">Rousi（Cookie）</option>
          </select>
        </div>
        <div class="col"><label>站点地址</label><input v-model="s.baseUrl" placeholder="https://..." /></div>
        <div class="col"><label>API Key（{{ s.hasApiKey ? '已配置' : '未配置' }}）</label><input v-model="s._apiKey" type="password" placeholder="留空保持不变" /></div>
        <div class="col"><label>Cookie（{{ s.hasCookie ? '已配置' : '未配置' }}）</label><input v-model="s._cookie" type="password" placeholder="留空保持不变" /></div>
      </div>
      <div class="row" style="margin-top:10px">
        <label><input type="checkbox" v-model="s.enabled" style="width:auto;min-height:0" /> 启用</label>
        <label><input type="checkbox" v-model="s._clearApiKey" style="width:auto;min-height:0" /> 清除 API Key</label>
        <label><input type="checkbox" v-model="s._clearCookie" style="width:auto;min-height:0" /> 清除 Cookie</label>
        <button class="danger" @click="removeSite(i)">删除</button>
      </div>
    </div>
    <button @click="addSite">+ 添加站点</button>

    <h3>公开 BT 源</h3>
    <div v-for="(b, i) in config.btSources" :key="i" class="item">
      <div class="grid">
        <div class="col"><label>名称</label><input v-model="b.name" /></div>
        <div class="col"><label>地址</label><input v-model="b.url" placeholder="https://..." /></div>
      </div>
      <div class="row" style="margin-top:10px">
        <label><input type="checkbox" v-model="b.enabled" style="width:auto;min-height:0" /> 启用</label>
        <button class="danger" @click="removeBt(i)">删除</button>
      </div>
    </div>
    <button @click="addBt">+ 添加 BT 源</button>

    <h3>qBittorrent</h3>
    <div class="grid">
      <div class="col"><label>地址</label><input v-model="config.downloader.host" placeholder="NAS 内网 IP" /></div>
      <div class="col"><label>端口</label><input v-model.number="config.downloader.port" type="number" /></div>
      <div class="col"><label>用户名</label><input v-model="config.downloader.username" /></div>
      <div class="col"><label>密码（{{ config.downloader.hasPassword ? '已配置' : '未配置' }}）</label><input v-model="config.downloader._password" type="password" placeholder="留空保持不变" /></div>
    </div>
    <div class="row" style="margin-top:10px">
      <label><input type="checkbox" v-model="config.downloader.enabled" style="width:auto;min-height:0" /> 启用</label>
      <label><input type="checkbox" v-model="config.downloader._clearPassword" style="width:auto;min-height:0" /> 清除密码</label>
      <button @click="testDownloader" :disabled="busy">测试连接</button>
    </div>

    <h3>目录与规则</h3>
    <div class="grid">
      <div class="col"><label>媒体库父目录</label><input v-model="config.mediaRoot" placeholder="/vol1/1000/媒体库" /></div>
      <div class="col"><label>下载目录</label><input v-model="config.downloadDir" placeholder="/vol1/1000/媒体库/小电影" /></div>
      <div class="col"><label>归档目录</label><input v-model="config.archiveDir" placeholder="/vol1/1000/媒体库/小电影归档" /></div>
      <div class="col"><label>最小做种数</label><input v-model.number="config.rules.minSeeders" type="number" /></div>
    </div>
    <div class="row" style="margin-top:10px">
      <label><input type="checkbox" v-model="config.rules.preferChinese" style="width:auto;min-height:0" /> 优先中字</label>
      <label><input type="checkbox" v-model="config.scrape.enabled" style="width:auto;min-height:0" /> 启用元数据刮削</label>
    </div>

    <h3>刮削来源与代理</h3>
    <div class="grid">
      <div class="col">
        <label>来源顺序</label>
        <input v-model="scrapeSourcesText" placeholder="javbus,jav321,javdb（留空用默认顺序）" />
      </div>
      <div class="col">
        <label>代理地址</label>
        <input v-model="scrapeProxyInput" type="password" placeholder="已设置则留空保持不变；填 new 值覆盖；点清除可删除" />
      </div>
    </div>
    <div class="row" style="margin-top:10px">
      <span v-if="config.scrape.hasProxy" class="tag">已设置代理</span>
      <button :disabled="busy" @click="clearProxy">清除代理</button>
    </div>

    <h3>刮削与归档</h3>
    <div class="grid">
      <div class="col"><label>番号</label><input v-model="scrapeForm.code" placeholder="例如 ABP-001" /></div>
      <div class="col"><label>标题</label><input v-model="scrapeForm.title" placeholder="可选，用于辅助识别" /></div>
      <div class="col"><label>源文件路径</label><input v-model="scrapeForm.sourcePath" placeholder="可选，NAS 上待刮削的目录或文件" /></div>
    </div>
    <div class="row" style="margin-top:10px">
      <label><input type="checkbox" v-model="scrapeForm.downloadImage" style="width:auto;min-height:0" /> 同时下载封面</label>
      <button class="primary" :disabled="scrapeBusy" @click="runScrape">{{ scrapeBusy ? '刮削中…' : '刮削并归档' }}</button>
    </div>

    <div v-if="scrapeResult" class="item" style="margin-top:12px">
      <div class="row stats">
        <span class="tag">番号 {{ scrapeResult.code || '—' }}</span>
        <span v-if="scrapeResult.metadata && scrapeResult.metadata.error" class="tag warn">刮削未成功</span>
      </div>
      <div v-if="scrapeResult.metadata && scrapeResult.metadata.error" class="msg warn-msg">{{ scrapeResult.metadata.error }}</div>
      <div v-if="scrapeResult.metadata && !scrapeResult.metadata.error" class="col" style="margin-top:8px">
        <label>元数据</label>
        <pre class="pre">{{ prettyJson(scrapeResult.metadata) }}</pre>
      </div>
      <div class="col" style="margin-top:8px">
        <label>归档路径</label>
        <div v-if="scrapeResult.archived" class="pre">{{ archivedText(scrapeResult.archived) }}</div>
        <div v-else class="muted">未归档（返回 archived 为空）</div>
      </div>
    </div>

    <div class="row" style="margin-top:16px">
      <button class="primary" :disabled="busy" @click="saveConfig">保存配置</button>
      <button :disabled="busy" @click="checkUpdate">检查更新</button>
      <button :disabled="busy" @click="applyUpdate">应用热更并重启</button>
    </div>
    <div v-if="updateInfo" class="msg">当前 v{{ updateInfo.current_version }} / 远端 v{{ updateInfo.remote_version }} · 变更 {{ updateInfo.changed.length }} 个文件</div>
  </section>

  <div v-if="message" class="msg" :class="{ error: isError }">{{ message }}</div>
</template>
