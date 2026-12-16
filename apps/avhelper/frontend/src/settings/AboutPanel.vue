<script setup>
/**
 * 关于 — 版本、组件状态、依赖信息。
 *
 * ⚠️ 2026-12-12 修（第二轮）：
 *   上一版改成查本地接口，但三个数字语义还是错的：
 *
 *   1. 「PT 站点 10 个」—— 10 是**配置总数**，实际只有 2 个启用
 *      （馒头、Rousi Pro），另外 8 个是禁用状态。显示 10 会让人
 *      以为 10 个都能搜，误导。改成「2 / 10 个」（启用 / 总数）。
 *
 *   2. 「任务 0 条」—— 这个数**永远是 0**。后端 count_tasks() 查的是
 *      不存在的 task 表，异常被吞掉后返回 0。本服务根本没有「任务」
 *      这个概念（下载走 downloads 台账），这一行纯属摆设，删掉。
 *
 *   3. 「下载台账 40 条」—— 数字对，但没区分状态。40 条里 28 条已完成、
 *      3 条下载中、9 条已删除。只给总数看不出在跑什么，补上细分。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { store } from '../store'
import { confirmDialog } from '../components/confirm'

const loading = ref(true)
const info = ref({})
const sites = ref([])
const downloaders = ref([])
const downloads = ref([])

/* ---------------- 功能热更 ---------------- */
/** 检查结果：{ current_version, remote_version, changed, up_to_date, pending_restart } */
const upd = ref(null)
const updBusy = ref('') // '' | 'check' | 'apply' | 'restart'
const updErr = ref('')
const updMsg = ref('')
const pending = ref(null)

async function checkUpdate() {
  updBusy.value = 'check'
  updErr.value = ''
  updMsg.value = ''
  try {
    upd.value = await api.updateCheck()
    pending.value = upd.value?.pending_restart || null
    if (upd.value?.up_to_date) {
      updMsg.value = '已是最新功能版本'
    } else {
      const n = (upd.value?.changed || []).length
      updMsg.value = `发现新版本 v${upd.value?.remote_version || '?'}，${n} 个文件待更新`
    }
  } catch (e) {
    updErr.value = e.message || '检查失败'
  } finally {
    updBusy.value = ''
  }
}

async function applyUpdate() {
  const ok = await confirmDialog({
    title: '立即热更',
    message: '将下载并替换运行时文件，完成后应用会自动重启。确定继续？',
    okText: '更新',
    danger: true,
  })
  if (!ok) return
  updBusy.value = 'apply'
  updErr.value = ''
  updMsg.value = ''
  try {
    const d = await api.updateApply()
    const n = (d?.applied || []).length
    if (d?.restarting === false) {
      // 代码已落盘但自动重启未生效：记录状态，允许在关于页重试
      pending.value = { version: d?.version || '', reason: d?.message || '自动重启未生效' }
      updMsg.value = d?.message || `已更新 ${n} 个文件，请手动重启应用`
    } else {
      pending.value = null
      updMsg.value = d?.message || `已更新 ${n} 个文件，应用正在重启…`
    }
    upd.value = null
  } catch (e) {
    updErr.value = e.message || '热更失败'
  } finally {
    updBusy.value = ''
  }
}

/** 启用的站点数（真正能搜的） */
const sitesActive = computed(() => sites.value.filter((s) => s.active).length)
const sitesTotal = computed(() => sites.value.length)

/** 下载器名，带启用状态 */
const downloaderNames = computed(() =>
  downloaders.value
    .map((d) => (d.name ? d.name + (d.enabled === false ? '（停用）' : '') : ''))
    .filter(Boolean)
    .join(' / ')
)

/** 台账状态细分 */
async function retryRestart() {
  updBusy.value = 'restart'
  updErr.value = ''
  updMsg.value = ''
  try {
    const d = await api.updateRestart()
    updMsg.value = d?.message || '已重新触发重启'
    if (d?.restarting) pending.value = null
  } catch (e) {
    updErr.value = e.message || '重启失败'
  } finally {
    updBusy.value = ''
  }
}

const dlStat = computed(() => {
  const c = { downloading: 0, completed: 0, deleted: 0, other: 0 }
  for (const x of downloads.value) {
    const s = x.state || ''
    if (s === 'downloading') c.downloading++
    else if (s === 'completed') c.completed++
    else if (s === 'deleted') c.deleted++
    else c.other++
  }
  return c
})

onMounted(async () => {
  const [boot, siteList, dlList, dloads] = await Promise.allSettled([
    api.bootstrap(),
    api.sitesManage(),
    api.downloadersManage(),
    api.downloads(200),
  ])
  if (boot.status === 'fulfilled') info.value = boot.value || {}
  if (siteList.status === 'fulfilled') {
    const v = siteList.value
    sites.value = Array.isArray(v) ? v : (v?.sites || [])
  }
  if (dlList.status === 'fulfilled') {
    const v = dlList.value
    downloaders.value = Array.isArray(v) ? v : (v?.downloaders || [])
  }
  if (dloads.status === 'fulfilled') {
    const v = dloads.value
    downloads.value = Array.isArray(v) ? v : (v?.downloads || v?.items || [])
  }
  loading.value = false
})
</script>

<template>
  <div class="panel">
    <div class="brand">
      <div class="brand-logo">9K</div>
      <div class="brand-name">媒体管理器（9KG）</div>
      <div class="brand-ver">独立版 v{{ info.version || store.version }}</div>
    </div>

    <div class="sec">
      <div class="sec-title">组件状态</div>
      <div class="card">
        <div class="row">
          <span class="row-label">PT 站点</span>
          <span class="row-value">
            <template v-if="sitesTotal">
              <b :class="{ ok: sitesActive > 0 }">{{ sitesActive }}</b> / {{ sitesTotal }} 个启用
            </template>
            <template v-else>—</template>
          </span>
        </div>
        <div class="row">
          <span class="row-label">下载器</span>
          <span class="row-value">{{ downloaderNames || '未配置' }}</span>
        </div>
        <div class="row">
          <span class="row-label">JavDB</span>
          <span class="badge" :class="info.javdb?.available ? 'badge-ok' : 'badge-warn'">
            {{ info.javdb?.available ? '可用' : '不可用' }}
          </span>
        </div>
      </div>
    </div>

    <div class="sec">
      <div class="sec-title">下载台账</div>
      <div class="card">
        <div class="row">
          <span class="row-label">总计</span>
          <span class="row-value">{{ downloads.length }} 条</span>
        </div>
        <div class="row">
          <span class="row-label">下载中</span>
          <span class="row-value">{{ dlStat.downloading }} 条</span>
        </div>
        <div class="row">
          <span class="row-label">已完成</span>
          <span class="row-value">{{ dlStat.completed }} 条</span>
        </div>
        <div class="row">
          <span class="row-label">已删除</span>
          <span class="row-value">{{ dlStat.deleted }} 条</span>
        </div>
      </div>
    </div>

    <div class="sec">
      <div class="sec-title">功能热更</div>
      <div class="card">
        <div class="row">
          <span class="row-label">当前功能版本</span>
          <span class="row-value mono">v{{ info.version || store.version || '—' }}</span>
        </div>
        <div class="row">
          <span class="row-label">远程最新版本</span>
          <span class="row-value mono">
            {{ upd?.remote_version ? 'v' + upd.remote_version : '—' }}
          </span>
        </div>
        <div class="row upd-actions">
          <button
            class="upd-btn"
            :disabled="!!updBusy"
            @click="checkUpdate"
          >
            {{ updBusy === 'check' ? '检查中…' : '检查更新' }}
          </button>
          <button
            class="upd-btn upd-btn-primary"
            :disabled="!!updBusy || !upd || upd.up_to_date"
            @click="applyUpdate"
          >
            {{ updBusy === 'apply' ? '更新中…' : '立即热更' }}
          </button>
        </div>
        <div v-if="pending" class="row upd-msg upd-msg-warning">
          代码已更新，但自动重启未完成（v{{ pending.version || '?' }}）。
          <button
            class="upd-btn"
            :disabled="!!updBusy"
            @click="retryRestart"
          >
            {{ updBusy === 'restart' ? '重启中…' : '重试重启' }}
          </button>
        </div>
        <div v-if="updMsg" class="row upd-msg">{{ updMsg }}</div>
        <div v-if="updErr" class="row upd-msg upd-msg-err">{{ updErr }}</div>
      </div>
    </div>

    <div class="note">
      数据源：javdb-cli（元数据）+ PT 站点（种子）。
      所有配置保存在本服务自己的数据库里，独立运行，不依赖其它应用。
    </div>
  </div>
</template>

<style scoped>
.panel { padding: 4px 0 24px; }

.brand {
  text-align: center;
  padding: 18px 0 26px;
}
.brand-logo {
  width: 60px;
  height: 60px;
  margin: 0 auto 10px;
  border-radius: 15px;
  background: linear-gradient(145deg, var(--ac), var(--ac-2));
  color: #fff;
  font-size: 24px;
  font-weight: 800;
  display: flex;
  align-items: center;
  justify-content: center;
  letter-spacing: -0.02em;
}
.brand-name {
  font-size: var(--fs-title3);
  font-weight: 700;
  color: var(--tx-1);
}
.brand-ver {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  margin-top: 3px;
}

.sec { margin-bottom: 18px; }
.sec-title {
  padding: 0 4px 7px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-3);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.card { background: var(--bg-2); border-radius: var(--r-l); overflow: hidden; }
.row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 46px;
  padding: 11px 14px;
  border-bottom: 1px solid var(--bd);
  font-size: var(--fs-body);
}
.row:last-child { border-bottom: none; }
.row-label { flex: 1; min-width: 0; }
.row-value { font-size: var(--fs-callout); color: var(--tx-3); }

/* 启用的站点数用绿色强调，0 个时保持灰色（一眼看出没站点可用） */
.row-value b {
  font-weight: 700;
  color: var(--tx-2);
}
.row-value b.ok {
  color: var(--ok, #30d158);
}

.note {
  padding: 12px 14px;
  border-radius: var(--r-m);
  background: var(--bg-2);
  font-size: var(--fs-caption1);
  line-height: 1.6;
  color: var(--tx-3);
}

/* 热更按钮区 */
.upd-actions { gap: 8px; }
.upd-btn {
  flex: 1;
  min-height: 36px;
  padding: 0 12px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: var(--bg-3);
  color: var(--tx-2);
  font-size: var(--fs-footnote);
  font-weight: 600;
}
.upd-btn:disabled { opacity: 0.45; }
.upd-btn-primary {
  border-color: transparent;
  background: var(--ac);
  color: #fff;
}
.upd-msg {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.upd-msg-err { color: var(--err, #ff453a); }
.upd-msg-warning { color: var(--warning, #b26a00); }
.upd-msg-warning .upd-btn { margin-left: 6px; }
</style>
