<script setup>
/**
 * JavDB — 访问保护、登录态、命令行通道与独立代理开关。
 *
 * 契约：/api/bootstrap 的 javdb 字段。缓存占用/容量/清理已统一归 CachePanel。
 */
import { riskState } from '../composables/riskState.js'
import { ref, computed, onMounted, nextTick } from 'vue'
import { api, imgUrl } from '../api'
import { store, toast } from '../store'

const emit = defineEmits(['back'])
const loading = ref(true)
const loadError = ref('')
const checking = ref(false)
const auth = ref({ ok: false, message: '' })
const javdbProxy = ref(false)
const proxyUrl = ref('')
const riskMode = ref('conservative')
const riskSaving = ref(false)
const RISK_MODES = [
  { v: 'conservative', label: '保守', desc: '保守模式只预读本地详情，翻页需手动点击' },
  { v: 'balanced', label: '均衡', desc: '均衡模式放宽后台等待并支持自动翻页' },
  { v: 'relaxed', label: '宽松', desc: '宽松模式进一步提高访问额度，仍受统一冷却与慢启动保护' },
]
const QUOTA_LABELS = { min: '本分钟', hour: '本小时', day: '今日' }
const activeModeDesc = computed(() => RISK_MODES.find(m => m.v === riskMode.value)?.desc || RISK_MODES[0].desc)
const quotaRows = computed(() => Object.entries(riskState.quota || {}).map(([key, q]) => {
  const used = Number(q?.used) || 0
  const max = Number(q?.max) || 0
  const pct = max > 0 ? Math.min(100, Math.round(used / max * 100)) : 0
  return { key, label: QUOTA_LABELS[key] || key, used, max, pct,
    tone: pct >= 90 ? 'danger' : pct >= 70 ? 'warn' : '' }
}))
async function pickRiskMode(m) {
  if (riskSaving.value || riskMode.value === m) return
  riskMode.value = m
  await saveRiskMode()
}
async function saveRiskMode() {
  riskSaving.value = true
  try {
    const d = await api.saveJavdbSettings({ risk_mode: riskMode.value })
    riskMode.value = d.risk_mode
    riskState.mode = d.risk_mode
    await api.check()
    toast('访问模式已更新，已有计数与冷却保持不变', 'ok')
  } catch (e) {
    riskMode.value = riskState.mode
    toast(e.message, 'err')
  } finally { riskSaving.value = false }
}

onMounted(load)

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const d = await api.bootstrap()
    const s = await api.javdbSettings()
    auth.value = d.javdb?.auth || { ok: false, message: '未检测' }
    store.javdb = d.javdb || store.javdb
    riskMode.value = s.risk_mode || 'conservative'
    javdbProxy.value = !!s.proxy
    proxyUrl.value = s.proxy_url || ''
    // 只读通道信息后台读取，不阻塞首屏，不安装或修改任何内容。
    void loadCliInfo()
  } catch (e) {
    loadError.value = e.message || '读取 JavDB 状态失败'
  } finally {
    loading.value = false
  }
}

/* ---------- 账号密码 + 验证码登录 ---------- */
const showLogin = ref(false)
const loginUserInput = ref(null)
const loginEntry = ref(null)
async function openLogin() {
  showLogin.value = true
  await nextTick()
  loginUserInput.value?.focus()
}
async function restoreLoginFocus() {
  await nextTick()
  loginEntry.value?.focus()
}
/** CLI 工具卡：模型列表 / 更新检查 / 账号（只读展示） */
const cliModels = ref([])
const cliAccounts = ref('')
const cliUpdateMsg = ref('')
const cliBusy = ref(false)
const cliChecking = ref(false)
const cliInfoLoading = ref(true)
const cliModelsRead = ref(false)
const cliAccountsRead = ref(false)
/** 模型显示名（兼容 {model:{id}} 嵌套与扁平 {id} 两种返回结构） */
const modelNames = computed(() =>
  cliModels.value
    .map((m) => m?.model?.name || m?.model?.id || m?.name || m?.id || '')
    .filter(Boolean)
    .join('、'),
)

async function loadCliInfo() {
  cliInfoLoading.value = true
  try {
    const [m, a] = await Promise.all([api.javdbModels().catch(() => null), api.javdbAccounts().catch(() => null)])
    if (m) {
      cliModels.value = Array.isArray(m?.data?.models) ? m.data.models : (Array.isArray(m?.models) ? m.models : (Array.isArray(m?.data) ? m.data : []))
      cliModelsRead.value = true
    }
    if (a) {
      const list = a?.data?.accounts || a?.accounts || []
      cliAccounts.value = list.length ? list.map((x) => x.username || x.name || x.email || '?').join('、') : ''
      cliAccountsRead.value = true
    }
  } catch { /* 只读展示，失败静默，保留上次读到的信息 */ }
  finally { cliInfoLoading.value = false }
}

async function installModel() {
  cliBusy.value = true
  try {
    // 模型标识从已读到的模型列表取第一个（id@revision），列表为空才用默认
    const first = cliModels.value.find((m) => m?.model?.id || m?.id)
    const id = first?.model?.id || first?.id || ''
    const rev = first?.model?.revision || first?.revision || ''
    await api.javdbModelInstall(id && rev ? `${id}@${rev}` : 'ddddocr/common-old@r1')
    await loadCliInfo()
    cliUpdateMsg.value = `模型已安装：${id || 'ddddocr/common-old'}@${rev || 'r1'}`
  } catch (e) {
    cliUpdateMsg.value = '安装失败：' + (e.message || e)
  } finally {
    cliBusy.value = false
  }
}

async function checkCliUpdate() {
  cliChecking.value = true
  try {
    const r = await api.javdbCliUpdate()
    const d = r?.data || r || {}
    if (d.update_available) cliUpdateMsg.value = `有新版 ${d.latest_version || ''}；当前 ${d.current_version || ''}`
    else cliUpdateMsg.value = `已是最新 ${d.current_version || 'v—'}`
  } catch (e) {
    const msg = String(e.message || e)
    cliUpdateMsg.value = msg.includes('403') ? '暂时查不到，更新源限流，稍后再试' : '检查失败：' + msg
  } finally {
    cliChecking.value = false
  }
}
const loginUser = ref('')
const loginPass = ref('')
const loginBusy = ref(false)
const loginErr = ref('')
/** 密码可见性：默认遮蔽，可切换（移动端输入密码容易打错） */
const showPass = ref(false)

// 2026-12-15：JavDB 登录端点新增图形验证码，走两阶段。
// 阶段 1 提交账号密码拿图（cli 支持本地 OCR 时能一步完成）；
// 阶段 2 提交验证码。OCR 默认开启，失败自动退回手填。
const capImage = ref('')
const capTicket = ref('')
const capCode = ref('')
const capBusy = ref(false)

/** 点图片/「获取验证码」：只取验证码图，不触发 OCR 登录。
 *  OCR 登录由「登录」按钮统一走（见 doLogin）。 */
/** 取一张官网验证码。只取图，不需要账号密码。 */
async function fetchCaptcha() {
  loginErr.value = ''
  capBusy.value = true
  capCode.value = ''
  capImage.value = ''
  capTicket.value = ''
  try {
    const d = await api.javdbCaptcha()
    if (!d) {
      loginErr.value = '取验证码失败：空响应'
      return
    }
    if (d.ok && d.image) {
      capImage.value = d.image
      capTicket.value = d.captchaKey || ''
      return
    }
    loginErr.value = d.message || '取验证码失败'
  } catch (e) {
    loginErr.value = e.message || '取验证码失败'
  } finally {
    capBusy.value = false
  }
}

/** 账号、密码、验证码都填了才让点登录 */
const canLogin = computed(
  () =>
    !loginBusy.value &&
    !!String(loginUser.value || '').trim() &&
    !!loginPass.value &&
    !!String(capCode.value || '').trim() &&
    !!capTicket.value,
)

/** 网页登录成功后顺带登录 CLI 备用通道；失败不阻断网页登录，也不记密码 */
async function syncCliLogin(u, p) {
  try {
    const r = await api.javdbCliLogin(u, p)
    if (r && r.ok) {
      console.debug('[javdb] 备用通道已登录')
    } else {
      console.debug('[javdb] 备用通道未登录：', (r && (r.reason || r.message)) || '未知原因')
    }
  } catch (e) {
    console.debug('[javdb] 备用通道登录失败：', (e && e.message) || '请求异常')
  }
}

async function doLogin() {
  loginErr.value = ''
  const u = String(loginUser.value || '').trim()
  const p = String(loginPass.value || '')
  const code = String(capCode.value || '').trim()
  if (!u || !p) {
    loginErr.value = '账号和密码都要填'
    return
  }
  if (!capTicket.value) {
    loginErr.value = '请先点「获取验证码」'
    return
  }
  if (!code) {
    loginErr.value = '请填写验证码'
    return
  }

  loginBusy.value = true
  try {
    const d = await api.javdbWebLogin(u, p, capTicket.value, code)
    if (!d.ok) {
      loginErr.value = d.message || '登录失败'
      // 验证码一次性：失败后必须换一张
      capCode.value = ''
      capImage.value = ''
      capTicket.value = ''
      return
    }
    toast(d.message || '登录成功', 'ok')
    loginPass.value = ''
    capCode.value = ''
    capImage.value = ''
    capTicket.value = ''
    showLogin.value = false
    showPass.value = false
    // 后台顺带登录备用通道，不阻塞网页登录成功
    void syncCliLogin(u, p)
    await load()
    await restoreLoginFocus()
  } catch (e) {
    loginErr.value = e.message || '登录失败'
  } finally {
    loginBusy.value = false
  }
}


function cancelLogin() {
  showLogin.value = false
  loginPass.value = ''
  capCode.value = ''
  capImage.value = ''
  capTicket.value = ''
  loginErr.value = ''
  showPass.value = false
  void restoreLoginFocus()
}

async function recheck() {
  if (checking.value) return
  checking.value = true
  try {
    const d = await api.check(true)
    auth.value = d.javdb?.auth || auth.value
    store.javdb.auth = auth.value
    toast(auth.value.ok ? 'JavDB 登录态正常' : 'JavDB 登录态异常', auth.value.ok ? 'ok' : 'warn', 5000)
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    checking.value = false
  }
}

async function saveProxy() {
  try {
    await api.saveJavdbSettings({ proxy: javdbProxy.value })
    toast(javdbProxy.value ? 'JavDB 已开启代理' : 'JavDB 已关闭代理', 'ok')
  } catch (e) {
    javdbProxy.value = !javdbProxy.value
    toast(e.message, 'err')
  }
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row" role="status"><span class="spinner"></span>正在读取 JavDB 状态…</div>
    <div v-else-if="loadError" class="err-box" role="alert">
      <p>读取 JavDB 状态失败：{{ loadError }}</p>
      <button class="btn btn-ghost" @click="load">重试</button>
    </div>

    <template v-else>
      <section class="sec">
        <div class="sec-title" data-anchor="risk">JavDB 访问保护</div>
        <div class="card risk-controls">
          <div class="row risk-row">
            <span class="row-label">访问模式</span>
            <div class="risk-modes" role="group" aria-label="访问模式" :aria-busy="riskSaving">
              <button
                v-for="m in RISK_MODES"
                :key="m.v"
                type="button"
                class="risk-mode-btn"
                :class="{ 'is-on': riskMode === m.v }"
                :aria-pressed="riskMode === m.v"
                :disabled="riskSaving"
                @click="pickRiskMode(m.v)"
              >{{ m.label }}</button>
            </div>
          </div>
          <p class="risk-desc">{{ activeModeDesc }}</p>
          <div class="risk-status">
            <p v-if="riskState.blocked" role="status" aria-live="polite">{{ riskState.reason_text }}；剩余 {{ Math.ceil(riskState.left_sec / 60) }} 分钟，{{ riskState.until_text }} 恢复。</p>
            <p role="status" aria-live="polite">排队 {{ riskState.queue_len }} 个；{{ riskState.warmup?.active ? '正在低速恢复' : '所有读取通道共用额度' }}</p>
          </div>
          <div class="risk-quota">
            <div v-for="row in quotaRows" :key="row.key" class="quota-item">
              <div class="quota-head">
                <span>{{ row.label }}</span>
                <span>{{ row.used }} / {{ row.max }}</span>
              </div>
              <div class="quota-bar" role="progressbar" :aria-label="row.label + '访问额度'"
                :aria-valuenow="row.pct" aria-valuemin="0" aria-valuemax="100">
                <div class="quota-fill" :class="row.tone ? 'is-' + row.tone : ''" :style="{ width: row.pct + '%' }"></div>
              </div>
            </div>
          </div>
          <p v-for="alert in riskState.alerts" :key="alert.kind" class="warn-box" role="alert">{{ alert.kind === 'day_block' ? '访问额度已用完' : '访问量接近上限' }}：{{ alert.value }} / {{ alert.threshold }}，请减少连续操作。</p>
        </div>
      </section>
      <div class="sec">
        <div class="sec-title" data-anchor="javdb">JavDB 登录态</div>
        <div class="card">
          <div class="row">
            <span class="row-label">
              <span class="status-line">
                <span class="dot" aria-hidden="true" :class="auth.ok ? 'on' : 'off'"></span>
                {{ auth.ok ? '已登录' : '未登录 / 已失效' }}
              </span>
              <span v-if="auth.account" class="row-hint">{{ auth.account }}</span>
            </span>
            <button class="btn btn-ghost" :disabled="checking" :aria-busy="checking" @click="recheck">{{ checking ? '检测中…' : '重新检测' }}</button>
          </div>

          <!-- 登录态异常时的提示 + 登录入口 -->
          <div v-if="!auth.ok && auth.message" class="warn-box">
            {{ auth.message }}
          </div>

          <!-- 账号密码登录：未登录时显眼，已登录时收在「换账号」里 -->
          <div v-if="!showLogin" class="row login-entry">
            <span class="row-label">
              {{ auth.ok ? '切换账号' : '账号密码登录' }}
              <span class="row-hint">
                {{ auth.ok ? '当前登录态正常，一般不用重登' : '登录后搜索、详情、磁力才能用' }}
              </span>
            </span>
            <button
              class="btn"
              :class="auth.ok ? 'btn-ghost' : 'btn-primary'"
              ref="loginEntry"
              @click="openLogin"
            >
              {{ auth.ok ? '换账号' : '登录' }}
            </button>
          </div>

          <!-- 登录表单 -->
          <div v-else class="login-form">
            <input
              ref="loginUserInput"
              v-model="loginUser"
              class="inp"
              type="text"
              inputmode="email"
              autocomplete="username"
              aria-label="邮箱或用户名"
              placeholder="邮箱 / 用户名"
              :disabled="loginBusy"
            />
            <div class="pass-wrap">
              <input
                v-model="loginPass"
                class="inp"
                :type="showPass ? 'text' : 'password'"
                autocomplete="current-password"
                aria-label="密码"
                placeholder="密码"
                :disabled="loginBusy"
                @keydown.enter="doLogin"
              />
              <button
                type="button"
                class="pass-eye"
                :aria-label="showPass ? '隐藏密码' : '显示密码'"
                @click="showPass = !showPass"
              >{{ showPass ? '隐藏' : '显示' }}</button>
            </div>

            <div v-if="loginErr" class="err-box" role="alert">{{ loginErr }}</div>

            <!-- 验证码：2026-12-15 起 JavDB 登录端点新增图形验证码 -->
            <div class="cap-row">
              <button
                type="button"
                class="cap-img"
                :disabled="capBusy || loginBusy"
                :title="capImage ? '点图换一张' : '点此获取验证码'"
                :aria-label="capImage ? '换一张验证码' : '点此获取验证码'"
                @click="fetchCaptcha"
              >
                <img v-if="capImage" :src="imgUrl(capImage)" alt="验证码" />
                <span v-else class="cap-ph">{{ capBusy ? '获取中…' : '获取验证码' }}</span>
              </button>
              <input
                v-model="capCode"
                class="inp cap-inp"
                type="text"
                inputmode="text"
                autocomplete="off"
                aria-label="验证码"
                placeholder="验证码"
                maxlength="8"
                :disabled="loginBusy || capBusy"
                @keydown.enter="doLogin"
              />
            </div>

            <div class="login-actions">
              <button class="btn btn-ghost" :disabled="loginBusy" @click="cancelLogin">
                取消
              </button>
              <button
                class="btn btn-primary"
                :disabled="!canLogin"
                :aria-busy="loginBusy"
                @click="doLogin"
              >
                <span v-if="loginBusy" class="spinner spinner-sm" />
                {{ loginBusy ? '登录中…' : '登录' }}
              </button>
            </div>

            <p class="login-note">
              先点「获取验证码」，填好账号密码和验证码再点「登录」。登录一次，网页和备用通道都能用。验证码 5 分钟有效，点图可以换一张；密码不保存、不写日志，只保存登录凭据。
            </p>
          </div>

          <!-- JavDB 独立代理开关：它常需梯子，而 PT 站往往直连更快，所以单独控制 -->
          <label class="row">
            <span class="row-label">
              走代理访问
              <span class="row-hint">
                {{ proxyUrl ? proxyUrl : '未配置代理地址，去「数据源 → 代理设置」填' }}
              </span>
            </span>
            <input
              v-model="javdbProxy"
              type="checkbox"
              class="sw"
              :disabled="!proxyUrl"
              @change="saveProxy"
            />
          </label>
        </div>
      </div>

      <div class="note">
        登录后凭据保存在应用数据目录，升级不会丢；提示「账号被临时封禁」时等解封即可，期间不要反复重试。
      </div>

      <!-- JavDB CLI 工具：OCR 模型 / 版本检查 / 当前账号（只读） -->
      <div class="sec">
        <div class="sec-title" data-anchor="cli">JavDB 命令行通道</div>
        <div class="card">
          <div class="row">
            <span class="row-label">
              验证码模型
              <span class="row-hint">
                <template v-if="cliInfoLoading">读取中…</template>
                <template v-else-if="cliModels.length">
                  {{ modelNames }}
                  <span class="badge ok">已安装</span>
                </template>
                <template v-else-if="cliModelsRead">未安装，登录时自动识别验证码用</template>
                <template v-else>暂未读到模型信息</template>
              </span>
            </span>
            <button class="btn btn-ghost" :disabled="cliBusy" @click="installModel">
              {{ cliBusy ? '安装中…' : cliModels.length ? '重新安装' : '安装模型' }}
            </button>
          </div>
          <div v-if="cliUpdateMsg" class="row">
            <span class="row-label">
              安装 / 更新结果
              <span class="row-hint">{{ cliUpdateMsg }}</span>
            </span>
          </div>
          <div class="row">
            <span class="row-label">
              通道版本
              <span class="row-hint">{{ cliUpdateMsg || '尚未检查' }}</span>
            </span>
            <button class="btn btn-ghost" :disabled="cliChecking" @click="checkCliUpdate">
              {{ cliChecking ? '检查中…' : '检查更新' }}
            </button>
          </div>
          <div class="row">
            <span class="row-label">
              当前账号
              <span class="row-hint">{{ cliInfoLoading ? '读取中…' : cliAccounts || (cliAccountsRead ? '未登录' : '暂未读到账号信息') }}</span>
            </span>
          </div>
        </div>
        <div class="note">模型和账号随应用数据存放；更新只做检查提示，不会自动改动。</div>
      </div>
    </template>
  </div>
</template>

<style scoped>
.panel { padding: 4px 0 24px; }
.sec { margin-bottom: 16px; }
.card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}
.row {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: var(--row-h);
  padding: 10px 14px;
  border-bottom: 1px solid var(--bd);
}
.row:last-child { border-bottom: none; }
.row-label {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-1);
}
.row-hint { font-size: var(--fs-subhead); color: var(--tx-3); font-weight: 400; line-height: 1.5; overflow-wrap: anywhere; }

.status-line {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-callout);
  font-weight: 600;
}
.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}
.dot.on { background: var(--ok); box-shadow: 0 0 0 3px var(--ok-dim); }
.dot.off { background: var(--tx-3); box-shadow: 0 0 0 3px var(--bg-3); } /* 未登录/失效 = 中性，与设置总览一致 */

/* 提示条与全站错误条同构：左语义色竖线 + 淡色底，文字保持可读 */
.warn-box {
  margin: 0 14px 12px;
  padding: 9px 12px;
  border-radius: var(--r-m);
  border-left: 2px solid var(--lamp);
  background: var(--lamp-dim);
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  line-height: 1.5;
}

/* 登录失败等错误态：朱色语义（与全站 .errbar 同一套 --err-dim / --err） */
.err-box {
  margin: 0 14px 12px;
  padding: 9px 12px;
  border-radius: var(--r-m);
  background: var(--err-dim);
  border-left: 2px solid var(--err);
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  line-height: 1.5;
}

.note {
  margin-top: 10px;
  padding: 0 2px;
  font-size: var(--fs-subhead);
  line-height: 1.55;
  color: var(--tx-3);
}

/* ---------- 账号密码登录 ---------- */
.login-entry {
  border-top: 1px solid var(--bd);
}

.login-form {
  padding: 12px 14px 14px;
  border-top: 1px solid var(--bd);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

/* 对齐全局 .input：--input-h 高、8px 圆角、发丝边、聚焦金边 + 提亮底 */
.inp {
  width: 100%;
  padding: 0 11px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
  color: var(--tx-1);
  -webkit-appearance: none;
  appearance: none;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.inp:focus {
  outline: none;
  border-color: var(--verd);
  background: var(--bg-3);
}
.inp:focus-visible { outline: 2px solid var(--verd); outline-offset: 1px; }
.inp:disabled {
  opacity: 0.55;
}

/* 密码框 + 显示/隐藏 */
.pass-wrap {
  position: relative;
  display: flex;
  align-items: center;
}
.pass-wrap .inp {
  padding-right: 62px;
}
.pass-eye {
  position: absolute;
  right: 4px;
  min-width: 52px;
  min-height: var(--touch-min);
  border: 0;
  background: none;
  color: var(--verd);
  font-size: var(--fs-subhead);
  cursor: pointer;
}

.login-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 2px;
}

/* 验证码：左图右输入框 */
.cap-row {
  display: flex;
  gap: 8px;
  align-items: stretch;
}
.cap-img {
  flex: 0 0 128px;
  min-height: 44px;
  padding: 0;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
  overflow: hidden;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}
.cap-img:disabled {
  opacity: 0.6;
  cursor: default;
}
.cap-img img {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}
.cap-ph {
  font-size: var(--fs-subhead);
  color: var(--tx-2);
}
.cap-inp {
  flex: 1 1 auto;
  min-width: 0;
}

.login-note {
  margin: 4px 0 0;
  font-size: var(--fs-subhead);
  line-height: 1.5;
  color: var(--tx-3);
}

/* 访问保护：三档按钮直选 + 额度进度条，说明与数值均为正常字号正文。 */
.risk-controls { font-size: var(--fs-subhead); line-height: 1.5; color: var(--tx-1); }
.risk-row { flex-wrap: wrap; }
.risk-modes { display: flex; flex: 0 0 auto; gap: 4px; padding: 4px; border: 1px solid var(--bd); border-radius: var(--r-m); background: var(--bg-2); }
.risk-mode-btn {
  min-width: 64px; min-height: 44px; padding: 0 14px;
  border: 1px solid transparent; border-radius: var(--r-m);
  background: none; color: var(--tx-2);
  font-size: var(--fs-subhead); font-weight: 600; cursor: pointer;
}
.risk-mode-btn.is-on { background: var(--ac-dim); border-color: var(--ac-line); color: var(--verd); font-weight: 600; }
.risk-mode-btn:focus-visible { outline: 2px solid var(--verd); outline-offset: -2px; }
.risk-mode-btn:disabled { opacity: 0.6; cursor: default; }
.risk-desc { margin: 6px 14px 0; color: var(--tx-2); overflow-wrap: anywhere; }
.risk-status { display: flex; flex-direction: column; gap: 2px; padding: 4px 14px 0; }
.risk-status p { margin: 0; font-size: var(--fs-subhead); color: var(--tx-3); overflow-wrap: anywhere; }
.risk-text { margin: 0; overflow-wrap: anywhere; }
.risk-text p { margin: 0; }
.risk-quota { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px 12px; margin: 8px 14px 12px; }
.quota-head { display: flex; justify-content: space-between; gap: 6px; color: var(--tx-2); }
.quota-bar { height: 4px; margin-top: 5px; border-radius: 2px; background: var(--bg-3); overflow: hidden; }
.quota-fill { height: 100%; border-radius: 2px; background: var(--ok); transition: width var(--t-fast) var(--ease); }
.quota-fill.is-warn { background: var(--lamp); }
.quota-fill.is-danger { background: var(--err-text); }
.risk-controls .warn-box { margin: 8px 14px; }
.btn-row { display: flex; flex-wrap: wrap; padding: 0 14px 12px; }
.row { flex-wrap: wrap; }
@media (max-width: 480px) {
  .risk-quota { grid-template-columns: 1fr; }
  .risk-status { align-items: stretch; }
}
</style>
