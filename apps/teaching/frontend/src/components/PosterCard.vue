<script setup>
/**
 * 海报卡片 — 列表里的「档案条目」。
 *
 * 结构：封面帧（1px 发丝线）+ 番号（窄体）+ 标题（两行截断）+ 可选下载按钮。
 * 封面是主角，其余装饰为零；徽标只编码状态（中字/无码/破解/NEW）。
 */
import { computed, ref } from 'vue'
import { dlMeta, dlDisabled } from '../dlState'
import { imgUrl } from '../api'

const props = defineProps({
  movie: { type: Object, required: true },
  showBadges: { type: Boolean, default: true },
  /** 是否显示下载按钮（发现页/搜索页传 true） */
  showDownload: { type: Boolean, default: false },
  /** 首屏前几张传 true：不懒加载，避免 WebView 首屏迟迟不出图 */
  eager: { type: Boolean, default: false },
  /** 首屏第一张传 true：fetchpriority=high */
  priority: { type: Boolean, default: false },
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
const cover = computed(() => imgUrl(props.movie.cover || props.movie.thumb || ''))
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
  <!--
    整卡点击层与下载按钮是同级 <button>，不能嵌套（HTML 规范禁止按钮里再放按钮，
    读屏与键盘焦点会不可预测）。点击层铺满整卡（z-index:1），下载按钮绝对定位右下（z-index:3）。
  -->
  <article class="pcard" :class="{ 'has-dl': showDownload }">
    <button
      class="pcard-hit"
      type="button"
      :aria-label="`查看 ${number || title || '详情'}`"
      @click="emit('tap', movie)"
    >
      <!-- 底部信息浮层：标题 / 番号+时长 -->
      <span class="pcard-foot">
        <span v-if="title" class="pcard-foot-title clamp-2">{{ title }}</span>
        <span class="pcard-foot-row">
          <span class="pcard-num">{{ number }}<template v-if="duration"> · {{ duration }}分钟</template></span>
        </span>
      </span>
    </button>

    <div class="pcard-cover">
      <img
        v-if="hasImg"
        :src="cover"
        :alt="number || title"
        referrerpolicy="no-referrer"
        :loading="eager ? 'eager' : 'lazy'"
        :fetchpriority="priority ? 'high' : null"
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
    </div>

    <!-- 下载按钮：同级按钮，不再需要 @click.stop -->
    <button
      v-if="showDownload"
      class="pcard-dl pcard-dl-icon"
      type="button"
      :class="'tone-' + (dl.tone || 'idle')"
      :disabled="dlOff"
      :title="dl.hint"
      :aria-label="dl.hint || '下载'"
      @click="emit('download', movie)"
    >
      <span v-if="dlState === 'busy'" class="pcard-dl-spin" />
      <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
        <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </button>
  </article>
</template>

<style scoped>
.pcard {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  /* 与广场 .pt-card 同款：卡片外层统一圆角/边框/底色/阴影 */
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
  overflow: hidden;
  box-shadow: var(--sh-1);
}

/* 整卡点击层：铺满卡片，作为独立按钮盖在封面上 */
.pcard-hit {
  position: absolute;
  inset: 0;
  z-index: 2;
  display: block;
  width: 100%;
  padding: 0;
  border: 0;
  border-radius: inherit;
  background: transparent;
  font: inherit;
  color: inherit;
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.pcard-hit:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: -2px;
}
.pcard-hit:active ~ .pcard-cover {
  opacity: 0.86;
}

.pcard-cover {
  position: relative;
  z-index: 1;
  display: block;
  /* 377/538 竖版：图源是 DVD 封套展开图，贴右裁切取右半边封面
   * （居中会切在折痕上，看到「半张封底 + 半张封面」）
   * 圆角/边框交给外层 .pcard 统一裁切，与广场一致 */
  aspect-ratio: 377 / 538;
  overflow: hidden;
  background: var(--bg-3);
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
  padding: 26px 8px 6px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  background: linear-gradient(to top, rgba(6, 8, 10, 0.94) 30%, transparent);
}
/* 有下载按钮时给右侧留出按钮位，避免番号被压住 */
.pcard.has-dl .pcard-foot {
  padding-right: 42px;
}
/* 融合式标题：白字压在海报渐变上（与广场 pt-num 同语言） */
.pcard-foot-title {
  font-size: var(--fs-footnote);
  line-height: 1.35;
  color: #fff;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.5);
}
.pcard-foot-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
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




/* 下载按钮：小胶囊，状态用色，动作不用色；绝对定位在卡片右下角 */
.pcard-dl {
  position: absolute;
  right: 6px;
  bottom: 6px;
  z-index: 3;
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
.pcard-dl:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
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
  .pcard.has-dl .pcard-foot { padding-right: calc(var(--touch-min) + 14px); }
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
  border-color: rgba(227, 179, 65, 0.5);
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
</style>
