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

const loading = ref(true)
const info = ref({})
const sites = ref([])
const downloaders = ref([])
const downloads = ref([])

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

/**
 * JavDB 状态：按真实登录态判断。
 * ⚠️ 不能用 available —— 它只代表命令行二进制在不在，网页登录正常时也是 false。
 */
const javdbState = computed(() => {
  const j = info.value.javdb || {}
  if (j.banned) return { text: '封禁中', cls: 'badge-warn' }
  if (j.auth?.ok) return { text: '已登录', cls: 'badge-ok' }
  return { text: '未登录', cls: 'badge-warn' }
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
      <div class="brand-logo">教</div>
      <div class="brand-name">教材管理</div>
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
          <span class="badge" :class="javdbState.cls">{{ javdbState.text }}</span>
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

.sec { margin-bottom: 12px; }
.sec-title {
  padding: 0 2px 5px;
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
  min-height: 42px;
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
  padding: 9px 14px;
  border-radius: var(--r-m);
  background: var(--bg-2);
  font-size: var(--fs-caption1);
  line-height: 1.6;
  color: var(--tx-3);
}

</style>
