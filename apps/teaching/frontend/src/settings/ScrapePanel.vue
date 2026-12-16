<script setup>
/**
 * 刮削 — 下载完成的影片自动生成 Emby/Kodi 的 NFO + 封面，并归档。
 *
 * ⚠️ 2026-12-09 新增（移植自 seaside111/jav-search 的刮削能力）
 * ------------------------------------------------------------
 * 干什么：
 *   监听下载器（qB）→ 任务完成 → 按 content_path 定位视频 → 识别番号
 *   → 多源刮削（javbus/javdb/avsox/avmoo）→ 翻译标题简介
 *   → 生成 NFO + poster.jpg + fanart.jpg → 归档到 归档目录/YYYYMM/番号/
 *
 * 为什么分两段（先测试再开总开关）：
 *   刮削要打十几个境外站点，源可用性受网络/代理影响很大。
 *   让用户先「测试一个番号」确认能刮到，再开总开关，
 *   避免开了之后整批失败还找不到原因。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import { useDirty } from './useDirty'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import { confirmDialog } from '../components/confirm'
import { pickDirectory } from './useDirPicker'

const loading = ref(true)
const saving = ref(false)
const running = ref(false)
const testing = ref(false)
const testNum = ref('')
const testResult = ref(null)
/** 「移动」模式的二次确认弹窗 */
const confirmMove = ref(false)

const form = ref({
  enabled: false,
  archive: false,
  archive_mode: 'hardlink',
  download_dir: '',
  archive_dir: '',
  sidecar_dir: '',
  interval: 60,
  folder_naming: 'code_title',
  folder_title_zh: true,
  folder_actor_mode: 'first',
  translate: true,
  sources: [],
  proxy: '',
  javdb_fs_url: '',
  fc2_fs_url: '',
  fs_use_proxy: true,
  missav_enabled: false,
  missav_base: '',
  keep_on_fail: true,
})

const status = ref({ enabled: false, running: false, done: 0, failed: 0, pending: 0, last_run: {} })
const recent = ref([])

/** 可选刮削源（顺序即优先级） */
const ALL_SOURCES = [
  { k: 'javbus', label: 'JavBus', hint: '主力源，稳定' },
  { k: 'javdb', label: 'JavDB', hint: '需 FlareSolverr 过盾' },
  { k: 'avsox', label: 'AVSOX', hint: '无码/流出' },
  { k: 'avmoo', label: 'AVMOO', hint: '有码补充' },
  { k: 'fc2', label: 'FC2', hint: 'FC2-PPV 专用，需 FlareSolverr' },
  { k: 'dmm', label: 'DMM/FANZA', hint: '官方源' },
]

const NAMING_OPTIONS = [
  { v: 'code', label: '仅番号', eg: 'SSIS-334' },
  { v: 'code_title', label: '番号 + 片名', eg: 'SSIS-334 中文片名' },
  { v: 'code_actor', label: '番号 + 演员', eg: 'SSIS-334 演员名' },
  { v: 'code_title_actor', label: '番号 + 片名 + 演员', eg: 'SSIS-334 片名 演员' },
  { v: 'actor', label: '仅演员（按演员分组）', eg: '演员名' },
]

/**
 * 归档落盘方式。
 *
 * ⚠️ 为什么默认 hardlink：
 * qB 做种依赖下载目录里那个文件还在。move 会把文件挪走 → 种子立刻报
 * 「文件丢失」→ 做种中断 → 分享率掉。硬链接让同一份数据同时出现在
 * 两个目录，零额外空间，做种完全不受影响。
 */
const ARCHIVE_MODES = [
  {
    v: 'hardlink',
    label: '硬链接（推荐）',
    hint: '不占额外空间，qB 可继续做种。仅同一块盘可用',
    danger: false,
  },
  {
    v: 'copy',
    label: '复制',
    hint: '占 2 份空间，qB 可继续做种。跨盘时自动用这个',
    danger: false,
  },
  {
    v: 'move',
    label: '移动',
    hint: '⚠️ 源文件消失，qB 做种会中断，分享率会掉',
    danger: true,
  },
]

onMounted(load)

const { dirty, markSaved } = useDirty(() => form.value)

async function load() {
  loading.value = true
  try {
    const d = await api.scrape()
    const c = d.conf || {}
    form.value = {
      enabled: !!c.enabled,
      archive: !!c.archive,
      archive_mode: c.archive_mode || 'hardlink',
      download_dir: c.download_dir || '',
      archive_dir: c.archive_dir || '',
      sidecar_dir: c.sidecar_dir || '',
      interval: c.interval ?? 60,
      folder_naming: c.folder_naming || 'code_title',
      folder_title_zh: c.folder_title_zh !== false,
      folder_actor_mode: c.folder_actor_mode || 'first',
      translate: c.translate !== false,
      sources: Array.isArray(c.sources) ? [...c.sources] : ['javbus'],
      proxy: c.proxy || '',
      javdb_fs_url: c.javdb_fs_url || '',
      fc2_fs_url: c.fc2_fs_url || '',
      fs_use_proxy: c.fs_use_proxy !== false,
      missav_enabled: !!c.missav_enabled,
      missav_base: c.missav_base || '',
      keep_on_fail: c.keep_on_fail !== false,
    }
    status.value = d.status || status.value
    recent.value = d.recent || []
    markSaved()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

async function save() {
  // 移动模式会破坏做种 —— 保存前再确认一次，避免误选
  if (form.value.archive && form.value.archive_mode === 'move') {
    confirmMove.value = true
    return
  }
  await doSave()
}

async function doSave() {
  saving.value = true
  try {
    const d = await api.saveScrape(form.value)
    const c = d.conf || {}
    form.value.enabled = !!c.enabled
    form.value.archive = !!c.archive
    toast('已保存', 'ok')
    await load()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

async function browseArchiveDir() {
  const r = await pickDirectory('选择归档目录')
  if (r.ok) form.value.archive_dir = r.path
  else if (r.msg) toast(r.msg, 'err')
}

async function browseSidecarDir() {
  const r = await pickDirectory('选择刮削文件镜像目录')
  if (r.ok) form.value.sidecar_dir = r.path
  else if (r.msg) toast(r.msg, 'err')
}

async function runNow(force = false) {
  if (running.value) return
  if (force) {
    const ok = await confirmDialog({
      title: '强制重新刮削',
      message: '会重新处理已刮过的文件（含已归档的），可能覆盖同名 NFO。继续？',
      okText: '继续',
      danger: true,
    })
    if (!ok) return
  }
  running.value = true
  try {
    const d = await api.runScrape(force)
    toast(d?.message || '扫描完成', 'ok', 5000)
    await load()
  } catch (e) {
    toast(e.message, 'err', 6000)
  } finally {
    running.value = false
  }
}

async function testScrape() {
  const num = testNum.value.trim().toUpperCase()
  if (!num) {
    toast('请填番号', 'err')
    return
  }
  testing.value = true
  testResult.value = null
  try {
    const d = await api.testScrape(num)
    testResult.value = {
      ok: true,
      code: d.code,
      title: d.title,
      source: d.source,
      date: d.release_date,
      duration: d.duration,
      studio: d.studio,
      score: d.score,
      actors: d.actors || [],
      tags: d.tags || [],
      hasCover: d.has_cover,
      samples: d.samples,
    }
  } catch (e) {
    testResult.value = { ok: false, text: e.message }
  } finally {
    testing.value = false
  }
}

async function forget(path) {
  try {
    await api.forgetScrape(path)
    toast('已删除记录，下次扫描会重新处理', 'ok')
    await load()
  } catch (e) {
    toast(e.message, 'err')
  }
}

/** 切换某个源 */
function toggleSource(k) {
  const i = form.value.sources.indexOf(k)
  if (i >= 0) form.value.sources.splice(i, 1)
  else form.value.sources.push(k)
}

const lastRunText = computed(() => {
  const r = status.value.last_run || {}
  if (!r.at) return '还没跑过'
  const d = new Date(r.at * 1000)
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  if (r.error) return `${hh}:${mm} 出错：${r.error}`
  return `${hh}:${mm} 完成种子 ${r.done || 0} · 刮削 ${r.processed || 0} · 失败 ${r.failed || 0}`
})

/** 文件名取末尾两段，避免路径太长撑破布局 */
function shortPath(p) {
  const parts = String(p || '').split('/')
  return parts.slice(-2).join('/')
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <!-- 状态 -->
      <section class="sec">
        <div class="sec-title">刮削</div>

        <div class="card">
          <label class="switch-row">
            <input v-model="form.enabled" type="checkbox" />
            <span class="switch-text">
              <span class="switch-label">启用刮削</span>
              <span class="switch-hint">
                下载器任务完成后自动生成 NFO + 封面（每 {{ form.interval }} 秒查一次）
              </span>
            </span>
          </label>

          <label class="switch-row">
            <input v-model="form.archive" type="checkbox" />
            <span class="switch-text">
              <span class="switch-label">归档到媒体库</span>
              <span class="switch-hint">
                关闭则只在原目录生成 NFO/封面，不移动视频
              </span>
            </span>
          </label>

          <!--
            归档方式：始终显示，不依赖 form.archive。

            ⚠️ 2026-12-09 改成常显。原来用 v-if="form.archive"，
            结果用户勾了「归档到媒体库」还是看不到 —— 排查发现是
            浏览器加载了旧版 bundle（v-if 是后加的）。
            常显更稳妥：用户一眼能看到三个选项，勾不勾归档都能理解语义。
            未开归档时给一句灰字提示，说明现在不生效。
          -->
          <div class="field">
            <label class="field-label">归档方式</label>
            <div class="radio-list">
              <label
                v-for="m in ARCHIVE_MODES"
                :key="m.v"
                class="radio-row"
                :class="{ 'is-danger': m.danger, 'is-off': !form.archive }"
              >
                <input
                  v-model="form.archive_mode"
                  type="radio"
                  :value="m.v"
                  :disabled="!form.archive"
                />
                <span class="radio-text">
                  <span>{{ m.label }}</span>
                  <span class="radio-eg">{{ m.hint }}</span>
                </span>
              </label>
            </div>
            <span class="field-hint">
              <template v-if="form.archive">
                推荐「硬链接」：不占额外空间，qB 还能继续做种。
                下载和归档不在同一块盘时会自动降级为复制。
              </template>
              <template v-else>
                需要先打开上面的「归档到媒体库」才生效。
              </template>
            </span>
          </div>

          <label class="switch-row">
            <input v-model="form.translate" type="checkbox" />
            <span class="switch-text">
              <span class="switch-label">翻译标题和简介</span>
              <span class="switch-hint">
                用「标题翻译」里配的接口（不配则用日文原名）
              </span>
            </span>
          </label>

          <label class="switch-row">
            <input v-model="form.keep_on_fail" type="checkbox" />
            <span class="switch-text">
              <span class="switch-label">图片不全时不归档</span>
              <span class="switch-hint">
                封面或背景图任一失败就保留源文件（避免归档出残缺目录）
              </span>
            </span>
          </label>
        </div>

        <div class="status-bar">
          <span class="dot" :class="status.running ? 'is-on' : 'is-off'"></span>
          <span class="status-text">
            {{ status.running ? '监控中' : '已停止' }} ·
            {{ lastRunText }}
          </span>
        </div>
        <div class="stat-row">
          <span>已刮 {{ status.done }}</span>
          <span v-if="status.failed" class="is-err">失败 {{ status.failed }}</span>
          <span v-if="status.pending" class="is-dim">待刮 {{ status.pending }}</span>
        </div>

        <div class="btn-row">
          <button class="btn-test" :disabled="running" @click="runNow(false)">
            {{ running ? '扫描中…' : '立即扫描' }}
          </button>
          <button class="btn-ghost" :disabled="running" @click="runNow(true)">
            强制重刮
          </button>
        </div>
      </section>

      <!-- 触发与目录 -->
      <section class="sec">
        <div class="sec-title">触发方式</div>
        <div class="card">
          <!--
            ⚠️ 2026-12-10 改为监听下载器
            旧版是扫本地目录，会把手动拷进去的文件、历史合集全扫一遍，
            1544 个视频里 1529 个没番号，白烧几千次请求还刮不到真 AV。
            现在只认「下载器里下完的任务」。
          -->
          <!--
            ⚠️ 2026-12-10 数据源改为 downloads 台账
            只处理「本项目推送到下载器的任务」，手动加进 qB 的种子不碰。
          -->
          <div class="field">
            <label class="field-label">刮削范围</label>
            <div class="scope-box">
              <div class="scope-row">
                <span class="scope-icon">✓</span>
                <span>本项目推送到下载器的任务</span>
              </div>
              <div class="scope-row is-off">
                <span class="scope-icon">✕</span>
                <span>手动加进 qB 的种子、手动拷进媒体库的文件</span>
              </div>
            </div>
            <span class="field-hint">
              以「下载」页的台账为准。任务在下载器里完成后自动硬链接到归档目录并刮削，
              源文件保留继续做种。
            </span>
          </div>

          <div class="field">
            <label class="field-label">轮询间隔（秒）</label>
            <input v-model.number="form.interval" class="inp" type="number" min="30" max="3600" />
            <span class="field-hint">
              多久检查一次已完成的下载任务，默认 60 秒。
            </span>
          </div>
        </div>
      </section>

      <!-- 归档目录 -->
      <section class="sec">
        <div class="sec-title">归档目录</div>
        <div class="card">
          <div class="field">
            <label class="field-label">归档目录（容器内路径）</label>
            <div class="dir-pick-row">
              <input
                v-model="form.archive_dir"
                class="inp"
                style="flex:1 1 auto;min-width:0"
                type="text"
                placeholder="/媒体库/小电影归档"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <button type="button" class="dir-browse" @click="browseArchiveDir">浏览</button>
            </div>
            <span class="field-hint">
              按「年月/番号」建子目录。需在 docker-compose 里挂载进容器。
            </span>
          </div>

          <div class="field">
            <label class="field-label">刮削文件镜像目录（可选）</label>
            <div class="dir-pick-row">
              <input
                v-model="form.sidecar_dir"
                class="inp"
                style="flex:1 1 auto;min-width:0"
                type="text"
                placeholder="留空 = 不启用，例如 /媒体库/Strm/低俗电影"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <button type="button" class="dir-browse" @click="browseSidecarDir">浏览</button>
            </div>
            <span class="field-hint">
              只写海报/背景图/NFO/演员头像，<b>不写视频</b>，目录结构与归档目录一致。
              适合配合 STRM：刮削先于 STRM 生成，飞牛影视扫到 .strm 时封面已就位，
              不会出现「先有壳、后补图」导致的无封面。留空则关闭。
            </span>
          </div>
        </div>
      </section>

      <!-- 归档命名 -->
      <section class="sec">
        <div class="sec-title">归档命名</div>
        <div class="card">
          <div class="field">
            <label class="field-label">文件夹名格式</label>
            <div class="radio-list">
              <label v-for="o in NAMING_OPTIONS" :key="o.v" class="radio-row">
                <input v-model="form.folder_naming" type="radio" :value="o.v" />
                <span class="radio-text">
                  <span>{{ o.label }}</span>
                  <span class="radio-eg">{{ o.eg }}</span>
                </span>
              </label>
            </div>
          </div>

          <label class="switch-row">
            <input v-model="form.folder_title_zh" type="checkbox" />
            <span class="switch-text">
              <span class="switch-label">文件夹用中文片名</span>
              <span class="switch-hint">关闭则用日文原名</span>
            </span>
          </label>

          <div class="field">
            <label class="field-label">多人作品取几个演员</label>
            <div class="seg">
              <button
                :class="['seg-btn', form.folder_actor_mode === 'first' ? 'is-on' : '']"
                @click="form.folder_actor_mode = 'first'"
              >
                只取第一个
              </button>
              <button
                :class="['seg-btn', form.folder_actor_mode === 'all' ? 'is-on' : '']"
                @click="form.folder_actor_mode = 'all'"
              >
                全取（最多 7 个）
              </button>
            </div>
          </div>
        </div>
      </section>

      <!-- 数据源 -->
      <section class="sec">
        <div class="sec-title">数据源（勾选 = 启用，按列表顺序尝试）</div>
        <div class="card">
          <label v-for="s in ALL_SOURCES" :key="s.k" class="switch-row">
            <input
              type="checkbox"
              :checked="form.sources.includes(s.k)"
              @change="toggleSource(s.k)"
            />
            <span class="switch-text">
              <span class="switch-label">{{ s.label }}</span>
              <span class="switch-hint">{{ s.hint }}</span>
            </span>
          </label>
        </div>
        <div class="note">
          按勾选顺序逐个尝试，第一个成功的就用它的数据。
          JavDB / FC2 需要 FlareSolverr，没配的话会跳过。
        </div>
      </section>

      <!-- 网络 -->
      <section class="sec">
        <div class="sec-title">网络</div>
        <div class="card">
          <div class="field">
            <label class="field-label">刮削代理</label>
            <input
              v-model="form.proxy"
              class="inp"
              type="text"
              placeholder="留空 = 用全局代理"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">
              留空则复用「网络代理」里的全局设置。境外站点建议走代理。
            </span>
          </div>

          <div class="field">
            <label class="field-label">FlareSolverr（JavDB）</label>
            <input
              v-model="form.javdb_fs_url"
              class="inp"
              type="text"
              placeholder="http://192.168.1.100:8191"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">留空则 JavDB 源不可用（过不了 Cloudflare 盾）。</span>
          </div>

          <div class="field">
            <label class="field-label">FlareSolverr（FC2）</label>
            <input
              v-model="form.fc2_fs_url"
              class="inp"
              type="text"
              placeholder="留空则复用上面的"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
          </div>
        </div>
      </section>

      <!-- 测试 -->
      <section class="sec">
        <div class="sec-title">测试</div>
        <div class="card">
          <div class="field">
            <label class="field-label">填一个番号试试能不能刮到</label>
            <div class="test-row">
              <input
                v-model="testNum"
                class="inp"
                type="text"
                placeholder="SSIS-334"
                autocapitalize="characters"
                autocorrect="off"
                spellcheck="false"
                @keyup.enter="testScrape"
              />
              <button class="btn-test-sm" :disabled="testing || !testNum.trim()" @click="testScrape">
                {{ testing ? '…' : '测试' }}
              </button>
            </div>
            <span class="field-hint">只取数据不落盘，用来确认源和代理是否通。</span>
          </div>

          <div v-if="testResult" class="test-result" :class="testResult.ok ? 'is-ok' : 'is-err'">
            <template v-if="testResult.ok">
              <div class="tr-head">✓ {{ testResult.code }} · 来自 {{ testResult.source }}</div>
              <div class="tr-line">{{ testResult.title }}</div>
              <div class="tr-meta">
                <span v-if="testResult.date">{{ testResult.date }}</span>
                <span v-if="testResult.duration">{{ String(testResult.duration).replace(/[^0-9]/g, '') }} 分钟</span>
                <span v-if="testResult.studio">{{ testResult.studio }}</span>
                <span v-if="testResult.score">评分 {{ testResult.score }}</span>
              </div>
              <div v-if="testResult.actors.length" class="tr-meta">
                演员：{{ testResult.actors.join('、') }}
              </div>
              <div v-if="testResult.tags.length" class="tr-meta">
                标签：{{ testResult.tags.join('、') }}
              </div>
              <div class="tr-meta">
                封面 {{ testResult.hasCover ? '✓' : '✗' }} · 样品图 {{ testResult.samples }} 张
              </div>
            </template>
            <template v-else>
              ✗ {{ testResult.text }}
            </template>
          </div>
        </div>
      </section>

      <!-- 处理记录 -->
      <section v-if="recent.length" class="sec">
        <div class="sec-title">最近处理（{{ recent.length }} 条）</div>
        <div class="card">
          <div v-for="r in recent" :key="r.path" class="rec-row">
            <div class="rec-main">
              <span class="rec-code">{{ r.code || '?' }}</span>
              <span
                class="rec-badge"
                :class="r.state === 'done' ? 'is-ok' : r.state === 'skipped' ? 'is-dim' : 'is-err'"
              >
                {{ r.state === 'done' ? '已刮' : r.state === 'skipped' ? '无番号' : '失败' }}
              </span>
            </div>
            <div class="rec-path">{{ shortPath(r.path) }}</div>
            <div v-if="r.error" class="rec-err">{{ r.error }}</div>
            <button class="rec-forget" @click="forget(r.path)">重新处理</button>
          </div>
        </div>
      </section>

      <div class="save-bar" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn-save" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '保存' }}
        </button>
      </div>
    </template>

    <ConfirmDialog
      v-model="confirmMove"
      title="确认使用「移动」？"
      message="移动会把视频从下载目录挪走，qB 里的种子会立刻变成「文件丢失」。"
      detail="做种会中断，分享率会掉，PT 站可能因此警告。如果这个站要求保种，请改用「硬链接」。"
      confirm-text="仍要移动"
      danger
      @confirm="doSave"
    />
  </div>
</template>

<style scoped>
.panel {
  padding-bottom: 20px;
}

.sec {
  margin-bottom: 20px;
}
.sec-title {
  padding: 0 4px 7px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-3);
}

.card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
  padding: 4px 0;
}

.switch-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 50px;
  padding: 12px 14px;
  font-size: var(--fs-body);
  color: var(--tx-1);
  cursor: pointer;
}
.switch-row input {
  width: 20px;
  height: 20px;
  accent-color: var(--ac);
  flex: none;
}
.switch-text {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.switch-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.4;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--bd);
}
.field:last-child {
  border-bottom: none;
}
.field-label {
  font-size: var(--fs-footnote);
  font-weight: 500;
  color: var(--tx-2);
}
.inp {
  width: 100%;
  min-height: var(--touch-min, 44px);
  padding: 0 12px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: var(--bg-1);
  color: var(--tx-1);
  font-size: var(--fs-body);
  box-sizing: border-box;
}
.inp:focus {
  outline: none;
  border-color: var(--ac);
}
.field-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.45;
}

.status-bar {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-top: 10px;
  padding: 0 4px;
  font-size: var(--fs-caption2);
  color: var(--tx-3);
}
.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
}
.dot.is-on {
  background: var(--ok);
}
.dot.is-off {
  background: var(--tx-4);
}
.stat-row {
  display: flex;
  gap: 14px;
  padding: 6px 4px 0;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.stat-row .is-err {
  color: var(--danger, #ff453a);
}

.btn-row {
  display: flex;
  gap: 10px;
  margin-top: 12px;
}
.btn-test,
.btn-ghost {
  flex: 1;
  min-height: var(--touch-min, 44px);
  border-radius: var(--r-m);
  font-size: var(--fs-body);
  font-weight: 600;
}
.btn-test {
  background: var(--bg-3);
  color: var(--ac);
}
.btn-ghost {
  background: transparent;
  border: 1px solid var(--bd);
  color: var(--tx-2);
}
.btn-test:disabled,
.btn-ghost:disabled {
  opacity: 0.4;
}

.radio-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.radio-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 0;
  cursor: pointer;
}
.radio-row input {
  width: 18px;
  height: 18px;
  accent-color: var(--ac);
  flex: none;
}
.radio-text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  font-size: var(--fs-footnote);
  color: var(--tx-1);
}
/* 刮削范围说明：两行对照，一眼看清刮什么、不刮什么 */
.scope-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  background: var(--bg-3);
  border-radius: 10px;
}

.scope-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-subhead);
  color: var(--tx-1);
}

.scope-row.is-off {
  color: var(--tx-4);
}

.scope-icon {
  flex: 0 0 14px;
  text-align: center;
  font-weight: 600;
}

.scope-row .scope-icon {
  color: var(--ok, #30d158);
}

.scope-row.is-off .scope-icon {
  color: var(--tx-4);
}

.radio-eg {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}

/* 危险选项（如「移动」会破坏做种）——文字整体染红，让用户看清代价 */
.radio-row.is-danger .radio-text > span:first-child {
  color: var(--danger, #ff453a);
}
.radio-row.is-danger .radio-eg {
  color: var(--danger, #ff453a);
  opacity: 0.75;
}

/* 未开启归档时整组灰掉，提示「现在不生效」 */
.radio-row.is-off {
  opacity: 0.45;
}

.seg {
  display: flex;
  gap: 8px;
}
.seg-btn {
  flex: 1;
  min-height: 38px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: var(--bg-1);
  color: var(--tx-2);
  font-size: var(--fs-footnote);
}
.seg-btn.is-on {
  border-color: var(--ac);
  color: var(--ac);
  background: var(--bg-3);
}

.test-row {
  display: flex;
  gap: 8px;
}
.test-row .inp {
  flex: 1;
}
.btn-test-sm {
  flex: none;
  min-width: 70px;
  min-height: var(--touch-min, 44px);
  border-radius: var(--r-m);
  background: var(--bg-3);
  color: var(--ac);
  font-size: var(--fs-footnote);
  font-weight: 600;
}
.btn-test-sm:disabled {
  opacity: 0.4;
}

.test-result {
  margin: 0 14px 12px;
  padding: 10px 12px;
  border-radius: var(--r-m);
  font-size: var(--fs-footnote);
  line-height: 1.55;
  word-break: break-word;
}
.test-result.is-ok {
  background: rgba(48, 209, 88, 0.1);
  color: var(--tx-1);
}
.test-result.is-err {
  background: rgba(255, 69, 58, 0.1);
  color: var(--danger, #ff453a);
}
.tr-head {
  font-weight: 600;
  color: var(--ok);
  margin-bottom: 4px;
}
.tr-line {
  color: var(--tx-1);
  margin-bottom: 4px;
}
.tr-meta {
  font-size: var(--fs-caption2);
  color: var(--tx-3);
}

.rec-row {
  padding: 10px 14px;
  border-bottom: 1px solid var(--bd);
}
.rec-row:last-child {
  border-bottom: none;
}
.rec-main {
  display: flex;
  align-items: center;
  gap: 8px;
}
.rec-code {
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-1);
}
.rec-badge {
  font-size: var(--fs-caption2);
  padding: 1px 6px;
  border-radius: 4px;
}
.rec-badge.is-ok {
  background: rgba(48, 209, 88, 0.15);
  color: var(--ok);
}
/* 无番号：不是故障，用灰色弱化，别和真失败混在一起 */
.rec-badge.is-dim {
  background: var(--bg-3);
  color: var(--tx-4);
}

.stat-row .is-dim {
  color: var(--tx-4);
}

.rec-badge.is-err {
  background: rgba(255, 69, 58, 0.15);
  color: var(--danger, #ff453a);
}
.rec-path {
  margin-top: 3px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  word-break: break-all;
}
.rec-err {
  margin-top: 2px;
  font-size: var(--fs-caption2);
  color: var(--danger, #ff453a);
}
.rec-forget {
  margin-top: 6px;
  padding: 0;
  font-size: var(--fs-caption2);
  color: var(--ac);
  background: transparent;
}

.note {
  margin-top: 10px;
  padding: 0 4px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.5;
}

.save-bar {
  /* sticky/渐变由全局 [data-savebar] + .dirty-dock 统一控制（有改动才悬浮） */
}
.btn-save {
  width: 100%;
  min-height: var(--touch-min, 44px);
  border-radius: var(--r-m);
  background: var(--ac);
  color: #fff;
  font-size: var(--fs-body);
  font-weight: 600;
}
.btn-save:disabled {
  opacity: 0.5;
}

.loading-row {
  display: flex;
  justify-content: center;
  padding: 48px 0;
}

/* 触屏下分段按钮放大到触控标准；桌面保持紧凑。 */
@media (pointer: coarse) {
  .seg-btn { min-height: var(--touch-min); box-sizing: border-box; }
}
</style>