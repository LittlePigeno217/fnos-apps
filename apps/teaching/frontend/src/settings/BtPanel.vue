<script setup>
/**
 * BT 资源源 — 增删改查 + 连通性测试。
 *
 * 契约：/api/bt-sources 返回 {sources: [...], protocols: [{name,label}]}
 * 字段：id / name / protocol / url / apikey / enabled / priority / verifySsl
 */
import { ref, onMounted } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import { useDirty } from './useDirty'

const emit = defineEmits(['back'])
const loading = ref(true)
const saving = ref(false)
const sources = ref([])
const protocols = ref([])
const { dirty, markSaved } = useDirty(() => sources.value)
const testing = ref('')   // 正在测试的源 id（按钮转圈用）

onMounted(load)

async function load() {
  loading.value = true
  try {
    const d = await api.btSources()
    sources.value = d.sources || []
    protocols.value = d.protocols || []
    markSaved()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

function add() {
  sources.value.push({
    id: `src${Date.now()}`,
    name: '',
    protocol: 'jackett',
    url: '',
    apikey: '',
    enabled: true,
    priority: sources.value.length + 1,
    verifySsl: true,
  })
}

function remove(i) {
  sources.value.splice(i, 1)
  // 重排优先级，避免空号
  sources.value.forEach((s, idx) => (s.priority = idx + 1))
}

/**
 * 上移 / 下移。
 *
 * 照原插件 SitesPanel.vue 的做法：调换数组位置后**重排 priority**，
 * 让 priority 始终等于下标 +1。否则用户手改过 priority 之后，
 * 数组顺序和实际搜索顺序就会不一致 —— 面板看着第一，
 * 实际后端按 priority 升序排，可能排到第三。
 */
function move(i, delta) {
  const j = i + delta
  if (j < 0 || j >= sources.value.length) return
  const rows = sources.value
  ;[rows[i], rows[j]] = [rows[j], rows[i]]
  rows.forEach((s, idx) => (s.priority = idx + 1))
}

async function save() {
  // ⚠️ 后端会丢弃「地址非法」的条目（只认 http/https 且要有主机名）。
  //    原实现直接保存，用户点了保存发现源全没了却不知道为什么 ——
  //    实测就是这样：三个源都没填地址，保存后整个列表清空，没有任何提示。
  //    现在保存前先拦一道，把哪些行会被丢说清楚。
  const bad = sources.value
    .map((s, i) => ({ i, s }))
    .filter(({ s }) => {
      const u = String(s.url || '').trim()
      if (!u) return true
      try {
        const p = new URL(u)
        return !(p.protocol === 'http:' || p.protocol === 'https:') || !p.hostname
      } catch {
        return true
      }
    })

  if (bad.length) {
    const rows = bad.map(({ i, s }) => `#${i + 1} ${s.name || '(未命名)'}`).join('、')
    toast(`这些源地址不合法，会被丢弃：${rows}`, 'err', 7000)
    return
  }

  saving.value = true
  try {
    const d = await api.saveBtSources(sources.value)
    sources.value = d.sources || []
    const dropped = Number(d.dropped || 0)
    markSaved()
    toast(dropped > 0 ? `已保存 ${sources.value.length} 个源（${dropped} 条被丢弃）` : `已保存 ${sources.value.length} 个源`, 'ok')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

async function test(src) {
  if (!src.url) {
    toast('先填地址', 'warn')
    return
  }
  testing.value = src.id
  try {
    // ⚠️ 后端现在走**真检索**（Torznab 先试 ?t=caps，再真搜一次），
    //    回的是实际命中条数，不是「HTTP 200 就算通」。
    //    原来只判状态码，用户填个普通网页地址也报 OK，排查半天。
    const d = await api.testBtSource(src)
    if (d.ok) {
      const ms = d.elapsedMs || d.elapsed_ms || 0
      const n = Number(d.count || 0)
      toast(n > 0 ? `连通，命中 ${n} 条（${ms}ms）` : `连通正常（${ms}ms）`, 'ok', 5000)
    } else {
      toast(d.message || '连接失败', 'err', 6000)
    }
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    testing.value = ''
  }
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <div class="sec-title">BT 资源</div>

      <div v-if="!sources.length" class="empty">
        <div class="empty-title">还没有 BT 资源</div>
        <div class="empty-desc">填上 Jackett / Prowlarr 的地址，就能搜 PT 站之外的资源；不填也不影响 PT 下载。</div>
        <button class="btn btn-ghost" @click="add">+ 添加资源</button>
      </div>

      <div v-for="(s, i) in sources" :key="s.id" class="src-card">
        <div class="src-head">
          <span class="src-idx">#{{ i + 1 }}</span>
          <!-- 排序：priority 由数组顺序决定，上移下移最直观（照原插件） -->
          <div class="ord">
            <button
              class="ord-btn"
              :disabled="i === 0"
              aria-label="往前排"
              title="往前排（先搜这个）"
              @click="move(i, -1)"
            >↑</button>
            <button
              class="ord-btn"
              :disabled="i === sources.length - 1"
              aria-label="往后排"
              title="往后排"
              @click="move(i, 1)"
            >↓</button>
          </div>
          <label class="sw-wrap">
            <input v-model="s.enabled" type="checkbox" class="sw" />
          </label>
          <button class="del-btn" @click="remove(i)">删除</button>
        </div>

        <div class="field">
          <span class="field-label">名称</span>
          <input v-model="s.name" class="input" placeholder="例如 Jackett" />
        </div>

        <div class="field">
          <span class="field-label">协议</span>
          <div class="seg">
            <button
              v-for="p in protocols"
              :key="p.name"
              class="seg-btn"
              :class="{ on: s.protocol === p.name }"
              @click="s.protocol = p.name"
            >
              {{ p.label }}
            </button>
          </div>
        </div>

        <div class="field">
          <span class="field-label">搜索顺序</span>
          <input
            v-model.number="s.priority"
            class="input"
            type="number"
            min="1"
            inputmode="numeric"
          />
          <span class="field-hint">数字越小越先搜；点 ↑↓ 会按排列重新编号</span>
        </div>

        <div class="field">
          <span class="field-label">Torznab 地址</span>
          <input v-model="s.url" class="input mono" placeholder="http://host:9117/api/v2.0/indexers/all/results/torznab" />
        </div>

        <div class="field">
          <span class="field-label">API Key</span>
          <input v-model="s.apikey" class="input mono" type="password" placeholder="没有就留空" />
        </div>

        <div class="src-foot">
          <label class="inline-check">
            <input v-model="s.verifySsl" type="checkbox" class="sw" />
            <span>校验证书</span>
          </label>
          <button class="btn btn-ghost btn-sm" :disabled="testing === s.id" @click="test(s)">
            {{ testing === s.id ? '连接中…' : '测试这个源' }}
          </button>
        </div>
      </div>

      <button class="btn btn-ghost btn-block" @click="add">+ 添加资源</button>

      <div class="actions" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn btn-primary btn-block" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '保存设置' }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.panel { padding: 4px 0 24px; }
.field-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.45;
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


.src-card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  padding: 9px 14px;
  margin-bottom: 12px;
}

.src-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 11px;
}
.src-idx {
  font-size: var(--fs-footnote);
  font-weight: 700;
  color: var(--ac);
}
/* 排序按钮：与删除并排，尺寸 32 保证好点 */
.ord {
  display: flex;
  gap: 4px;
}
.ord-btn {
  width: 32px;
  height: 32px;
  border-radius: var(--r-s);
  background: var(--bg-3);
  color: var(--tx-2);
  font-size: 15px;
  line-height: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.ord-btn:disabled {
  opacity: 0.32;
  cursor: default;
}
.ord-btn:not(:disabled):active {
  background: var(--bg-4);
}

.sw-wrap { margin-left: auto; }
.del-btn {
  min-height: 30px;
  padding: 0 10px;
  border-radius: var(--r-s);
  background: var(--err-dim);
  color: var(--err);
  font-size: var(--fs-caption1);
  font-weight: 500;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-bottom: 11px;
}
.field-label {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  font-weight: 500;
}

.input {
  width: 100%;
  min-height: 40px;
  padding: 9px 12px;
  border-radius: var(--r-m);
  background: var(--bg-3);
  color: var(--tx-1);
  font-size: var(--fs-callout);
  border: 1px solid transparent;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.input:focus { border-color: var(--ac); outline: none; }

.seg {
  display: flex;
  gap: 5px;
  flex-wrap: wrap;
}
.seg-btn {
  min-height: 34px;
  padding: 0 11px;
  border-radius: var(--r-s);
  background: var(--bg-3);
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  font-weight: 500;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    transform var(--t-fast) var(--ease);
}
.seg-btn.on {
  background: var(--ac-dim);
  color: var(--ac);
  font-weight: 600;
}
@media (prefers-reduced-motion: no-preference) {
  .seg-btn:active {
    transform: scale(0.96);
  }
}

.src-foot {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--bd);
}
.inline-check {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  flex: 1;
}

.sw {
  appearance: none;
  width: 48px;
  height: 28px;
  border-radius: 14px;
  background: var(--bg-4);
  position: relative;
  cursor: pointer;
  flex-shrink: 0;
  transition: background var(--t-fast);
}
.sw::after {
  content: '';
  position: absolute;
  top: 3px;
  left: 3px;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: #fff;
  transition: transform var(--t-fast) var(--ease-ios);
}
.sw:checked { background: var(--ok); }
.sw:checked::after { transform: translateX(20px); }

.actions { padding: 14px 0 4px; }

/* 触屏下分段按钮放大到触控标准；桌面保持紧凑。 */
@media (pointer: coarse) {
  .seg-btn { min-height: var(--touch-min); box-sizing: border-box; }
}

/* 触屏：排序、删除和新增按钮放大到 44px */
@media (pointer: coarse) {
  .ord-btn, .del-btn, .panel > .btn, .empty .btn { min-height: var(--touch-min); box-sizing: border-box; }
}
</style>