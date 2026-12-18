<script setup>
/**
 * 网络代理 — 提供代理地址，由各站点自己决定是否使用。
 *
 * ⚠️ 这里**不是**「一键全站走代理」。
 *    全局只提供地址资源；某个站走不走代理，由那个站的「走代理访问」开关决定。
 *    这样内网能直连的站不会被拖慢，需要梯子的站也不会直连超时。
 *
 * 解析优先级（backend/services/siteconfig.py::_proxy_url_for）：
 *   站点 proxy=False        → 直连
 *   站点 proxy_url 有值     → 用它（个别站走另一条线）
 *   站点 proxy=True + 全局  → 用全局地址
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
  url: '',
  no_proxy: 'localhost,127.0.0.1,172.16.0.0/12,192.168.0.0/16',
})

const { dirty, markSaved } = useDirty(() => form.value)

onMounted(load)

async function load() {
  loading.value = true
  try {
    const d = await api.proxy()
    form.value = {
      url: d.url || '',
      no_proxy: d.no_proxy || '',
    }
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
    await api.saveProxy(form.value)
    markSaved()
    toast('已保存', 'ok')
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
    const d = await api.testProxy(form.value.url)
    testResult.value = d.ok
      ? { ok: true, text: `连接成功 · ${d.ms}ms` }
      : { ok: false, text: d.error || '连接失败' }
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
        <div class="sec-title">代理设置</div>

        <div class="card">
          <div class="field">
            <label class="field-label">代理地址</label>
            <input
              v-model="form.url"
              class="inp"
              type="text"
              placeholder="http://192.168.1.100:7890"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">
              支持 http:// 和 socks5:// 两种。填到端口，不带路径。
            </span>
          </div>

          <div class="field">
            <label class="field-label">不走代理的地址</label>
            <input
              v-model="form.no_proxy"
              class="inp"
              type="text"
              placeholder="localhost,127.0.0.1"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">
              多个地址用逗号分隔，这些请求直接连，不走代理。
            </span>
          </div>

          <div class="field">
            <button class="btn-test" :disabled="testing || !form.url" @click="test">
              {{ testing ? '连接中…' : '测试代理' }}
            </button>
            <div
              v-if="testResult"
              class="test-result"
              :class="testResult.ok ? 'is-ok' : 'is-err'"
            >
              {{ testResult.ok ? '✓' : '✗' }} {{ testResult.text }}
            </div>
          </div>
        </div>

        <div class="note">
          这里只提供代理地址，不会让所有站点都走代理。<br />
          哪个站需要，去「PT 站点」里给它勾上「走代理访问」。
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
  border-bottom: 1px solid var(--bd);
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