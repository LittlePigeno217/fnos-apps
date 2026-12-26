<script setup>
/**
 * PT 站点管理 — 本地配置。
 *
 * 契约：
 *   GET    /api/sites/manage        列表（凭证脱敏，只回 has_cookie / *_hint）
 *   POST   /api/sites               新增
 *   PUT    /api/sites/{id}          更新（缺省字段不改，空串显式清空）
 *   DELETE /api/sites/{id}          删除
 *
 * ⚠️ 凭证安全：任何情况下都不把明文 cookie/apikey 拿回前端。
 *    编辑时只显示脱敏提示（TEST...9xyz），用户想改就整个重填。
 *    这样即使前端被 XSS，也拿不到凭证。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { store, toast } from '../store'
import Sheet from '../components/Sheet.vue'
import ConfirmDialog from '../components/ConfirmDialog.vue'

const emit = defineEmits(['back'])
const loading = ref(true)
const sites = ref([])
const keyword = ref('')
const saving = ref(false)

// 编辑弹窗
const showEdit = ref(false)
// 删除确认（居中弹窗，不用浏览器原生 confirm）
const showDel = ref(false)
const delTarget = ref(null)
const deleting = ref(false)
const editing = ref(null)      // null = 新增
const form = ref({})
const showSecret = ref({ cookie: false, apikey: false, token: false })

onMounted(load)

async function load() {
  loading.value = true
  try {
    const d = await api.sitesManage()
    sites.value = d.sites || []
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
  // 内置站点预设与标签由后端站点注册表提供；读不到时沿用本地兜底。
  try {
    const a = await api.siteAdapters()
    if (Array.isArray(a.adapters) && a.adapters.length) {
      builtinSites.value = a.adapters
        .filter((x) => x && x.key && x.domain)
        .map((x) => ({
          key: x.key,
          name: x.name || x.label || x.key,
          domain: x.domain,
          url: x.url || ('https://' + x.domain + '/'),
        }))
    }
    if (Array.isArray(a.supported) && a.supported.length) {
      const next = { ...ADAPTER_LABEL }
      for (const x of a.supported) {
        if (x && x.key && x.label) next[x.key] = x.label
      }
      adapterLabels.value = next
    }
  } catch (e) {
    // 老版本后端没有这个接口时静默退回内置列表
  }
}

const filtered = computed(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return sites.value
  return sites.value.filter(
    (s) =>
      (s.name || '').toLowerCase().includes(kw) ||
      (s.domain || '').toLowerCase().includes(kw),
  )
})

const activeCount = computed(() => sites.value.filter((s) => s.active).length)
const usableCount = computed(
  () => sites.value.filter((s) => s.active && s.adapter).length,
)

const ADAPTER_LABEL = {
  mteam: '馒头 API',
  rousi: 'Rousi API',
  nexusphp: 'NexusPHP',
}

/**
 * 内置站点地址。
 *
 * 新增站点只从这里选：站点名称 / 域名 / 访问地址自动填好并锁定，不能手动改。
 * 地址与后端内置适配器（detect_adapter 的域名白名单）一一对应：
 *   · 馒头（M-Team）网页域 kp.m-team.cc，API 域由后端自动推成 api.m-team.cc
 *   · Rousi 网页域 rousi.pro，接口 https://rousi.pro/api/v1/...
 * 名字沿用订阅规则默认 prefSites 里的写法（"馒头" / "Rousi"），
 * 否则规则里的「优先站点」匹配不上。
 */
const BUILTIN_SITES = [
  { key: 'mteam', name: '馒头', domain: 'kp.m-team.cc', url: 'https://kp.m-team.cc/' },
  { key: 'rousi', name: 'Rousi', domain: 'rousi.pro', url: 'https://rousi.pro/' },
]

// 内置站点列表与适配器标签：先用本地兜底，页面加载后以后端注册表为准，
// 以后新增站点只需在后端登记，这里会自动出现。
const builtinSites = ref(BUILTIN_SITES)
const adapterLabels = ref({ ...ADAPTER_LABEL })

// 新增表单选中的内置站点 key（'' = 还没选）
const presetKey = ref('')
// 列表中已有的站点名（给内置站点卡打「已添加」标）
const addedNames = computed(() => new Set(sites.value.map((s) => s.name)))

/** 凭证状态文案 */
function hasCred(s) {
  return !!(s.has_apikey || s.has_cookie || s.has_token)
}

function credText(s) {
  const parts = []
  if (s.has_apikey) parts.push('API Key')
  if (s.has_cookie) parts.push('Cookie')
  if (s.has_token) parts.push('Token')
  return parts.length ? parts.join(' + ') : '未配置凭证'
}

/**
 * 行点击 —— 用 pointer 事件而不是 click。
 *
 * 为什么不用 @click：
 *   移动端在可滚动容器里，手指轻微移动（哪怕 2-3px）会被浏览器判定为
 *   「滚动意图」，click 就不触发了。用户感觉「点了没反应」。
 *   用 pointerdown/pointerup 自己算位移，超过阈值视为滚动，不触发编辑。
 */
const TAP_MOVE_LIMIT = 10   // px，超过就算滑动
let _tap = null
let _lastTap = null         // 防止 pointerup 与 click 重复触发

function onRowDown(s, e) {
  _tap = { id: s.id, x: e.clientX, y: e.clientY }
}

function onRowUp(s, e) {
  if (!_tap || _tap.id !== s.id) return
  const dx = Math.abs(e.clientX - _tap.x)
  const dy = Math.abs(e.clientY - _tap.y)
  const wasTap = dx <= TAP_MOVE_LIMIT && dy <= TAP_MOVE_LIMIT
  _tap = null
  if (wasTap) {
    // 记一下已处理，避免随后的 click 重复触发
    _lastTap = { id: s.id, t: Date.now() }
    openEdit(s)
  }
}

function onRowCancel() {
  _tap = null
}

/**
 * click 兜底 —— 老版 iOS Safari 对 pointer 事件支持不全。
 * 如果 pointerup 已经处理过（500ms 内同一行），这里就不再重复打开。
 */
function onRowClick(s) {
  if (_lastTap && _lastTap.id === s.id && Date.now() - _lastTap.t < 500) return
  openEdit(s)
}

function openCreate() {
  editing.value = null
  presetKey.value = ''
  form.value = {
    name: '',
    domain: '',
    url: '',
    adapter: '',
    proxy: false,
    timeout: 15,
    active: true,
    pri: 0,
    public: false,
    render: false,
    rss: '',
    filter: '',
    limit_interval: 0,
    limit_count: 0,
    limit_seconds: 0,
    downloader: '',
    note: '',
    cookie: '',
    apikey: '',
    token: '',
  }
  showSecret.value = { cookie: false, apikey: false, token: false }
  showEdit.value = true
}

/** 新增站点时点选内置站点：名称、域名、访问地址自动填好（输入框只读，不能改）。 */
function pickPreset(p) {
  presetKey.value = p.key
  form.value.name = p.name
  form.value.domain = p.domain
  form.value.url = p.url
}

function openEdit(s) {
  editing.value = s
  // 凭证不回填明文，留空表示「不改」
  form.value = {
    name: s.name,
    domain: s.domain,
    url: s.url || '',
    adapter: s.adapter || '',
    proxy: !!s.proxy,
    timeout: s.timeout || 15,
    active: !!s.active,
    pri: s.pri || 0,
    public: !!s.public,
    render: !!s.render,
    proxy_url: s.proxy_url || '',
    rss: s.rss || '',
    filter: s.filter || '',
    limit_interval: s.limit_interval || 0,
    limit_count: s.limit_count || 0,
    limit_seconds: s.limit_seconds || 0,
    downloader: s.downloader || '',
    note: s.note || '',
    cookie: '',
    apikey: '',
    token: '',
  }
  showSecret.value = { cookie: false, apikey: false, token: false }
  showEdit.value = true
}

async function save() {
  const f = form.value
  if (!editing.value && !presetKey.value) return toast('请先选择站点', 'err')
  if (!f.name.trim()) return toast('站点名称不能为空', 'err')
  if (!f.domain.trim()) return toast('域名不能为空', 'err')

  // ---------------------------------------------------------------
  // 只提交**真正生效**的字段。
  // ---------------------------------------------------------------
  // ⚠️ 2026-12-12 用户确认 A 方案：界面已隐藏 9 个「只存不用」的字段
  //    （adapter / pri / public / render / rss / filter / limit_* / downloader），
  //   payload 里也一并去掉，避免把隐藏字段的历史值意外覆盖成空。
  //
  //   注意 upsert_site 的语义：字段**不出现** = 保持原值不动。
  //   所以这里不传它们，数据库里原来的值会原样保留，将来若接上逻辑还能用。
  const payload = {
    name: f.name.trim(),
    domain: f.domain.trim(),
    url: (f.url || '').trim(),
    proxy: f.proxy ? 1 : 0,
    timeout: Number(f.timeout) || 15,
    active: !!f.active,
    note: (f.note || '').trim(),
  }
  // 代理地址只在勾了代理时提交
  if (f.proxy) payload.proxy_url = (f.proxy_url || '').trim()
  for (const k of ['cookie', 'apikey', 'token']) {
    const v = (f[k] || '').trim()
    if (v) payload[k] = v      // 有值才提交
  }

  saving.value = true
  try {
    if (editing.value) {
      await api.siteUpdate(editing.value.id, payload)
      toast('已保存', 'ok')
    } else {
      await api.siteCreate(payload)
      toast('已新增', 'ok')
    }
    showEdit.value = false
    await load()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

/** 点删除 → 打开居中确认框（不直接删） */
function askRemove(s) {
  delTarget.value = s
  showDel.value = true
}

/** 确认删除 */
async function doRemove() {
  const s = delTarget.value
  if (!s) return
  deleting.value = true
  try {
    await api.siteDelete(s.id)
    toast('已删除', 'ok')
    showDel.value = false
    delTarget.value = null
    await load()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    deleting.value = false
  }
}

/** 取消删除 —— 不触发任何编辑行为 */
function cancelRemove() {
  showDel.value = false
  delTarget.value = null
}

async function toggleActive(s) {
  try {
    await api.siteUpdate(s.id, { active: !s.active })
    await load()
  } catch (e) {
    toast(e.message, 'err')
  }
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <div class="sec-title" data-anchor="sites">PT 站点</div>

      <div class="stat-bar">
        <span>共 {{ sites.length }} 个站点</span>
        <span class="stat-on">{{ activeCount }} 启用 · {{ usableCount }} 可用</span>
      </div>

      <div class="toolbar">
        <input v-model="keyword" class="search" placeholder="搜索站点名或域名" />
        <button class="btn btn-primary add-btn" @click="openCreate">+ 新增站点</button>
      </div>

      <div v-if="!filtered.length" class="empty empty-compact">
        <p class="empty-desc">{{ sites.length ? '没有匹配的站点，换个关键词试试' : '还没有站点，添加一个就能开始搜索。' }}</p>
        <button v-if="!sites.length" class="btn btn-ghost" @click="openCreate">+ 新增站点</button>
      </div>

      <div v-else class="card">
        <div
          v-for="s in filtered"
          :key="s.id"
          class="site-row"
          :class="{ 'is-off': !s.active }"
          role="button"
          tabindex="0"
          @pointerdown="onRowDown(s, $event)"
          @pointerup="onRowUp(s, $event)"
          @pointercancel="onRowCancel"
          @click="onRowClick(s)"
          @keydown.enter="openEdit(s)"
        >
          <!-- 状态点：绿色启用 / 灰色停用 -->
          <span class="dot" :class="s.active ? 'dot-on' : 'dot-off'"></span>

          <div class="site-main">
            <div class="site-line">
              <span class="site-name">{{ s.name }}</span>
              <!--
                adapter 标签 = 后端 detect_adapter() 按域名自动推断的结果，
                不是用户配置项（编辑表单里已不提供选择）。
                显示出来方便判断这个站会被哪套逻辑解析。
              -->
              <span v-if="s.adapter" class="site-tag" :title="'按域名自动识别为 ' + (adapterLabels[s.adapter] || s.adapter)">
                {{ adapterLabels[s.adapter] || s.adapter }}
              </span>
              <span v-if="s.proxy" class="site-tag tag-dim">代理</span>
            </div>
            <div class="site-sub">
              <span class="site-domain">{{ s.domain }}</span>
              <span class="sep">·</span>
              <span :class="hasCred(s) ? 'cred-ok' : 'cred-no'">{{ credText(s) }}</span>
            </div>
          </div>

          <div class="site-actions">
            <button
              class="mini-btn"
              :class="s.active ? 'is-on' : 'is-off'"
              @pointerdown.stop
              @pointerup.stop
              @click.stop="toggleActive(s)"
            >
              {{ s.active ? '停用' : '启用' }}
            </button>
            <button
              class="mini-btn is-danger"
              @pointerdown.stop
              @pointerup.stop
              @click.stop="askRemove(s)"
            >
              删除
            </button>
          </div>
        </div>
      </div>

      <div class="note">
        凭证加密存储，只显示是否已配置；点一行可编辑，凭证留空表示不改。
      </div>
    </template>

    <!-- 编辑弹窗 -->
    <Sheet
      :model-value="showEdit"
      :title="editing ? '编辑站点' : '新增站点'"
      @update:model-value="showEdit = $event"
    >
      <div class="form">
        <!-- ===== 基本信息 ===== -->
        <div class="sec-title fgroup">基本信息</div>

        <!-- 新增：只能从内置站点地址里选，选中后名称/域名/访问地址自动填好并锁定 -->
        <template v-if="!editing">
          <div class="field">
            <span class="field-label">选择站点 <i class="req">*</i></span>
            <div class="site-pick" role="radiogroup" aria-label="内置站点">
              <button
                v-for="p in builtinSites"
                :key="p.key"
                type="button"
                class="site-pick-btn"
                :class="{ on: presetKey === p.key }"
                role="radio"
                :aria-checked="presetKey === p.key"
                @click="pickPreset(p)"
              >
                <span class="site-pick-name">{{ p.name }}</span>
                <span class="site-pick-domain">{{ p.domain }}</span>
                <span v-if="addedNames.has(p.name)" class="site-pick-tag">已添加</span>
              </button>
            </div>
            <span class="hint">只能选内置地址，名称和地址自动填好。</span>
          </div>

          <label class="field">
            <span class="field-label">站点名称</span>
            <input :value="form.name" class="input input-locked" readonly placeholder="先选上面的站点" />
          </label>

          <label class="field">
            <span class="field-label">域名</span>
            <input :value="form.domain" class="input input-locked" readonly placeholder="先选上面的站点" />
          </label>

          <label class="field">
            <span class="field-label">访问地址</span>
            <input :value="form.url" class="input input-locked" readonly placeholder="先选上面的站点" />
          </label>
        </template>

        <template v-else>
          <label class="field">
            <span class="field-label">站点名称 <i class="req">*</i></span>
            <input v-model="form.name" class="input" placeholder="给自己看的站名，如：馒头" />
          </label>

          <label class="field">
            <span class="field-label">域名</span>
            <input v-model="form.domain" class="input" placeholder="m-team.cc" />
            <span class="hint">只填域名，不带 https:// 和路径</span>
          </label>

          <label class="field">
            <span class="field-label">访问地址</span>
            <input v-model="form.url" class="input" placeholder="https://kp.m-team.cc/" />
            <span class="hint">填完整地址；留空就用 https://域名</span>
          </label>
        </template>

        <!--
          ⚠️ 2026-12-12 用户确认「A 方案」：删掉配了不生效的字段。
          逐字段审计结果（backend 全仓 grep，排除 db/conn.py 定义处）：

            真正生效：name domain url proxy proxy_url timeout is_active
                      cookie apikey token ua note
            只存不用：adapter pri public render rss filter
                      limit_interval limit_count limit_seconds downloader

          「只存不用」的意思：写进 sites 表、再原样回给前端显示，
          但搜索/浏览流程一次都没读过。

            adapter   → 后端用 detect_adapter() 按域名自动推断，
                        用户在界面上选什么都没用，留着只会让人以为选错了
            pri       → 没有任何排序代码读它
            public    → 无代码引用
            render    → 无代码引用（本服务不用浏览器渲染抓站）
            rss       → 无 RSS 轮询机制
            filter    → 无过滤执行器
            limit_*   → 无限流执行器（限流靠后端内置的固定间隔）
            downloader→ 下载器按默认账号走，没有按站点分流

          这些字段是早期遗留的，当前版本没有对应机制。
          按用户要求隐藏掉，不再误导。表单里仍保留字段值（不删数据），
          只是不再展示、不再提交 —— 万一以后接上逻辑，历史配置还在。
        -->

        <!-- ===== 凭证 ===== -->
        <div class="sec-title fgroup">凭证</div>

        <label class="field">
          <span class="field-label">API Key</span>
          <div class="secret-wrap">
            <input
              v-model="form.apikey"
              class="input"
              :type="showSecret.apikey ? 'text' : 'password'"
              :placeholder="editing?.has_apikey ? '已配置，留空表示不改' : '未配置'"
            />
            <button class="eye" @click="showSecret.apikey = !showSecret.apikey">
              {{ showSecret.apikey ? '隐藏' : '显示' }}
            </button>
          </div>
          <span class="hint">馒头这类 API 站用这个</span>
        </label>

        <label class="field">
          <span class="field-label">Cookie</span>
          <div class="secret-wrap">
            <input
              v-model="form.cookie"
              class="input"
              :type="showSecret.cookie ? 'text' : 'password'"
              :placeholder="editing?.has_cookie ? '已配置，留空不改' : '未配置'"
            />
            <button class="eye" @click="showSecret.cookie = !showSecret.cookie">
              {{ showSecret.cookie ? '隐藏' : '显示' }}
            </button>
          </div>
          <span class="hint">NexusPHP 这类要登录的站用这个</span>
        </label>

        <label class="field">
          <span class="field-label">Token</span>
          <input
            v-model="form.token"
            class="input"
            :type="showSecret.token ? 'text' : 'password'"
            :placeholder="editing?.has_token ? '已配置，留空不改' : '未配置'"
          />
        </label>

        <label class="field">
          <span class="field-label">浏览器标识（UA）</span>
          <input v-model="form.ua" class="input" placeholder="留空用默认值" />
        </label>

        <!-- ===== 访问设置 ===== -->
        <div class="sec-title fgroup">访问设置</div>

        <div class="switches">
          <!--
            只保留真正生效的两个开关：启用、走代理。
            「公开站（无需登录）」「需要浏览器渲染（JS 站点）」已删除 ——
            后端无对应逻辑，勾了也不影响任何行为。
          -->
          <label class="switch-row">
            <input v-model="form.active" type="checkbox" class="sw" />
            <span>启用这个站</span>
          </label>
          <label class="switch-row">
            <input v-model="form.proxy" type="checkbox" class="sw" />
            <span>这个站走代理</span>
          </label>
          <div v-if="form.proxy" class="field field-nested">
            <label class="field-label">这个站的代理地址</label>
            <input
              v-model="form.proxy_url"
              class="inp"
              type="text"
              placeholder="http://192.168.1.100:7890"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">
              留空用全局代理；只有这个站走另一条线时才填。
            </span>
          </div>
        </div>

        <!-- 超时：唯一生效的数值项。「优先级」已删（无排序代码读它） -->
        <label class="field">
          <span class="field-label">超时（秒）</span>
          <input v-model.number="form.timeout" class="input" type="number" min="5" max="120" />
          <span class="hint">单次请求最多等多久，默认 15 秒</span>
        </label>

        <!-- ===== 备注 ===== -->
        <label class="field">
          <span class="field-label">备注</span>
          <input v-model="form.note" class="input" placeholder="给自己看的说明（会显示在广场的站点提示里）" />
        </label>
      </div>

      <div class="sheet-actions">
        <button class="btn btn-ghost" @click="showEdit = false">取消</button>
        <button class="btn btn-primary" :disabled="saving" @click="save">
          <span v-if="saving" class="spinner spinner-sm" />
          {{ saving ? '保存中…' : '保存设置' }}
        </button>
      </div>
    </Sheet>

    <!-- 删除确认（居中） -->
    <ConfirmDialog
      :model-value="showDel"
      title="删除站点"
      :message="delTarget ? `确定删除「${delTarget.name}」？` : ''"
      detail="删除后该站点配置将从本机移除，此操作不可撤销。"
      confirm-text="删除"
      danger
      :loading="deleting"
      @update:model-value="showDel = $event"
      @confirm="doRemove"
      @cancel="cancelRemove"
    />
  </div>
</template>

<style scoped>
.panel {
  padding: 4px 0 24px;
}

.stat-bar {
  display: flex;
  justify-content: space-between;
  padding: 0 2px 10px;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.stat-on {
  color: var(--ok);
  font-weight: 600;
}

.toolbar {
  display: flex;
  gap: 8px;
  margin-bottom: 10px;
}
/* 对齐全局 .input：44px、6px 圆角、发丝边、聚焦金边 + 提亮底 */
.search {
  flex: 1;
  min-width: 0;
  min-height: var(--touch-min);
  padding: 0 13px;
  border-radius: var(--r-m);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-subhead);
  border: 1px solid var(--bd);
  box-sizing: border-box;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.search:focus {
  border-color: var(--verd);
  background: var(--bg-3);
  outline: none;
}
.add-btn {
  flex: none;
}

.card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}

.site-row {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: var(--row-h);
  padding: 10px 14px;
  border-bottom: 1px solid var(--bd);
  box-sizing: border-box;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  touch-action: pan-y;
  transition: background var(--t-fast) var(--ease), opacity var(--t-fast) var(--ease);
}
.site-row:last-child {
  border-bottom: none;
}
.site-row:active {
  background: var(--bg-3);
}
.site-row.is-off {
  opacity: 0.55;
}

/* 状态点：与设置总览 / 刮削状态同一套 7px + 光晕 */
.dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  margin-top: 1px;
}
.dot-on {
  background: var(--ok);
  box-shadow: 0 0 0 3px var(--ok-dim);
}
.dot-off {
  background: var(--tx-4);
  box-shadow: 0 0 0 3px var(--bg-3);
}

.site-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.site-line {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  flex-wrap: wrap;
}

.site-name {
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-1);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 100%;
}

/* 站点标签：与全局 .badge 同构（r-s / 11px / 600） */
.site-tag {
  flex: none;
  font-size: var(--fs-caption2);
  font-weight: 600;
  color: var(--verd);
  background: var(--ac-dim);
  padding: 1px 6px;
  border-radius: var(--r-s);
  white-space: nowrap;
}
.site-tag.tag-dim {
  color: var(--tx-3);
  background: var(--bg-3);
}

.site-sub {
  display: flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  min-width: 0;
}
.site-domain {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.sep {
  flex: none;
  color: var(--tx-4);
  opacity: 0.5;
}
.cred-ok {
  flex: none;
  color: var(--ok);
}
.cred-no {
  flex: none;
  color: var(--lamp);
}

.site-actions {
  display: flex;
  gap: 6px;
  flex: none;
}

.mini-btn {
  position: relative;
  min-width: 46px;
  min-height: var(--touch-secondary);
  padding: 0 10px;
  border-radius: var(--r-s);
  font-size: var(--fs-caption1);
  font-weight: 500;
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-2);
  white-space: nowrap;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease);
}
.mini-btn:active {
  background: var(--bg-3);
}
.mini-btn.is-on {
  color: var(--ok);
  border-color: var(--ok-line);
}
.mini-btn.is-off {
  color: var(--tx-4);
}
.mini-btn.is-danger {
  color: var(--err);
  border-color: var(--err-line);
}

.note {
  margin-top: 10px;
  padding: 0 2px;
  font-size: var(--fs-caption1);
  line-height: 1.55;
  color: var(--tx-4);
}
.note b {
  color: var(--tx-2);
}

/* 新增站点：内置站点地址选择卡 */
.site-pick {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}
.site-pick-name,
.site-pick-domain {
  overflow-wrap: anywhere;
}
@media (max-width: 480px) {
  .site-pick {
    grid-template-columns: minmax(0, 1fr);
  }
  .site-row {
    flex-wrap: wrap;
    gap: 8px 10px;
    padding: 10px 12px;
  }
  .site-main {
    flex: 1 1 160px;
  }
  .site-name,
  .site-domain {
    white-space: normal;
    overflow-wrap: anywhere;
  }
  .site-sub {
    flex-wrap: wrap;
  }
  .site-actions {
    margin-left: auto;
  }
}
.site-pick-btn {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 2px;
  min-height: var(--touch-min);
  padding: 10px 12px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: var(--bg-1);
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.site-pick-btn.on {
  border-color: var(--ac-line);
  background: var(--ac-dim);
}
.site-pick-name {
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
}
.site-pick-domain {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.site-pick-tag {
  position: absolute;
  top: 6px;
  right: 8px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.input-locked {
  background: var(--bg-1);
  color: var(--tx-3);
}

/* 弹窗表单 */
.form {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.field-nested {
  padding: 10px 12px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-1);
}
.field-label {
  font-size: var(--fs-footnote);
  font-weight: 500;
  color: var(--tx-2);
}
.req {
  color: var(--err);
  font-style: normal;
}
.field-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.45;
}
.hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.4;
}

/* 分组标题：复用全局 .sec-title 的金条/发丝线几何，仅保留弹窗内间距 */
.fgroup {
  margin-top: 8px;
  padding: 6px 0 2px;
}
.fgroup:first-child {
  margin-top: 0;
  padding-top: 0;
}

/* 折叠区 */
/* ---------- 已删除的样式（2026-12-12 A 方案） ----------
 * .adv     折叠面板 —— 限流设置 / 其他两组已移除，无引用
 * .row3    三列行   —— 限流三个输入框已移除，无引用
 * .row2    两列行   —— 优先级已移除，超时改成独占一行，无引用
 * 保留在注释里说明来历，避免以后有人照着旧代码又加回来。
 */
.input,
.inp {
  width: 100%;
  padding: 0 11px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-caption1);
  box-sizing: border-box;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.input:focus,
.inp:focus {
  outline: none;
  border-color: var(--verd);
  background: var(--bg-3);
}

.secret-wrap {
  display: flex;
  gap: 6px;
}
.secret-wrap .input {
  flex: 1;
  min-width: 0;
}
.eye {
  flex: none;
  padding: 0 12px;
  min-height: var(--touch-min);
  border-radius: var(--r-m);
  border: 1px solid var(--bd-2);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
}

.switches {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 4px;
}
/* 开关行：文字在左、全局 .sw 在右（row-reverse 把 DOM 里的 input 放到右侧） */
.switch-row {
  display: flex;
  flex-direction: row-reverse;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  min-height: var(--row-h);
  padding: 10px 14px;
  box-sizing: border-box;
  font-size: var(--fs-footnote);
  color: var(--tx-1);
  cursor: pointer;
}

.sheet-actions {
  display: flex;
  gap: 10px;
  margin-top: 18px;
}
.sheet-actions .btn {
  flex: 1;
  min-height: var(--touch-min);
}

/* 触屏：紧凑视觉 + 伪元素扩命中区，不撑肥列表行 */
@media (pointer: coarse) {
  .mini-btn::after {
    content: "";
    position: absolute;
    inset: -6px;
  }
}
</style>
