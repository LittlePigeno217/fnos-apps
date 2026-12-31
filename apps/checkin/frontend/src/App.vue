<template>
  <div class="page">
    <header class="topbar">
      <div class="brand">
        <div class="logo">签</div>
        <h1>自用签到</h1>
      </div>
      <div class="meta">
        <span class="version">v{{ version }}</span>
        <span class="stage">Python + Vue3 骨架</span>
      </div>
    </header>

    <main class="content">
      <section class="card site-card">
        <div class="card-head">
          <div class="site-title">
            <span class="site-badge">恩</span>
            <h2>恩山无线论坛</h2>
          </div>
          <span class="pill" :class="checkedInToday ? 'pill-ok' : (configured ? 'pill-idle' : 'pill-idle')">
            {{ checkedInToday ? '今日已领' : (configured ? '已配置' : '待配置') }}
          </span>
        </div>

        <p class="rule">每日登录即送 1 积分，签到结果以积分日志为准。</p>

        <div class="mode-tabs" role="tablist" aria-label="登录方式">
          <button type="button" role="tab" :aria-selected="mode === 'password'" :class="{ active: mode === 'password' }" @click="mode = 'password'">
            账号密码登录
          </button>
          <button type="button" role="tab" :aria-selected="mode === 'cookie'" :class="{ active: mode === 'cookie' }" @click="mode = 'cookie'">
            使用 Cookie
          </button>
        </div>

        <div v-if="mode === 'password'" class="form-grid">
          <label class="field">
            <span>用户名</span>
            <input v-model.trim="form.username" type="text" autocomplete="username" placeholder="恩山论坛用户名" />
          </label>
          <label class="field">
            <span>密码</span>
            <input v-model="form.password" type="password" autocomplete="current-password"
                   :placeholder="existingPassword ? '已保存，留空保持不变' : '恩山论坛密码'" />
          </label>
        </div>

        <div v-else class="form-grid">
          <label class="field">
            <span>Cookie</span>
            <textarea v-model="form.cookie" rows="3"
                      :placeholder="existingCookie ? '已保存，留空保持不变' : '从浏览器复制的恩山 Cookie'"></textarea>
          </label>
        </div>

        <div class="actions">
          <button type="button" class="btn btn-primary" aria-label="保存配置" :disabled="busy" @click="save">保存配置</button>
          <button type="button" class="btn" aria-label="测试连接" :disabled="busy" @click="test">测试连接</button>
          <button type="button" class="btn btn-accent" aria-label="立即签到" :disabled="busy" @click="run">立即签到</button>
        </div>

        <div v-if="result" class="result" :class="resultClass" role="status" aria-live="polite">
          <div class="result-main">
            <strong>{{ result.status }}</strong>
            <span v-if="result.reward_value > 0" class="reward">+{{ result.reward_value }} 积分</span>
            <span v-if="result.hold_value !== null && result.hold_value !== undefined" class="hold">
              当前积分 {{ result.hold_value }}
            </span>
          </div>
          <p class="result-message">{{ result.message }}</p>
          <p v-if="result.credit_log" class="result-log">{{ result.credit_log }}</p>
        </div>

        <div v-if="error" class="error" role="alert">{{ error }}</div>
      </section>

      <section class="card pending-card">
        <div class="card-head">
          <h2>分批迁移进度</h2>
        </div>
        <ul class="pending-list">
          <li v-for="item in pending" :key="item">{{ item }}</li>
        </ul>
      </section>
    </main>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { getConfig, getStatus, runRightForum, saveRightForum, testRightForum } from './api'

const version = ref('2.1.7')
const configured = ref(false)
const pending = ref(['易破解', '定时与补签', '签到历史', '飞书通知', '应用内热更新'])
const mode = ref('password')
const busy = ref(false)
const error = ref('')
const result = ref(null)
const checkedInToday = ref(false)
const form = reactive({ username: '', password: '', cookie: '' })
const existingPassword = ref(false)
const existingCookie = ref(false)

const resultClass = computed(() => {
  if (!result.value) return ''
  if (result.value.status === '执行失败') return 'result-fail'
  if (result.value.status === '签到成功' || result.value.status === '今日已签到') return 'result-ok'
  return 'result-info'
})

function applyConfig(data) {
  configured.value = Boolean(data?.sites?.right_forum?.accounts?.length)
  const acc = data?.sites?.right_forum?.accounts?.[0] || {}
  form.username = acc.username || ''
  existingPassword.value = Boolean(acc.has_password)
  existingCookie.value = Boolean(acc.has_cookie)
  if (acc.has_cookie) mode.value = 'cookie'
  const today = new Date().toISOString().slice(0, 10)
  checkedInToday.value = acc.last_login_date === today
}

async function load() {
  try {
    const [status, cfg] = await Promise.all([getStatus(), getConfig()])
    version.value = status.version || version.value
    pending.value = status.pending || pending.value
    applyConfig(cfg)
  } catch (e) {
    error.value = e.message
  }
}

async function save() {
  if (mode.value === 'password') {
    if (!form.username || (!form.password && !existingPassword.value)) {
      error.value = '账号信息不能为空，请填写用户名和密码。'
      return
    }
  } else if (!form.cookie && !existingCookie.value) {
    error.value = '账号信息不能为空，请填写 Cookie。'
    return
  }
  busy.value = true
  error.value = ''
  result.value = null
  try {
    const payload = {
      enabled: true,
      accounts: [{
        id: 'a1',
        username: form.username,
        password: form.password,
        cookie: mode.value === 'cookie' ? form.cookie : '',
      }],
    }
    const cfg = await saveRightForum(payload)
    form.password = ''
    form.cookie = ''
    applyConfig(cfg)
    result.value = { status: '保存成功', message: '恩山凭据已加密保存。', reward_value: 0, hold_value: null }
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

async function test() {
  if (!configured.value) {
    error.value = '该站点还没有账号，请先保存恩山凭据。'
    return
  }
  busy.value = true
  error.value = ''
  result.value = null
  try {
    result.value = await testRightForum({})
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

async function run() {
  if (!configured.value) {
    error.value = '该站点还没有账号，请先保存恩山凭据。'
    return
  }
  busy.value = true
  error.value = ''
  result.value = null
  try {
    result.value = await runRightForum({})
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

onMounted(load)
</script>
