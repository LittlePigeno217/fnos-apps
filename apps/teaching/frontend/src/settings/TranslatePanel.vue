<script setup>
/**
 * 标题翻译 — 把日文片名译成中文，显示在详情页标题下方。
 *
 * 为什么是「按钮触发」而不是自动翻
 * -------------------------------
 * 详情页本身要秒开（缓存命中），翻译是一次额外 LLM 调用（1-3 秒）。
 * 用户很多时候只是想看种子，不该为每条详情都付这个代价。
 * 所以详情页标题旁放一个「译」按钮，点了才翻，翻完按原文缓存。
 *
 * 这里只配置「用哪个接口翻」，不负责翻本身。
 */
import { ref, onMounted } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import { useDirty } from './useDirty'

const loading = ref(true)
const saving = ref(false)
const testing = ref(false)
const testResult = ref(null)

const form = ref({
  enabled: true,
  base_url: '',
  model: '',
  timeout: 40,
  api_key: '',
})

/** key 是否已配置（决定 placeholder 文案，绝不回显真 key） */
const hasKey = ref(false)
const keyMask = ref('')

onMounted(load)

const { dirty, markSaved } = useDirty(() => form.value)

async function load() {
  loading.value = true
  try {
    const d = await api.translateCfg()
    form.value = {
      enabled: !!d.enabled,
      base_url: d.base_url || '',
      model: d.model || '',
      timeout: d.timeout || 40,
      api_key: '',
    }
    hasKey.value = !!d.has_api_key
    keyMask.value = d.api_key_mask || ''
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
    // api_key 空串 = 不改动已保存的 key（见后端 save_config）
    const d = await api.saveTranslateCfg({
      enabled: form.value.enabled,
      base_url: form.value.base_url,
      model: form.value.model,
      timeout: form.value.timeout,
      api_key: form.value.api_key,
    })
    hasKey.value = !!d.has_api_key
    keyMask.value = d.api_key_mask || ''
    form.value.api_key = ''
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
      base_url: form.value.base_url,
      model: form.value.model,
      timeout: form.value.timeout,
      api_key: '__CLEAR__',
    })
    hasKey.value = !!d.has_api_key
    keyMask.value = d.api_key_mask || ''
    toast('已清除 API Key', 'ok')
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
      base_url: form.value.base_url,
      model: form.value.model,
      timeout: form.value.timeout,
      api_key: form.value.api_key || undefined,
    })
    testResult.value = d.ok
      ? { ok: true, text: `成功 · ${d.ms}ms · ${d.zh}` }
      : { ok: false, text: d.error || '失败' }
  } catch (e) {
    testResult.value = { ok: false, text: e.message }
  } finally {
    testing.value = false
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
          打开详情后点标题旁的「译成中文」，用下面的接口翻成中文，<br />
          译文按原文缓存，同一部片再看不用重翻。
        </div>
      </section>

      <section class="sec">
        <div class="sec-title">接口</div>

        <div class="card">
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

          <div class="field">
            <label class="field-label">超时（秒）</label>
            <input v-model.number="form.timeout" class="inp" type="number" min="5" max="120" />
          </div>

          <div class="field">
            <button class="btn-test" :disabled="testing || !form.base_url || !form.model" @click="test">
              {{ testing ? '测试中…' : '测试翻译' }}
            </button>
            <div v-if="testResult" class="test-result" :class="testResult.ok ? 'is-ok' : 'is-err'">
              {{ testResult.ok ? '✓' : '✗' }} {{ testResult.text }}
            </div>
          </div>
        </div>
      </section>

      <div class="save-bar" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn-save" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '保存' }}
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
</style>