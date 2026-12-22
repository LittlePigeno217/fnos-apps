<script setup>
/**
 * JavDB 与运行 — 登录态与独立代理开关。
 *
 * 契约：/api/bootstrap 的 javdb 字段。缓存占用/容量/清理已统一归 CachePanel。
 */
import { ref, computed, onMounted } from 'vue'
import { api, imgUrl } from '../api'
import { store, toast } from '../store'

const emit = defineEmits(['back'])
const loading = ref(true)
const auth = ref({ ok: false, message: '' })
const javdbProxy = ref(false)
const proxyUrl = ref('')

onMounted(load)

async function load() {
  loading.value = true
  try {
    const d = await api.bootstrap()
    auth.value = d.javdb?.auth || { ok: false, message: '未检测' }
    store.javdb = d.javdb || store.javdb
    const s = await api.javdbSettings()
    void loadCliInfo()
    javdbProxy.value = !!s.proxy
    proxyUrl.value = s.proxy_url || ''
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

/* ---------- 账号密码 + 验证码登录 ---------- */
const showLogin = ref(false)
/** CLI 工具卡：模型列表 / 更新检查 / 账号（只读展示） */
const cliModels = ref([])
const cliAccounts = ref('')
const cliUpdateMsg = ref('')
const cliBusy = ref(false)
const cliChecking = ref(false)

async function loadCliInfo() {
  try {
    const [m, a] = await Promise.all([api.javdbModels().catch(() => null), api.javdbAccounts().catch(() => null)])
    cliModels.value = Array.isArray(m?.data?.models) ? m.data.models : (Array.isArray(m?.models) ? m.models : (Array.isArray(m?.data) ? m.data : []))
    const list = a?.data?.accounts || a?.accounts || []
    cliAccounts.value = list.length ? list.map((x) => x.username || x.name || x.email || '?').join('、') : ''
  } catch { /* 只读展示，失败静默 */ }
}

async function installModel() {
  cliBusy.value = true
  try {
    await api.javdbModelInstall('ddddocr/common-old@r1')
    await loadCliInfo()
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
    if (d.update_available) cliUpdateMsg.value = `有新版 ${d.latest_version || ''}（当前 ${d.current_version || ''}）`
    else cliUpdateMsg.value = `已是最新（${d.current_version || 'v—'}）`
  } catch (e) {
    const msg = String(e.message || e)
    cliUpdateMsg.value = msg.includes('403') ? '暂时查不到（更新源限流，稍后再试）' : '检查失败：' + msg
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
}

async function recheck() {
  loading.value = true
  try {
    const d = await api.check()
    auth.value = d.javdb?.auth || auth.value
    toast(auth.value.ok ? 'JavDB 登录态正常' : 'JavDB 登录态异常', auth.value.ok ? 'ok' : 'warn', 5000)
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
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
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <div class="sec">
        <div class="sec-title" data-anchor="javdb">JavDB 登录态</div>
        <div class="card">
          <div class="row">
            <span class="row-label">
              <span class="status-line">
                <span class="dot" :class="auth.ok ? 'on' : 'off'"></span>
                {{ auth.ok ? '已登录' : '未登录 / 已失效' }}
              </span>
              <span class="row-hint">{{ auth.account || '　' }}</span>
            </span>
            <button class="btn btn-ghost btn-sm" @click="recheck">重新检测</button>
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
              class="btn btn-sm"
              :class="auth.ok ? 'btn-ghost' : 'btn-primary'"
              @click="showLogin = true"
            >
              {{ auth.ok ? '换账号' : '登录' }}
            </button>
          </div>

          <!-- 登录表单 -->
          <div v-else class="login-form">
            <input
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
                @click="doLogin"
              >
                <span v-if="loginBusy" class="spinner spinner-sm" />
                {{ loginBusy ? '登录中…' : '登录' }}
              </button>
            </div>

            <p class="login-note">
              先点「获取验证码」，填好账号密码和验证码再点「登录」。登录一次，网页和备用通道都能用；验证码 5 分钟有效，点图可换；密码不保存、不写日志，只保存登录凭据。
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
        登录态优先用官网网页会话 cookie，存在应用数据目录，升级不丢；提示「账号被临时封禁」时等解封即可，期间不要反复重试。
      </div>

      <!-- JavDB CLI 工具：OCR 模型 / 版本检查 / 当前账号（只读） -->
      <div class="sec">
        <div class="sec-title">JavDB 命令行通道</div>
        <div class="card">
          <div class="row">
            <span class="row-label">
              验证码模型
              <span class="row-hint">{{ cliModels.length ? cliModels.map((m) => m.name || m.id).join('、') : '未安装（登录自动识别验证码用）' }}</span>
            </span>
            <button class="btn btn-ghost btn-sm" :disabled="cliBusy" @click="installModel">
              {{ cliBusy ? '安装中…' : '安装模型' }}
            </button>
          </div>
          <div class="row">
            <span class="row-label">
              通道版本
              <span class="row-hint">{{ cliUpdateMsg || '检查是否需要更新' }}</span>
            </span>
            <button class="btn btn-ghost btn-sm" :disabled="cliChecking" @click="checkCliUpdate">
              {{ cliChecking ? '检查中…' : '检查更新' }}
            </button>
          </div>
          <div class="row">
            <span class="row-label">
              当前账号
              <span class="row-hint">{{ cliAccounts || '　' }}</span>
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
  border-radius: var(--r-l);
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
.row-hint { font-size: var(--fs-caption2); color: var(--tx-4); font-weight: 400; }

.status-line {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: var(--fs-callout);
  font-weight: 600;
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}
.dot.on { background: var(--ok); box-shadow: 0 0 0 3px var(--ok-dim); }
.dot.off { background: var(--tx-4); box-shadow: 0 0 0 3px var(--bg-3); } /* 未登录/失效 = 中性，与设置总览一致 */

/* 提示条与全站错误条同构：左语义色竖线 + 淡色底，文字保持可读 */
.warn-box {
  margin: 0 14px 12px;
  padding: 9px 12px;
  border-radius: var(--r-m);
  border-left: 2px solid var(--lamp);
  background: var(--lamp-dim);
  color: var(--tx-2);
  font-size: var(--fs-caption1);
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
  font-size: var(--fs-caption1);
  line-height: 1.5;
}

.note {
  margin-top: 10px;
  padding: 0 2px;
  font-size: var(--fs-caption1);
  line-height: 1.55;
  color: var(--tx-4);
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
  -webkit-appearance: none;
  appearance: none;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.inp:focus {
  outline: none;
  border-color: var(--verd);
  background: var(--bg-3);
}
.inp:disabled {
  opacity: 0.55;
}
.inp::placeholder {
  color: var(--tx-4);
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
  min-height: 36px;
  border: 0;
  background: none;
  color: var(--verd);
  font-size: var(--fs-caption1);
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
  font-size: var(--fs-caption1);
  color: var(--tx-2);
}
.cap-inp {
  flex: 1 1 auto;
  min-width: 0;
}

.login-note {
  margin: 4px 0 0;
  font-size: var(--fs-caption1);
  line-height: 1.5;
  color: var(--tx-4);
}

/* 触屏：密码显示/隐藏按钮命中区抬到 44px（与主按钮一致） */
@media (pointer: coarse) {
  .pass-eye {
    min-height: var(--touch-min);
  }
}
</style>
