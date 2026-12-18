<script setup>
/**
 * JavDB 与运行 — 登录态、代理、缓存。
 *
 * 契约：/api/bootstrap 的 javdb 字段 + /api/cache/clean
 */
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { api, imgUrl } from '../api'
import { store, toast } from '../store'

const emit = defineEmits(['back'])
const loading = ref(true)
const auth = ref({ ok: false, message: '' })
const cacheSize = ref('—')
const cleaning = ref(false)
const javdbProxy = ref(false)
const proxyUrl = ref('')

onMounted(load)

async function load() {
  loading.value = true
  stopCachePoll()
  cacheTries = 0
  try {
    const d = await api.bootstrap()
    auth.value = d.javdb?.auth || { ok: false, message: '未检测' }
    store.javdb = d.javdb || store.javdb
    loadCacheSize()
    const s = await api.javdbSettings()
    javdbProxy.value = !!s.proxy
    proxyUrl.value = s.proxy_url || ''
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

/**
 * 缓存占用：/api/cache 给的是快照；pending=true 表示后台还在扫描，稍后再拉一次。
 * 最多补拉 8 次（约 12 秒，与缓存面板对齐），组件卸载时清掉定时器，避免泄漏。
 */
let cacheTimer = null
let cacheTries = 0
function stopCachePoll() {
  if (cacheTimer) {
    clearTimeout(cacheTimer)
    cacheTimer = null
  }
}
async function loadCacheSize() {
  try {
    const c = await api.cache()
    cacheSize.value = c.status?.size_text || '—'
    if (c.status?.pending && cacheTries < 8) {
      stopCachePoll()
      cacheTimer = setTimeout(() => {
        cacheTimer = null
        cacheTries++
        loadCacheSize()
      }, 1500)
    } else {
      stopCachePoll()
    }
  } catch {
    /* 静默：占用读不到不影响本页 */
  }
}
onBeforeUnmount(stopCachePoll)

/* ---------- 账号密码 + 验证码登录 ---------- */
const showLogin = ref(false)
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

async function cleanCache() {
  cleaning.value = true
  try {
    const d = await api.cleanCache()
    // 后端返回 files（淘汰文件数）/ freed（字节）/ freed_text；兼容旧的 cleared/cleaned
    const n = Number(d?.files ?? d?.cleaned ?? d?.cleared ?? 0)
    toast(n > 0 ? `已清理 ${n} 个文件` : (d?.message || '缓存未超上限，无需清理'), 'ok')
    await load()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    cleaning.value = false
  }
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <div class="sec">
        <div class="sec-title">JavDB 登录态</div>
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
              <button class="btn btn-ghost btn-sm" :disabled="loginBusy" @click="cancelLogin">
                取消
              </button>
              <button
                class="btn btn-primary btn-sm"
                :disabled="!canLogin"
                @click="doLogin"
              >
                <span v-if="loginBusy" class="spinner spinner-sm" />
                {{ loginBusy ? '登录中…' : '登录' }}
              </button>
            </div>

            <p class="login-note">
              先点「获取验证码」，填好账号密码和验证码再点「登录」。
              官网验证码 5 分钟有效、一次性，点图可换一张。
              密码只在本次请求里使用，服务端不保存、不写日志；
              持久化的只有网页会话 cookie，存在 NAS 应用数据目录，升级不会丢。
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

      <div class="sec">
        <div class="sec-title">缓存</div>
        <div class="card">
          <div class="row">
            <span class="row-label">
              缓存占用
              <span class="row-hint">{{ cacheSize }}</span>
            </span>
            <button class="btn btn-ghost btn-sm" :disabled="cleaning" @click="cleanCache">
              {{ cleaning ? '清理中…' : '清理' }}
            </button>
          </div>
          <p class="note">
            这里是快速容量治理：缓存超过上限时淘汰最旧的图片和刮削中间文件，数据库不动。
            要改缓存上限、换图片目录或彻底清空，请到「设置 → 缓存」。
          </p>
        </div>
      </div>

      <div class="note">
        登录态优先用官网网页会话 cookie，保存在 NAS 应用数据目录，升级不会丢。
        不需要在命令行执行 javdb auth login；命令行账号只作备用通道。
        如果提示「账号被临时封禁」，是访问过于频繁被判异常抓取，
        等解封即可，期间不要反复重试。
      </div>
    </template>
  </div>
</template>

<style scoped>
.panel { padding: 4px 0 24px; }
.sec { margin-bottom: 12px; }
.sec-title {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 2px 6px;
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-3);
}
.sec-title::before {
  content: "";
  flex: none;
  width: 3px;
  height: 12px;
  border-radius: 2px;
  background: var(--ac);
}
.sec-title::after {
  content: "";
  flex: 1;
  height: 1px;
  background: var(--bd);
}
.card { background: var(--bg-2); border-radius: var(--r-l); overflow: hidden; }
.row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 42px;
  padding: 9px 14px;
  border-bottom: 1px solid var(--bd);
  font-size: var(--fs-body);
}
.row:last-child { border-bottom: none; }
.row-label { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 3px; }
.row-hint { font-size: var(--fs-caption2); color: var(--tx-4); font-weight: 400; }

.status-line {
  display: flex;
  align-items: center;
  gap: 7px;
  font-weight: 600;
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}
.dot.on { background: var(--ok); }
.dot.off { background: var(--tx-4); } /* 未登录/失效 = 中性，与设置总览一致 */

.warn-box {
  margin: 0 14px 12px;
  padding: 10px 12px;
  border-radius: var(--r-s);
  background: var(--warn-dim);
  color: var(--warn);
  font-size: var(--fs-caption1);
  line-height: 1.5;
}

/* 登录失败等错误态：朱色语义（与全站 .errbar 同一套 --err-dim / --err） */
.err-box {
  margin: 0 14px 12px;
  padding: 10px 12px;
  border-radius: var(--r-s);
  background: var(--err-dim);
  border-left: 2px solid var(--err);
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  line-height: 1.5;
}

.note {
  padding: 11px 13px;
  border-radius: var(--r-m);
  background: var(--bg-2);
  font-size: var(--fs-caption1);
  line-height: 1.55;
  color: var(--tx-3);
}

/* ---------- 账号密码登录 ---------- */
.login-entry {
  border-top: 1px solid var(--line);
}

.login-form {
  padding: 9px 14px 14px;
  border-top: 1px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 9px;
}

.inp {
  width: 100%;
  min-height: 44px; /* iOS HIG 触控最小尺寸 */
  padding: 0 12px;
  border: 1px solid var(--line);
  border-radius: var(--r-s);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-body);
  -webkit-appearance: none;
  appearance: none;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.inp:focus {
  border-color: var(--verd);
}
.inp:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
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
  color: var(--ac);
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
  border: 1px solid var(--line);
  border-radius: var(--r-s);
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
  color: var(--ac);
}
.cap-inp {
  flex: 1 1 auto;
  min-width: 0;
}

.spinner-sm {
  width: 12px;
  height: 12px;
  margin-right: 5px;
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
