<script setup>
/**
 * 设置分组页 — 旧分组入口兼容页。
 *
 * 2026-12-16 设置层级压成「设置总览 → 面板」两级后，分组只作为设置总览里的
 * 归类标题存在，不再有独立分组页；SettingsSheet 也不再引用本组件。
 * 这里保留组件以兼容历史引用，状态摘要与状态灯直接复用
 * `views/SettingsView.vue` 导出的 usePanelSummary()（唯一事实源），不再另抄一份。
 */
import { computed } from 'vue'
import { GROUPS } from './meta'
import { usePanelSummary } from '../views/SettingsView.vue'

const props = defineProps({
  groupKey: { type: String, required: true },
})

const emit = defineEmits(['open', 'back'])

const group = computed(() => GROUPS.find((g) => g.slug === props.groupKey))
const { summary, tone } = usePanelSummary()
</script>

<template>
  <div class="group-page">
    <div v-if="!group" class="empty">分组不存在</div>

    <template v-else>
      <div class="card">
        <button
          v-for="it in group.items"
          :key="it.k"
          class="row"
          @click="emit('open', it.k)"
        >
          <span class="tone" :class="'tone-' + tone[it.k]" aria-hidden="true"></span>
          <span class="row-label">{{ it.label }}</span>
          <span class="row-value">{{ summary[it.k] || '' }}</span>
          <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.group-page {
  padding: 4px 0 20px;
}
@media (prefers-reduced-motion: no-preference) {
  .group-page {
    animation: state-in var(--t-fast) var(--ease-out) both;
  }
}

.card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
}

/* 行高与字号对齐设置总览（44px / 14px 主标签 + 12px 摘要） */
.row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 44px;
  padding: 9px 14px;
  border-bottom: 1px solid var(--bd);
  background: transparent;
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease);
}
.row:last-child {
  border-bottom: none;
}
.row:active {
  background: var(--bg-3);
}
@media (hover: hover) {
  .row:hover {
    background: var(--bg-3);
  }
}

.tone {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
}
.tone-ok {
  background: var(--ok);
}
.tone-warn {
  background: var(--lamp);
}
.tone-err {
  background: var(--err);
}
.tone-idle {
  background: var(--tx-4);
}

.row-label {
  flex: none;
  font-size: var(--fs-subhead);
  color: var(--tx-1);
}

.row-value {
  flex: 1;
  min-width: 0;
  text-align: right;
  font-size: var(--fs-caption1);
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
}

.empty {
  padding: 40px 0;
  text-align: center;
  font-size: var(--fs-footnote);
  color: var(--tx-4);
}
</style>
