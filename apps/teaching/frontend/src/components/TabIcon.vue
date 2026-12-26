<script setup>
/**
 * HIG tab-bars.md：
 * 「Consider using SF Symbols to provide familiar, scalable tab bar icons.
 *   Prefer filled symbols or icons for consistency with the platform.」
 *
 * 用内联 SVG 复刻 SF Symbols 的形状语言：
 * 未选中 = 线性图标，选中 = 填充图标（iOS 惯例）。
 */
const props = defineProps({
  name: { type: String, required: true },
  filled: { type: Boolean, default: false },
})
</script>

<template>
  <!-- 发现：flame -->
  <svg
    v-if="name === 'discover'"
    viewBox="0 0 24 24"
    :fill="filled ? 'currentColor' : 'none'"
    :stroke="filled ? 'none' : 'currentColor'"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
  >
    <path
      d="M12 2.5c.4 3.2 2.2 4.8 3.7 6.4C17.4 10.6 18.5 12.4 18.5 15a6.5 6.5 0 0 1-13 0c0-1.9.7-3.4 1.6-4.6.4 1.2 1 2 1.9 2.4-.2-3.4 1-6.4 3-8.3z"
    />
    <path
      v-if="filled"
      d="M12 12c.3 1.6 1.2 2.4 2 3.2.5.6.8 1.3.8 2.1a2.8 2.8 0 0 1-5.6 0c0-.9.3-1.6.8-2.2.4.5.8.9 1.3 1.1-.1-1.6.1-3 .7-4.2z"
      fill="var(--bg-1)"
      stroke="none"
    />
  </svg>

  <!-- 广场：square.grid.2x2 -->
  <svg
    v-else-if="name === 'ptsquare'"
    viewBox="0 0 24 24"
    :fill="filled ? 'currentColor' : 'none'"
    :stroke="filled ? 'none' : 'currentColor'"
    stroke-width="1.8"
    stroke-linejoin="round"
  >
    <rect x="3.5" y="3.5" width="7" height="7" rx="1.6" />
    <rect x="13.5" y="3.5" width="7" height="7" rx="1.6" />
    <rect x="3.5" y="13.5" width="7" height="7" rx="1.6" />
    <rect x="13.5" y="13.5" width="7" height="7" rx="1.6" />
  </svg>

  <!-- 搜索：magnifyingglass -->
  <svg
    v-else-if="name === 'search'"
    viewBox="0 0 24 24"
    :fill="filled ? 'currentColor' : 'none'"
    :stroke="filled ? 'none' : 'currentColor'"
    stroke-width="1.9"
    stroke-linecap="round"
  >
    <circle cx="10.5" cy="10.5" r="6.5" />
    <path d="M15.5 15.5 21 21" stroke="currentColor" stroke-width="1.9" />
  </svg>

  <!-- 下载：arrow.down.circle -->
  <svg
    v-else-if="name === 'downloads'"
    viewBox="0 0 24 24"
    :fill="filled ? 'currentColor' : 'none'"
    :stroke="filled ? 'none' : 'currentColor'"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
  >
    <circle cx="12" cy="12" r="9" :fill="filled ? 'currentColor' : 'none'" />
    <path
      d="M12 7.5v7m0 0 3-3m-3 3-3-3M8.5 16.5h7"
      :stroke="filled ? 'var(--bg-1)' : 'currentColor'"
      stroke-width="1.9"
    />
  </svg>

  <!-- 演员：person.2（双人，和「设置」的齿轮图标区分） -->
  <svg
    v-else-if="name === 'actors'"
    viewBox="0 0 24 24"
    :fill="filled ? 'currentColor' : 'none'"
    :stroke="filled ? 'none' : 'currentColor'"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
  >
    <circle cx="9" cy="8" r="3.2" />
    <path d="M3.2 19.5a6.2 6.2 0 0 1 11.6 0" :fill="filled ? 'currentColor' : 'none'" />
    <path
      d="M16.2 5.4a3 3 0 0 1 0 5.6"
      fill="none"
      stroke="currentColor"
      stroke-width="1.8"
    />
    <path
      d="M17.4 14.4a5.6 5.6 0 0 1 3.4 5.1"
      fill="none"
      stroke="currentColor"
      stroke-width="1.8"
    />
  </svg>

  <!-- 订阅：bookmark（iOS 惯例：订阅/收藏用书签） -->
  <svg
    v-else-if="name === 'subs'"
    viewBox="0 0 24 24"
    :fill="filled ? 'currentColor' : 'none'"
    :stroke="filled ? 'none' : 'currentColor'"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
  >
    <path d="M6.2 3.5h11.6a1.3 1.3 0 0 1 1.3 1.3v15.4a.6.6 0 0 1-.94.5L12 16.4l-6.16 4.3a.6.6 0 0 1-.94-.5V4.8a1.3 1.3 0 0 1 1.3-1.3z" />
  </svg>

  <!-- 片单：集合列表 -->
  <svg
    v-else-if="name === 'lists'"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.8"
    stroke-linecap="round"
    stroke-linejoin="round"
  >
    <path d="M4 6h16M4 12h16M4 18h10" />
  </svg>

  <!-- 设置：gearshape（页签统一叫「设置」，齿轮图标，iOS 惯例） -->
  <svg
    v-else-if="name === 'settings'"
    viewBox="0 0 24 24"
    :fill="filled ? 'currentColor' : 'none'"
    :stroke="filled ? 'none' : 'currentColor'"
    stroke-width="1.7"
    stroke-linecap="round"
    stroke-linejoin="round"
  >
    <path
      d="M12 15.3a3.3 3.3 0 1 0 0-6.6 3.3 3.3 0 0 0 0 6.6z"
      :fill="filled ? 'var(--bg-1)' : 'none'"
      stroke="currentColor"
      stroke-width="1.7"
    />
    <path
      d="M19.4 13.5a7.7 7.7 0 0 0 0-3l1.8-1.4a.5.5 0 0 0 .12-.63l-1.7-2.95a.5.5 0 0 0-.6-.22l-2.1.85a7.6 7.6 0 0 0-2.6-1.5L15.7 3.1a.5.5 0 0 0-.5-.42h-3.4a.5.5 0 0 0-.5.42l-.4 2.45a7.6 7.6 0 0 0-2.6 1.5l-2.1-.85a.5.5 0 0 0-.6.22L3.9 9a.5.5 0 0 0 .12.63l1.8 1.4a7.7 7.7 0 0 0 0 3l-1.8 1.4a.5.5 0 0 0-.12.63l1.7 2.95a.5.5 0 0 0 .6.22l2.1-.85a7.6 7.6 0 0 0 2.6 1.5l.4 2.45a.5.5 0 0 0 .5.42h3.4a.5.5 0 0 0 .5-.42l.4-2.45a7.6 7.6 0 0 0 2.6-1.5l2.1.85a.5.5 0 0 0 .6-.22l1.7-2.95a.5.5 0 0 0-.12-.63z"
    />
  </svg>
</template>

<style scoped>
svg {
  width: 25px;
  height: 25px;
  display: block;
}
</style>
