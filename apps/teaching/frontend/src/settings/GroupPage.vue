<script setup>
/**
 * 设置分组页 — 只显示一个分组下的条目。
 *
 * 为什么需要这一层：
 *   如果从「设置」点「下载」只是滚到设置首页的下载分组，
 *   用户看到的是全部四组，和点「数据源」进去长得一模一样，
 *   完全感受不到层级差别。
 *
 *   所以必须真的只渲染这一组，标题也换成组名，
 *   返回时回到设置首页 —— 这才是 iOS 的两级设置结构。
 */
import { computed } from 'vue'
import { GROUPS } from './meta'
import { store } from '../store'

const props = defineProps({
  groupKey: { type: String, required: true },
})

const emit = defineEmits(['open', 'back'])

const group = computed(() => GROUPS.find((g) => g.slug === props.groupKey))

/** 每个面板右侧的当前值摘要，让用户不点进去也能看到关键状态 */
const summary = computed(() => {
  const r = store.rule || {}
  const sites = store.sites || []
  const usable = sites.filter((s) => s.has_apikey || s.has_cookie || s.available).length
  const dls = store.downloaders || []
  const j = store.javdb || {}

  return {
    rule: [
      r.res === 'only4k' ? '仅4K' : r.res || '—',
      `种${r.minSeeders ?? 0}+`,
      r.mustCnsub ? '必中字' : '',
    ]
      .filter(Boolean)
      .join(' · '),

    download: [
      (r.sites || []).length ? `限定${r.sites.length}站` : '全站搜索',
      r.btMode === 'off' ? '' : r.btMode === 'always' ? 'BT 同搜' : 'BT 兜底',
      r.downloader || '默认下载器',
    ]
      .filter(Boolean)
      .join(' · '),

    sites: sites.length ? `${sites.length} 个 · ${usable} 可用` : '未配置',
    downloader: dls.length ? `${dls.length} 个` : '未配置',

    /*
     * BT 源：显示「N 个 · M 启用」。
     * 只数 enabled 的，因为关掉的源不会参与检索 ——
     * 把「配了 4 个但全关着」显示成「4 个」会让用户以为 BT 兜底可用。
     */
    bt: (() => {
      const list = store.btSources || []
      if (!list.length) return '未配置'
      const on = list.filter((s) => s.enabled).length
      const protos = [...new Set(list.map((s) => s.protocol).filter(Boolean))]
      const protoLabel = protos.length === 1 ? protos[0] : ''
      return on
        ? `${list.length} 个${protoLabel ? ' · ' + protoLabel : ''} · ${on} 启用`
        : `${list.length} 个 · 全部关闭`
    })(),

    // ⚠️ 2026-12-10 notify 摘要已移除（通知推送面板整个删掉了）

    general: j.auth?.ok
      ? 'JavDB 已登录'
      : j.banned
        ? 'JavDB 封禁中'
        : j.available
          ? 'JavDB 未登录'
          : 'JavDB 离线',
    about: store.version ? `v${store.version}` : '',
  }
})
</script>

<template>
  <div class="group-page">
    <div v-if="!group" class="empty">分组不存在</div>

    <div v-else class="card">
      <button
        v-for="it in group.items"
        :key="it.k"
        class="row"
        @click="emit('open', it.k)"
      >
        <span class="row-label">{{ it.label }}</span>
        <span class="row-value">{{ summary[it.k] || '' }}</span>
        <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
          <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
    </div>

  </div>
</template>

<style scoped>
.group-page {
  padding: 4px 0 20px;
}

.card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
}

.row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 50px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--bd);
  background: transparent;
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.row:last-child {
  border-bottom: none;
}
.row:active {
  background: var(--bg-3);
}

.row-label {
  flex: none;
  font-size: var(--fs-body);
  color: var(--tx-1);
}

.row-value {
  flex: 1;
  min-width: 0;
  text-align: right;
  font-size: var(--fs-footnote);
  color: var(--tx-4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.chev {
  flex: none;
  width: 15px;
  height: 15px;
  color: var(--tx-4);
  opacity: 0.6;
}

.empty {
  padding: 40px 0;
  text-align: center;
  font-size: var(--fs-footnote);
  color: var(--tx-4);
}
</style>
