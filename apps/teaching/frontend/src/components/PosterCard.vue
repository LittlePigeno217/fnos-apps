<script setup>
/**
 * 海报卡片 — 列表里的「档案条目」。
 *
 * 结构：封面帧（1px 发丝线）+ 番号（窄体）+ 标题（两行截断）+ 可选下载按钮。
 * 封面是主角，其余装饰为零；徽标只编码状态（中字/无码/破解/NEW）。
 */
import { computed, ref } from 'vue'
import { dlMeta, dlDisabled } from '../dlState'
import { mediaUrl } from '../api'

const props = defineProps({
  movie: { type: Object, required: true },
  showBadges: { type: Boolean, default: true },
  /** 是否显示下载按钮（发现页/搜索页传 true） */
  showDownload: { type: Boolean, default: false },
  /**
   * 下载状态，与广场页同一套语义（见 dlState.js）：
   *   '' | completed | paused | deleted | downloading | busy | done | nodl
   */
  dlState: { type: String, default: '' },
})

const emit = defineEmits(['tap', 'download'])

const imgFailed = ref(false)
const imgLoaded = ref(false)

const number = computed(() => props.movie.number || '')
const cover = computed(() => mediaUrl(props.movie.cover || props.movie.thumb || ''))
const title = computed(
  () => props.movie.title_zh || props.movie.title || props.movie.origin_title || '',
)
const cnsub = computed(() => !!props.movie.cnsub || !!props.movie.has_cnsub)
const duration = computed(() => props.movie.duration || 0)
const crack = computed(() => props.movie.crack || '')
/** 无码：发现页由榜单分类（kind=uncensored）标记，广场页由种子解析结果标记 */
const isUncensored = computed(() => !!props.movie.is_uncensored)
const isNew = computed(() => !!props.movie.new_magnets)

const hasImg = computed(() => !!cover.value && !imgFailed.value)

/** 下载按钮的展示配置（与广场页同一套，见 dlState.js） */
const dl = computed(() => dlMeta(props.dlState))
const dlOff = computed(() => dlDisabled(props.dlState))
</script>

<template>
  <article class="pcard">
    <button class="pcard-hit" type="button" @click="emit('tap', movie)">
      <span class="pcard-cover">
        <img
          v-if="hasImg"
          :src="cover"
          :alt="number || title"
          referrerpolicy="no-referrer"
          loading="lazy"
          decoding="async"
          :class="{ loaded: imgLoaded }"
          @load="imgLoaded = true"
          @error="imgFailed = true"
        />
        <span v-else class="pcard-noimg">{{ number || '无封面' }}</span>

        <!-- 左上角标 -->
        <span v-if="showBadges" class="pcard-badges">
          <span v-if="cnsub" class="badge badge-cnsub">中字</span>
          <span v-if="isUncensored" class="badge badge-uncensored">无码</span>
          <span v-if="crack" class="badge badge-crack">{{ crack }}</span>
        </span>

        <!-- 右上 NEW -->
        <span v-if="isNew" class="pcard-new">NEW</span>

        <!-- 底部：番号 + 时长 -->
        <span class="pcard-foot">
          <span class="pcard-num">{{ number }}</span>
          <span v-if="duration" class="pcard-dur">{{ duration }} 分钟</span>
        </span>
      </span>
    </button>

    <div class="pcard-meta">
      <div class="pcard-title clamp-2">{{ title }}</div>
      <button
        v-if="showDownload"
        class="pcard-dl pcard-dl-icon"
        :class="'tone-' + (dl.tone || 'idle')"
        :disabled="dlOff"
        :title="dl.hint"
        :aria-label="dl.hint || '下载'"
        @click.stop="emit('download', movie)"
      >
        <span v-if="dlState === 'busy'" class="pcard-dl-spin" />
        <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
          <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
    </div>
  </article>
</template>

<style scoped>
.pcard {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.pcard-hit {
  display: block;
  width: 100%;
  padding: 0;
  min-height: 0;
  text-align: left;
  cursor: pointer;
}
.pcard-hit:active .pcard-cover {
  opacity: 0.86;
}

.pcard-cover {
  position: relative;
  display: block;
  /* 377/538 竖版：图源是 DVD 封套展开图，贴右裁切取右半边封面
   * （居中会切在折痕上，看到「半张封底 + 半张封面」） */
  aspect-ratio: 377 / 538;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
  background: var(--bg-2);
  transition: opacity var(--t-fast);
}

.pcard-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: 100% 50%;
  display: block;
  opacity: 0;
  transition: opacity 0.24s var(--ease);
}
.pcard-cover img.loaded {
  opacity: 1;
}

.pcard-noimg {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 8px;
  text-align: center;
  font-family: var(--font-code);
  font-size: var(--fs-footnote);
  color: var(--tx-4);
  word-break: break-all;
}

.pcard-badges {
  position: absolute;
  top: 5px;
  left: 5px;
  display: flex;
  gap: 3px;
  flex-wrap: wrap;
  max-width: calc(100% - 42px);
}

.pcard-new {
  position: absolute;
  top: 5px;
  right: 5px;
  height: 17px;
  padding: 0 5px;
  border-radius: var(--r-s);
  background: var(--lamp);
  color: var(--ink);
  font-size: var(--fs-caption2);
  font-weight: 700;
  display: flex;
  align-items: center;
}

.pcard-foot {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  padding: 18px 8px 6px;
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 6px;
  background: linear-gradient(to top, rgba(6, 8, 10, 0.9) 20%, transparent);
  pointer-events: none;
}

.pcard-num {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: #fff;
  letter-spacing: 0.02em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pcard-dur {
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  color: rgba(255, 255, 255, 0.86);
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
  white-space: nowrap;
}

.pcard-meta {
  padding: 7px 1px 0;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 6px;
}

.pcard-title {
  font-size: var(--fs-footnote);
  line-height: 1.45;
  color: var(--tx-2);
  min-height: 2.9em;
}

/* 下载按钮：小胶囊，状态用色，动作不用色 */
.pcard-dl {
  padding: 3px 9px;
  font-size: var(--fs-caption2);
  font-weight: 600;
  font-family: inherit;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  cursor: pointer;
  background: transparent;
  color: var(--tx-2);
  white-space: nowrap;
  min-height: 24px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  transition: opacity var(--t-fast), border-color var(--t-fast);
}

.pcard-dl:active:not(:disabled) {
  opacity: 0.7;
}

.pcard-dl-icon {
  min-width: 28px;
  width: 28px;
  padding: 0;
  min-height: 26px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.pcard-dl-icon svg {
  width: 14px;
  height: 14px;
  display: block;
}
@media (pointer: coarse) {
  .pcard-dl-icon { min-width: var(--touch-min); min-height: var(--touch-min); width: var(--touch-min); }
}
.pcard-dl.tone-ok {
  border-color: rgba(124, 191, 142, 0.5);
  color: var(--ok);
}
.pcard-dl.tone-warn {
  border-color: rgba(224, 164, 88, 0.5);
  color: var(--warn);
}
.pcard-dl.tone-muted {
  border-color: var(--bd);
  color: var(--tx-4);
}
.pcard-dl.tone-busy {
  border-color: rgba(95, 179, 161, 0.5);
  color: var(--verd);
}

.pcard-dl:disabled {
  cursor: default;
  opacity: 0.5;
}

.pcard-dl-spin {
  width: 9px;
  height: 9px;
  flex: none;
  border: 1.5px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: pcard-dl-rotate 0.7s linear infinite;
}

@keyframes pcard-dl-rotate {
  to {
    transform: rotate(360deg);
  }
}

@media (prefers-reduced-motion: reduce) {
  .pcard-dl-spin {
    animation-duration: 2s;
  }
}

/* 触屏命中区 ≥44px：视觉保持小胶囊，用透明伪元素向外扩展点击区，
   不影响卡片排版（伪元素 absolute，不占文档流）。 */
@media (pointer: coarse) {
  .pcard-dl {
    position: relative;
  }
  .pcard-dl::after {
    content: '';
    position: absolute;
    top: 50%;
    left: 50%;
    width: 100%;
    min-width: 44px;
    height: 44px;
    transform: translate(-50%, -50%);
  }
}
</style>
