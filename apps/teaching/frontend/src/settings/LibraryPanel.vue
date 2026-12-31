<script setup>
/**
 * 媒体库关联设置。
 *
 * 配置 Emby / 飞牛影视 / 网盘媒体库，供列表海报与详情页显示入库状态。
 * API Key 只写不读：保存后后端只回 configured 布尔值，输入框留空表示不改。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import { useDirty } from './useDirty'
import { pickDirectory } from './useDirPicker'
import { invalidateLibraryBadges } from '../composables/useLibraryBadges'

const loading = ref(true)
const saving = ref(false)
const testing = ref(false)
const testResult = ref(null)

const PROVIDER_OPTIONS = [
  { k: 'emby', label: 'Emby', hint: '通过 Emby API 查询条目与主图' },
  { k: 'folder', label: '网盘媒体库', hint: '只读扫描归档目录与自定义媒体目录' },
  { k: 'fnos', label: '飞牛影视', hint: '先探测本机影视接口，探测不到则回退目录扫描' },
]

const form = ref({
  enabled: true,
  providers: ['emby', 'folder'],
  emby_url: '',
  emby_api_key: '',
  emby_user_id: '',
  folders: [],
  media_roots: [],
  refresh_minutes: 30,
  use_emby_poster: true,
})

const keyConfigured = ref(false)
const clearKey = ref(false)
const folderInput = ref('')

const { dirty, markSaved } = useDirty(() => ({
  ...form.value,
  _clear: clearKey.value,
}))

const keyPlaceholder = computed(() =>
  keyConfigured.value && !clearKey.value ? '已保存，留空不变' : '填写 Emby API Key',
)

function applyConf(c) {
  form.value = {
    enabled: c.enabled !== false,
    providers: Array.isArray(c.providers) && c.providers.length ? [...c.providers] : ['emby', 'folder'],
    emby_url: c.emby_url || '',
    emby_api_key: '',
    emby_user_id: c.emby_user_id || '',
    folders: Array.isArray(c.folders) ? [...c.folders] : [],
    media_roots: Array.isArray(c.media_roots) ? [...c.media_roots] : [],
    refresh_minutes: Number(c.refresh_minutes || 30),
    use_emby_poster: c.use_emby_poster !== false,
  }
  keyConfigured.value = !!(c.emby_api_key_configured || c.configured)
  clearKey.value = false
}

async function load() {
  loading.value = true
  try {
    const d = await api.libraryConfig()
    applyConf(d?.conf || d || {})
    markSaved()
  } catch (e) {
    toast(e.message || '读取媒体库配置失败', 'err')
  } finally {
    loading.value = false
  }
}

onMounted(load)

function toggleProvider(k) {
  const list = form.value.providers || []
  if (list.includes(k)) {
    form.value.providers = list.filter((x) => x !== k)
  } else {
    form.value.providers = [...list, k]
  }
}

function addFolder() {
  const p = folderInput.value.trim()
  if (!p) return
  if (!form.value.folders.includes(p)) form.value.folders = [...form.value.folders, p]
  folderInput.value = ''
}

function removeFolder(path) {
  form.value.folders = form.value.folders.filter((x) => x !== path)
}

const mediaRootInput = ref('')

function addMediaRoot() {
  const p = mediaRootInput.value.trim()
  if (!p) return
  if (!form.value.media_roots.includes(p)) form.value.media_roots = [...form.value.media_roots, p]
  mediaRootInput.value = ''
}

function removeMediaRoot(path) {
  form.value.media_roots = form.value.media_roots.filter((x) => x !== path)
}

async function browseFolder() {
  const r = await pickDirectory('选择媒体目录')
  if (r.ok) {
    if (!form.value.folders.includes(r.path)) {
      form.value.folders = [...form.value.folders, r.path]
    }
  } else if (r.msg) {
    toast(r.msg, 'err')
  }
}

function clearSavedKey() {
  clearKey.value = true
  form.value.emby_api_key = ''
}

function undoClearKey() {
  clearKey.value = false
}

async function testConnection() {
  if (testing.value) return
  testing.value = true
  testResult.value = null
  const provider = form.value.providers.includes('emby')
    ? 'emby'
    : form.value.providers[0] || 'folder'
  try {
    const d = await api.libraryTest(provider)
    testResult.value = { ok: true, text: d?.message || '连接成功' }
  } catch (e) {
    testResult.value = { ok: false, text: e.message || '连接失败' }
  } finally {
    testing.value = false
  }
}

async function save() {
  saving.value = true
  try {
    const payload = { ...form.value }
    if (clearKey.value) payload.emby_api_key = '__CLEAR__'
    const d = await api.saveLibraryConfig(payload)
    applyConf(d?.conf || {})
    // 配置改了（开关 / 媒体库来源 / 封面选项），清掉模块级配置与入库状态缓存，
    // 各页海报徽标自动重新拉取
    invalidateLibraryBadges()
    toast('已保存', 'ok')
    markSaved()
  } catch (e) {
    toast(e.message || '保存失败', 'err')
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row">
      <span class="spinner"></span>
      <span>读取配置…</span>
    </div>

    <template v-else>
      <section class="sec">
        <div class="sec-title" data-anchor="library">媒体库关联</div>
        <div class="card">
          <label class="switch-row">
            <input v-model="form.enabled" type="checkbox" class="sw" />
            <span class="switch-text">
              <span class="switch-label">启用入库标记</span>
              <span class="switch-hint">
                在列表海报和详情页右上角显示入库状态。
              </span>
            </span>
          </label>

          <div class="field">
            <label class="field-label">媒体库来源</label>
            <div class="check-list">
              <label v-for="p in PROVIDER_OPTIONS" :key="p.k" class="check-row">
                <input
                  type="checkbox"
                  class="sw"
                  :checked="form.providers.includes(p.k)"
                  @change="toggleProvider(p.k)"
                />
                <span class="check-text">
                  <span>{{ p.label }}</span>
                  <span class="check-hint">{{ p.hint }}</span>
                </span>
              </label>
            </div>
          </div>

          <div class="field">
            <label class="field-label">刷新间隔（分钟）</label>
            <input
              v-model.number="form.refresh_minutes"
              class="inp inp-narrow"
              type="number"
              min="1"
              max="1440"
            />
            <span class="field-hint">
              过期后后台刷新，默认 30 分钟。
            </span>
          </div>

          <label class="switch-row">
            <input v-model="form.use_emby_poster" type="checkbox" class="sw" />
            <span class="switch-text">
              <span class="switch-label">Emby 主图兜底</span>
              <span class="switch-hint">
                详情页封面为空时，用 Emby 主图补上。
              </span>
            </span>
          </label>
        </div>
      </section>

      <section class="sec">
        <div class="sec-title" data-anchor="library-emby">Emby</div>
        <div class="card">
          <div class="field">
            <label class="field-label">Emby 地址</label>
            <input
              v-model="form.emby_url"
              class="inp"
              type="text"
              placeholder="http://192.168.1.10:8096"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">只填地址不带路径；主图由后端代理。</span>
          </div>

          <div class="field">
            <label class="field-label">API Key</label>
            <input
              v-model="form.emby_api_key"
              class="inp"
              type="password"
              autocomplete="new-password"
              :placeholder="keyPlaceholder"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <div class="key-row" v-if="keyConfigured || clearKey">
              <span v-if="clearKey" class="key-note">保存后将清除已存的 Key</span>
              <span v-else class="key-note">已保存，留空表示不修改</span>
              <button
                v-if="!clearKey"
                type="button"
                class="link-btn"
                @click="clearSavedKey"
              >清除</button>
              <button
                v-else
                type="button"
                class="link-btn"
                @click="undoClearKey"
              >撤销</button>
            </div>
            <span class="field-hint">加密保存在后端，不回传前端。</span>
          </div>

          <div class="field">
            <label class="field-label">UserId（可选）</label>
            <input
              v-model="form.emby_user_id"
              class="inp"
              type="text"
              placeholder="留空使用 API Key 默认身份"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
          </div>

          <div class="btn-row">
            <button
              class="btn btn-secondary"
              type="button"
              :disabled="testing"
              @click="testConnection"
            >{{ testing ? '测试中' : '测试连接' }}</button>
          </div>
          <div
            v-if="testResult"
            class="run-result"
            :class="testResult.ok ? 'is-ok' : 'is-err'"
            role="status"
          >
            {{ testResult.text }}
          </div>
        </div>
      </section>

      <section class="sec">
        <div class="sec-title" data-anchor="library-dirs">媒体目录</div>
        <div class="card">
          <div class="field">
            <label class="field-label">扫描目录（只读）</label>
            <div class="dir-add">
              <input
                v-model="folderInput"
                class="inp"
                style="flex: 1 1 auto; min-width: 0"
                type="text"
                placeholder="/媒体库/小电影归档"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
                @keydown.enter.prevent="addFolder"
              />
              <button type="button" class="dir-browse" @click="browseFolder">浏览</button>
              <button type="button" class="dir-browse" @click="addFolder">添加</button>
            </div>
            <span class="field-hint">
              也会自动扫描归档目录；只读不改，不移动文件。
            </span>
          </div>

          <ul v-if="form.folders.length" class="dir-list">
            <li v-for="f in form.folders" :key="f" class="dir-item">
              <span class="dir-path" :title="f">{{ f }}</span>
              <button
                type="button"
                class="dir-del"
                :aria-label="`移除目录 ${f}`"
                @click="removeFolder(f)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
                </svg>
              </button>
            </li>
          </ul>
        </div>

        <div class="card">
          <div class="field">
            <label class="field-label">网盘媒体库根（入库口径）</label>
            <div class="dir-add">
              <input
                v-model="mediaRootInput"
                class="inp"
                style="flex: 1 1 auto; min-width: 0"
                type="text"
                placeholder="/vol1/1000/媒体库/Strm"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
                @keydown.enter.prevent="addMediaRoot"
              />
              <button type="button" class="dir-browse" @click="addMediaRoot">添加</button>
            </div>
            <span class="field-hint">
              填了它，海报的「已入库」只认这些目录下的媒体（网盘 Strm 根）；本地盘残留不再算入库。留空保持旧口径。
            </span>
          </div>

          <ul v-if="form.media_roots.length" class="dir-list">
            <li v-for="mr in form.media_roots" :key="mr" class="dir-item">
              <span class="dir-path" :title="mr">{{ mr }}</span>
              <button
                type="button"
                class="dir-del"
                :aria-label="`移除网盘媒体库根 ${mr}`"
                @click="removeMediaRoot(mr)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
                </svg>
              </button>
            </li>
          </ul>
        </div>
      </section>

      <div v-sticky-fallback class="save-bar" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn btn-primary btn-block" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '保存设置' }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.panel {
  padding: 4px 0 24px;
}

.sec {
  margin-bottom: 16px;
}
.card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.field-label {
  font-size: var(--fs-footnote);
  font-weight: 500;
  color: var(--tx-2);
}
.field-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.45;
}

/* 开关行：文字在左、全局 .sw 在右（row-reverse 把 DOM 里的 input 放到右侧） */
.switch-row {
  display: flex;
  flex-direction: row-reverse;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  min-height: var(--row-h);
  padding: 4px 0;
  cursor: pointer;
}
.switch-text {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.switch-label {
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-1);
}
.switch-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.45;
}

.check-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.check-row {
  display: flex;
  flex-direction: row-reverse;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  min-height: var(--row-h);
  padding: 4px 0;
  cursor: pointer;
}
.check-text {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
  font-size: var(--fs-footnote);
  color: var(--tx-1);
}
.check-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}

/* 对齐全局 .input：44px、6px 圆角、发丝边、聚焦金边 + 提亮底 */
.inp {
  width: 100%;
  min-height: var(--touch-min);
  padding: 0 13px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-subhead);
  box-sizing: border-box;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.inp:focus {
  outline: none;
  border-color: var(--verd);
  background: var(--bg-3);
}
.inp-narrow {
  max-width: 140px;
}

.key-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.key-note {
  flex: 1;
}
.link-btn {
  position: relative;
  min-height: var(--touch-secondary);
  padding: 0 4px;
  border: 0;
  background: transparent;
  color: var(--tx-3);
  font-size: var(--fs-caption1);
  font-weight: 500;
  cursor: pointer;
}
.link-btn:hover {
  color: var(--tx-1);
}

.btn-row {
  display: flex;
  gap: 10px;
  margin-top: 2px;
}
.btn-row .btn {
  flex: 1;
}
.run-result {
  padding: 10px 12px;
  border-radius: var(--r-s);
  font-size: var(--fs-caption1);
  line-height: 1.5;
  word-break: break-word;
}
.run-result.is-ok {
  background: var(--bg-3);
  border-left: 2px solid var(--ok);
  color: var(--tx-1);
}
.run-result.is-err {
  background: var(--err-dim);
  border-left: 2px solid var(--err);
  color: var(--tx-2);
}

.dir-add {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}
/* 浏览/添加按钮：与全局 .dir-browse 同尺寸，底色提亮一档与输入框区分 */
.dir-browse {
  flex: none;
  min-height: var(--touch-min);
  padding: 0 14px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-3);
  color: var(--tx-1);
  font-size: var(--fs-footnote);
  font-weight: 500;
  cursor: pointer;
}
.dir-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.dir-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 8px 6px 12px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-1);
}
.dir-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  color: var(--tx-2);
}
.dir-del {
  position: relative;
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  min-height: 30px;
  padding: 0;
  border: 0;
  border-radius: var(--r-s);
  background: transparent;
  color: var(--tx-4);
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease);
}
.dir-del svg {
  width: 14px;
  height: 14px;
}
.dir-del:hover,
.dir-del:focus-visible {
  background: var(--err-dim);
  color: var(--err);
}

.save-bar {
  /* sticky/渐变由全局 [data-savebar] + .dirty-dock 统一控制（有改动才悬浮） */
}

.loading-row {
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 8px;
  padding: 48px 0;
  color: var(--tx-3);
}

@media (pointer: coarse) {
  .dir-browse {
    min-height: var(--touch-min);
  }
  /* 紧凑视觉 + 伪元素扩命中区，不撑大行高 */
  .link-btn::after,
  .dir-del::after {
    content: "";
    position: absolute;
    inset: -8px;
  }
}
</style>
