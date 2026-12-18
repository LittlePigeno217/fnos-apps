<script setup>
/**
 * 同番号选种弹层 —— 照原插件 components/common/PtPickDialog.vue 的行为。
 *
 * 什么时候打开（原插件 PtSquareView.vue onDownload 的分流）
 * --------------------------------------------------------
 *   种子数 >= 2  → 弹这个框，让用户挑具体资源
 *   只有 1 条     → 直接下单，不弹（多一步没意义）
 *
 * 为什么必须有
 * ------------
 * 同一部片常有好几个版本：4K/1080p、有中字/无中字、破解/原版、
 * 几十 GB 到 1GB 的压制版。之前我们「点下载就推 best」，
 * 用户没得选，推下去的不是想要的还得去 qB 删。
 *
 * 三条约定（与原插件一致）
 * ------------------------
 * 1. 弹层不自己发请求：点行内「下载」只 emit('download', torrent)，
 *    由视图提交并决定提示文案；
 * 2. 行内转圈由 props 驱动（rowState），弹层不持有请求状态；
 * 3. 排序：高清优先 → 中字优先 → 体积大的优先（原插件的展示顺序）。
 */
import { computed, ref, watch } from 'vue'
import Sheet from './Sheet.vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  group: { type: Object, default: null },
  /** 每行的提交态：dlKey → 'busy' | 'done' */
  rowState: { type: Object, default: () => ({}) },
})
const emit = defineEmits(['update:modelValue', 'download'])

function close() {
  emit('update:modelValue', false)
}

/** 按「高清 → 中字 → 体积」排序，和卡片上的 best 逻辑一致。 */
const rows = computed(() => {
  const list = Array.isArray(props.group?.torrents) ? props.group.torrents.slice() : []
  return list.sort((a, b) => {
    if (!!a.hd !== !!b.hd) return a.hd ? -1 : 1
    if (!!a.has_sub !== !!b.has_sub) return a.has_sub ? -1 : 1
    return (Number(b.size) || 0) - (Number(a.size) || 0)
  })
})

const picked = ref('')

watch(
  () => props.modelValue,
  (v) => {
    if (v) picked.value = ''
  },
)

function keyOf(t) {
  // ⚠️ 磁力种子没有 site_id/torrent_id（那是 PT 种子才有的字段），
  //    发现页传进来的是磁力，用 hash 兜底，否则所有行的 key 都是 ":" 撞在一起，
  //    提交态全部串台。
  if (t?.site_id || t?.torrent_id) return `${t.site_id || ''}:${t.torrent_id || ''}`
  return String(t?.hash || t?.magnet || '')
}

function stateOf(t) {
  return props.rowState[keyOf(t)] || ''
}

/**
 * 体积：后端给的 torrent.size 是**字节**（不是 MB）。
 *
 * ⚠️ 2026-12-06 修：这里原来按 MB 处理，
 *    5.68 GB 的种子显示成「5817.14 TB」——多除了两次 1024。
 *    和 PtSquareView 的 fmtSize 保持同一口径（字节 → GB/MB）。
 */
function fmtSize(bytes) {
  const n = Number(bytes) || 0
  if (!n) return '—'
  const gb = n / 1024 ** 3
  if (gb >= 1024) return (gb / 1024).toFixed(2) + ' TB'
  if (gb >= 1) return gb.toFixed(2) + ' GB'
  return (n / 1024 ** 2).toFixed(0) + ' MB'
}

/** 单条种子的标签：分辨率 / 中字 / 破解 */
function tagsOf(t) {
  const out = []
  const res = String(t?.resolution || '').toLowerCase()
  if (res) out.push(res === '4k' ? '4K' : res)
  if (t?.has_sub) out.push('中字')
  if (t?.is_ai) out.push('AI破解')
  else if (t?.is_uncensored) out.push('无码')
  if (t?.discount_label) out.push(t.discount_label)
  return out
}

function pick(t) {
  picked.value = keyOf(t)
}

function submit(t) {
  if (stateOf(t)) return
  emit('download', t, props.group)
}
</script>

<template>
  <Sheet :model-value="modelValue" label="选择资源" @update:model-value="close">
    <template #head>
      <span class="pk-title">选择资源</span>
    </template>

    <div class="pk-wrap">
      <div class="pk-head">
        <div class="pk-num">{{ group?.number }}</div>
        <div class="pk-sub">{{ group?.title }}</div>
        <div class="pk-count">共 {{ rows.length }} 个资源，选一个下载</div>
      </div>

      <div class="pk-list">
        <div
          v-for="t in rows"
          :key="keyOf(t)"
          class="pk-row"
          :class="{ 'is-picked': picked === keyOf(t), 'is-done': stateOf(t) === 'done' }"
          @click="pick(t)"
        >
          <div class="pk-row-main">
            <div class="pk-row-title">{{ t.title || group?.number }}</div>
            <div class="pk-row-tags">
              <span v-for="(tag, i) in tagsOf(t)" :key="i" class="pk-tag">{{ tag }}</span>
            </div>
          </div>

          <div class="pk-row-meta">
            <div class="pk-size">{{ fmtSize(t.size) }}</div>
            <div class="pk-site">{{ t.site_name }}</div>
            <div class="pk-seed">↑{{ t.seeders ?? 0 }}</div>
          </div>

          <button
            class="pk-btn"
            :class="{ 'is-done': stateOf(t) === 'done' }"
            :disabled="!!stateOf(t)"
            @click.stop="submit(t)"
          >
            <span v-if="stateOf(t) === 'busy'" class="pk-spin" />
            {{ stateOf(t) === 'done' ? '已推送' : stateOf(t) === 'busy' ? '推送中' : '下载' }}
          </button>
        </div>
      </div>
    </div>
  </Sheet>
</template>

<style scoped>
.pk-title {
  font-size: var(--fs-headline, 1.06rem);
  font-weight: 700;
}

.pk-wrap {
  padding: 0 0 8px;
}

.pk-head {
  padding: 4px 16px 12px;
  border-bottom: 1px solid var(--line);
}
.pk-num {
  font-size: 1.06rem;
  font-weight: 700;
}
.pk-sub {
  margin-top: 3px;
  font-size: var(--fs-caption1);
  line-height: 1.45;
  color: var(--tx-3);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.pk-count {
  margin-top: 6px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}

.pk-list {
  padding: 4px 12px 0;
}

.pk-row {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 11px 10px;
  margin-top: 8px;
  border: 1px solid var(--line);
  border-radius: var(--r-m);
  background: var(--bg-2);
  cursor: pointer;
  transition: border-color 0.15s;
}
.pk-row.is-picked {
  border-color: var(--ac);
}
.pk-row.is-done {
  opacity: 0.62;
}

.pk-row-main {
  flex: 1;
  min-width: 0;
}
.pk-row-title {
  font-size: var(--fs-subhead, 0.94rem);
  line-height: 1.4;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.pk-row-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-top: 5px;
}
.pk-tag {
  padding: 1px 6px;
  font-size: var(--fs-caption2);
  border-radius: var(--r-s);
  background: var(--bg-3);
  color: var(--tx-3);
}

.pk-row-meta {
  flex: none;
  text-align: right;
  font-size: var(--fs-caption2);
  color: var(--tx-3);
  font-variant-numeric: tabular-nums;
}
.pk-size {
  font-weight: 600;
  color: var(--tx-1);
}
.pk-site,
.pk-seed {
  margin-top: 2px;
}

/* 动作按钮：纸白填充 + 墨色字（金色只留给选中态） */
.pk-btn {
  flex: none;
  min-width: 64px;
  min-height: var(--touch-secondary);
  padding: 0 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--paper);
  color: var(--ink);
  font-family: inherit;
  font-size: var(--fs-caption1);
  font-weight: 650;
  cursor: pointer;
}
.pk-btn:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
}
.pk-btn:disabled {
  cursor: default;
  opacity: 0.62;
}
.pk-btn.is-done {
  background: var(--ok-dim);
  color: var(--ok);
  border-color: var(--ok-line);
}

.pk-spin {
  display: inline-block;
  width: 10px;
  height: 10px;
  border: 1.6px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: pk-rot 0.7s linear infinite;
}
@media (pointer: coarse) {
  .pk-btn {
    min-height: var(--touch-min);
  }
}
@media (prefers-reduced-motion: reduce) {
  .pk-spin {
    animation-duration: 2s;
  }
}
@keyframes pk-rot {
  to {
    transform: rotate(360deg);
  }
}
</style>
