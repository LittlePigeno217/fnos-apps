<script setup>
/**
 * 标题翻译 — 把日文片名译成中文，显示在详情页标题下方。
 *
 * 为什么是「按钮触发」而不是自动翻
 * -------------------------------
 * 详情页本身要秒开（缓存命中），翻译是一次额外网络调用（0.3-3 秒）。
 * 用户很多时候只是想看种子，不该为每条详情都付这个代价。
 * 所以详情页标题旁放一个「译」按钮，点了才翻，翻完按原文缓存。
 *
 * 这里只配置「用哪个来源翻」，不负责翻本身。
 * 默认用 MyMemory 免费接口（无需注册）；百度翻译免费额度够个人用，需注册后
 * 手动填 APP ID 和密钥（界面提供快捷打开官网的链接）；也可继续用自定义
 * OpenAI 兼容接口（本机网关等）。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import { useDirty } from './useDirty'

const loading = ref(true)
const saving = ref(false)
const testing = ref(false)
const testResult = ref(null)

const form = ref({
  enabled: true,
  provider: 'mymemory',
  base_url: '',
  model: '',
  timeout: 40,
  api_key: '',
  mymemory_emails: [],
  baidu_appid: '',
  baidu_secret: '',
})

/** 密钥是否已配置（决定 placeholder 文案，绝不回显真密钥） */
const hasKey = ref(false)
const keyMask = ref('')
const hasBaiduSecret = ref(false)
const baiduMask = ref('')
const usage = ref(null)

const usagePct = computed(() => {
  const u = usage.value
  if (!u || !u.limit) return 0
  return Math.min(100, Math.round((Number(u.chars || 0) / Number(u.limit)) * 100))
})

/** 邮箱列表里每条的占比（用于「今日用量」每行小进度条） */
function itemPct(it) {
  if (!it || !it.limit) return 0
  return Math.min(100, Math.round((Number(it.chars || 0) / Number(it.limit)) * 100))
}

onMounted(load)

/** 去掉空行，保持填写顺序 */
function cleanEmails() {
  return (form.value.mymemory_emails || []).map((e) => String(e || '').trim()).filter(Boolean)
}

function addEmail() {
  if (form.value.mymemory_emails.length >= 20) return
  form.value.mymemory_emails.push('')
}

function removeEmail(i) {
  form.value.mymemory_emails.splice(i, 1)
}

const { dirty, markSaved } = useDirty(() => form.value)

/** 当前来源是否填齐了必填项（决定「测试翻译」按钮能否点击） */
const canTest = computed(() => {
  const f = form.value
  if (f.provider === 'mymemory') return true
  if (f.provider === 'baidu') {
    return !!f.baidu_appid.trim() && (!!f.baidu_secret || hasBaiduSecret.value)
  }
  return !!f.base_url && !!f.model
})

async function load() {
  loading.value = true
  try {
    const d = await api.translateCfg()
    form.value = {
      enabled: !!d.enabled,
      provider: d.provider || 'mymemory',
      base_url: d.base_url || '',
      model: d.model || '',
      timeout: d.timeout || 40,
      api_key: '',
      mymemory_emails:
        Array.isArray(d.mymemory_emails) && d.mymemory_emails.length
          ? [...d.mymemory_emails]
          : d.mymemory_email
            ? [d.mymemory_email]
            : [],
      baidu_appid: d.baidu_appid || '',
      baidu_secret: '',
    }
    hasKey.value = !!d.has_api_key
    keyMask.value = d.api_key_mask || ''
    hasBaiduSecret.value = !!d.has_baidu_secret
    baiduMask.value = d.baidu_secret_mask || ''
    usage.value = d.usage || usage.value
    markSaved()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    // 密钥字段空串 = 不改动已保存的值（见后端 save_config）
    const d = await api.saveTranslateCfg({
      enabled: form.value.enabled,
      provider: form.value.provider,
      base_url: form.value.base_url,
      model: form.value.model,
      timeout: form.value.timeout,
      api_key: form.value.api_key,
      mymemory_emails: cleanEmails(),
      baidu_appid: form.value.baidu_appid,
      baidu_secret: form.value.baidu_secret,
    })
    hasKey.value = !!d.has_api_key
    keyMask.value = d.api_key_mask || ''
    hasBaiduSecret.value = !!d.has_baidu_secret
    baiduMask.value = d.baidu_secret_mask || ''
    usage.value = d.usage || usage.value
    form.value.api_key = ''
    form.value.baidu_secret = ''
    markSaved()
    toast('已保存', 'ok')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

async function clearKey() {
  if (!hasKey.value) return
  saving.value = true
  try {
    const d = await api.saveTranslateCfg({
      enabled: form.value.enabled,
      provider: form.value.provider,
      base_url: form.value.base_url,
      model: form.value.model,
      timeout: form.value.timeout,
      api_key: '__CLEAR__',
      mymemory_emails: cleanEmails(),
      baidu_appid: form.value.baidu_appid,
      baidu_secret: form.value.baidu_secret,
    })
    hasKey.value = !!d.has_api_key
    keyMask.value = d.api_key_mask || ''
    hasBaiduSecret.value = !!d.has_baidu_secret
    baiduMask.value = d.baidu_secret_mask || ''
    usage.value = d.usage || usage.value
    toast('已清除 API Key', 'ok')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

async function clearBaiduSecret() {
  if (!hasBaiduSecret.value) return
  saving.value = true
  try {
    const d = await api.saveTranslateCfg({
      enabled: form.value.enabled,
      provider: form.value.provider,
      base_url: form.value.base_url,
      model: form.value.model,
      timeout: form.value.timeout,
      api_key: form.value.api_key,
      mymemory_emails: cleanEmails(),
      baidu_appid: form.value.baidu_appid,
      baidu_secret: '__CLEAR__',
    })
    hasKey.value = !!d.has_api_key
    keyMask.value = d.api_key_mask || ''
    hasBaiduSecret.value = !!d.has_baidu_secret
    baiduMask.value = d.baidu_secret_mask || ''
    usage.value = d.usage || usage.value
    toast('已清除百度密钥', 'ok')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

async function test() {
  testing.value = true
  testResult.value = null
  try {
    const d = await api.testTranslate({
      provider: form.value.provider,
      base_url: form.value.base_url,
      model: form.value.model,
      timeout: form.value.timeout,
      api_key: form.value.api_key || undefined,
      mymemory_emails: cleanEmails(),
      baidu_appid: form.value.baidu_appid || undefined,
      baidu_secret: form.value.baidu_secret || undefined,
    })
    testResult.value = d.ok
      ? { ok: true, text: `成功 · ${d.ms}ms · ${d.zh}` }
      : { ok: false, text: d.error || '失败' }
  } catch (e) {
    testResult.value = { ok: false, text: e.message }
  } finally {
    testing.value = false
    // 测试翻译会用掉站点额度，顺手刷新今日用量。
    api.translateCfg().then((d) => { usage.value = d.usage || usage.value }).catch(() => {})
  }
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <section class="sec">
        <div class="sec-title">标题翻译</div>

        <div class="card">
          <label class="switch-row">
            <input v-model="form.enabled" type="checkbox" />
            <span class="switch-text">
              <span class="switch-label">启用翻译</span>
              <span class="switch-hint">关闭后详情页的「译成中文」按钮不可用</span>
            </span>
          </label>
        </div>

        <div class="note">
          详情页标题是 javdb 的日文原名（javdb 没有中文译名）。
          开启后打开详情会自动翻成中文，不需要手动点；<br />
          译文按原文缓存，同一部片再看不用重翻。
        </div>
      </section>

      <section class="sec">
        <div class="sec-title">翻译来源</div>

        <div class="card">
          <div class="prov-list">
            <label class="prov-opt" :class="{ on: form.provider === 'mymemory' }">
              <input v-model="form.provider" type="radio" value="mymemory" />
              <span class="prov-text">
                <span class="prov-name">MyMemory 免费翻译 <em class="prov-tag free">无需注册</em></span>
                <span class="prov-hint">免费使用，不填邮箱每天约 5000 字；填邮箱每个每天 5 万字，可加多个邮箱轮流用。</span>
              </span>
            </label>
            <label class="prov-opt" :class="{ on: form.provider === 'baidu' }">
              <input v-model="form.provider" type="radio" value="baidu" />
              <span class="prov-text">
                <span class="prov-name">百度翻译 <em class="prov-tag free">免费额度</em></span>
                <span class="prov-hint">国内直连稳定；需注册后手动填 APP ID 与密钥，标准版免费。</span>
              </span>
            </label>
            <label class="prov-opt" :class="{ on: form.provider === 'llm' }">
              <input v-model="form.provider" type="radio" value="llm" />
              <span class="prov-text">
                <span class="prov-name">自定义接口（OpenAI 兼容）</span>
                <span class="prov-hint">本机网关或其它大模型接口，按原有方式配置。</span>
              </span>
            </label>
          </div>

          <div v-if="form.provider === 'mymemory' && usage" class="usage-row">
            <div class="usage-head">
              <span>今日已翻译 {{ usage.chars }} 字</span>
              <span>免费额度 {{ usage.limit }} 字</span>
            </div>
            <div class="usage-track"><span class="usage-fill" :style="{ width: usagePct + '%' }"></span></div>
            <div v-if="usage.items && usage.items.length" class="usage-items">
              <div v-for="(it, i) in usage.items" :key="i" class="usage-item">
                <div class="usage-item-head">
                  <span class="usage-item-name">{{ it.email || '不填邮箱（匿名）' }}</span>
                  <span class="usage-item-num">{{ it.chars }} / {{ it.limit }}</span>
                </div>
                <div class="usage-track is-thin">
                  <span class="usage-fill" :style="{ width: itemPct(it) + '%' }"></span>
                </div>
              </div>
            </div>
            <span class="usage-hint">按 MyMemory 的口径统计：提交给接口的原文字符数，每个邮箱单独计，每天自动清零。</span>
          </div>
        </div>
      </section>

      <section class="sec">
        <div class="sec-title">接口</div>

        <div class="card">
          <template v-if="form.provider === 'mymemory'">
            <div class="field">
              <label class="field-label">邮箱（可选，可加多个）</label>
              <div v-for="(e, i) in form.mymemory_emails" :key="i" class="mail-row">
                <input
                  v-model="form.mymemory_emails[i]"
                  class="inp"
                  type="email"
                  placeholder="name@example.com"
                  autocapitalize="off"
                  autocorrect="off"
                  spellcheck="false"
                />
                <button type="button" class="mail-del" aria-label="删除这个邮箱" @click="removeEmail(i)">删</button>
              </div>
              <button
                v-if="form.mymemory_emails.length < 20"
                type="button"
                class="mail-add"
                @click="addEmail"
              >＋ 添加邮箱</button>
              <span class="field-hint">
                每个邮箱每天 5 万字，按从上到下的顺序用，前一个用完自动换下一个；不填就按匿名每天 5000 字。
              </span>
              <a class="prov-link" href="https://mymemory.translated.net/" target="_blank" rel="noopener noreferrer">
                打开 MyMemory 官网 ↗
              </a>
            </div>
          </template>

          <template v-else-if="form.provider === 'baidu'">
            <div class="field">
              <div class="field-head">
                <label class="field-label">APP ID</label>
                <a class="prov-link" href="https://fanyi-api.baidu.com/choose" target="_blank" rel="noopener noreferrer">
                  打开百度翻译开放平台获取 ↗
                </a>
              </div>
              <input
                v-model="form.baidu_appid"
                class="inp"
                type="text"
                placeholder="在开发者信息页复制 APP ID"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <span class="field-hint">
                打开上面的网址 → 选择「通用文本翻译」开通 → 创建应用后在「开发者信息」查看 APP ID 和密钥，回来手动填写并保存。
              </span>
            </div>

            <div class="field">
              <label class="field-label">密钥</label>
              <input
                v-model="form.baidu_secret"
                class="inp"
                type="password"
                :placeholder="hasBaiduSecret ? `已配置 ${baiduMask}（留空不改）` : '未配置'"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <span class="field-hint">加密存在本地数据库，界面只显示掩码。</span>
              <button v-if="hasBaiduSecret" class="btn-clear" @click="clearBaiduSecret">清除已保存的密钥</button>
            </div>
          </template>

          <template v-else>
            <div class="field">
              <label class="field-label">接口地址</label>
              <input
                v-model="form.base_url"
                class="inp"
                type="text"
                placeholder="http://192.168.1.100:3065/v1"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <span class="field-hint">
                兼容 OpenAI 的 /v1 地址，填到 /v1，不要带 /chat/completions。
              </span>
            </div>

            <div class="field">
              <label class="field-label">模型</label>
              <input
                v-model="form.model"
                class="inp"
                type="text"
                placeholder="main-fast"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <span class="field-hint">
                建议用快模型（main-fast 实测 1-3 秒/条）。带思考的模型会慢很多。
              </span>
            </div>

            <div class="field">
              <label class="field-label">API Key</label>
              <input
                v-model="form.api_key"
                class="inp"
                type="password"
                :placeholder="hasKey ? `已配置 ${keyMask}（留空不改）` : '未配置'"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <span class="field-hint">
                加密存在本地数据库，界面只显示掩码。本机网关若不校验 key 可留空。
              </span>
              <button v-if="hasKey" class="btn-clear" @click="clearKey">清除已保存的 Key</button>
            </div>
          </template>

          <div class="field">
            <label class="field-label">超时（秒）</label>
            <input v-model.number="form.timeout" class="inp" type="number" min="5" max="120" />
          </div>

          <div class="field">
            <button class="btn-test" :disabled="testing || !canTest" @click="test">
              {{ testing ? '测试中…' : '测试翻译' }}
            </button>
            <div v-if="testResult" class="test-result" :class="testResult.ok ? 'is-ok' : 'is-err'">
              {{ testResult.ok ? '✓' : '✗' }} {{ testResult.text }}
            </div>
          </div>
        </div>
      </section>

      <div class="save-bar" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn btn-primary btn-block" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '保存设置' }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.panel {
  padding-bottom: 20px;
}

.sec {
  margin-bottom: 12px;
}
.sec-title {
  padding: 0 2px 5px;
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
  min-height: 42px;
  padding: 9px 14px;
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
}

.prov-list {
  display: flex;
  flex-direction: column;
}
.prov-opt {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 11px 14px;
  border-bottom: 1px solid var(--bd);
  cursor: pointer;
}
.prov-opt:last-child {
  border-bottom: none;
}
.prov-opt.on {
  background: var(--bg-1);
}
.prov-opt input {
  width: 18px;
  height: 18px;
  margin-top: 1px;
  accent-color: var(--ac);
  flex: none;
}
.prov-text {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.prov-name {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--tx-1);
}
.prov-tag {
  font-style: normal;
  font-size: var(--fs-caption2);
  font-weight: 600;
  padding: 1px 6px;
  border-radius: 999px;
  background: var(--ac-soft, rgba(0, 122, 255, 0.12));
  color: var(--ac);
}
.prov-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.45;
}

.usage-row {
  display: flex;
  flex-direction: column;
  gap: 7px;
  padding: 12px 14px;
  border-top: 1px solid var(--bd);
}
.usage-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: var(--fs-caption2);
  color: var(--tx-2);
}
.usage-track {
  height: 6px;
  border-radius: 999px;
  background: var(--bd-soft, var(--bd));
  overflow: hidden;
}
.usage-fill {
  display: block;
  height: 100%;
  border-radius: 999px;
  background: var(--ac);
}
.usage-items {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-top: 2px;
}
.usage-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.usage-item-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: var(--fs-caption2);
  color: var(--tx-3);
}
.usage-item-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.usage-item-num {
  flex: none;
  font-variant-numeric: tabular-nums;
}
.usage-track.is-thin {
  height: 4px;
}
.usage-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.45;
}

.mail-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.mail-row .inp {
  flex: 1;
  min-width: 0;
}
.mail-del {
  flex: none;
  min-height: var(--touch-min, 44px);
  padding: 0 10px;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
  background: transparent;
  border-radius: var(--r-m);
}
.mail-add {
  align-self: flex-start;
  min-height: var(--touch-min, 44px);
  padding: 0 2px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--ac);
  background: transparent;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 9px 14px;
  border-bottom: 1px solid var(--bd);
}
.field:last-child {
  border-bottom: none;
}
.field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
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
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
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

.prov-link {
  align-self: flex-start;
  font-size: var(--fs-caption2);
  font-weight: 600;
  color: var(--ac);
  text-decoration: none;
  padding: 4px 0;
}
.prov-link:hover {
  text-decoration: underline;
}

.btn-clear {
  align-self: flex-start;
  padding: 0;
  font-size: var(--fs-caption2);
  color: var(--danger, #ff453a);
  background: transparent;
}

.btn-test {
  min-height: var(--touch-min, 44px);
  border-radius: var(--r-m);
  background: var(--bg-3);
  color: var(--ac);
  font-size: var(--fs-body);
  font-weight: 600;
}
.btn-test:disabled {
  opacity: 0.4;
}

.test-result {
  margin-top: 8px;
  font-size: var(--fs-footnote);
  line-height: 1.5;
}
.test-result.is-ok {
  color: var(--ok);
}
.test-result.is-err {
  color: var(--danger, #ff453a);
  word-break: break-all;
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

.loading-row {
  display: flex;
  justify-content: center;
  padding: 48px 0;
}
</style>
