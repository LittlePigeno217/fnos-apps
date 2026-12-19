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
  /** 可选的底部规格行（资源页用：分辨率 · 体积 · 做种 · 站点） */
  spec: { type: String, default: '' },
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
  <article class="pcard poster-card" :class="{ 'has-dl': showDownload }">
    <button
      class="pcard-hit"
      type="button"
      :aria-label="`查看 ${number || title || '详情'}`"
      @click="emit('tap', movie)"
    >
      <!-- 底部信息浮层：标题 / 番号+时长 -->
      <span class="poster-overlay">
        <span v-if="title" class="poster-title clamp-2" :title="title">{{ title }}</span>
        <span class="poster-num-row">
          <span class="poster-num">{{ number }}<template v-if="duration"> · {{ duration }}分钟</template></span>
        </span>
        <span v-if="spec" class="poster-foot">
          <span class="poster-spec" :title="spec">{{ spec }}</span>
        </span>
      </span>
    </button>

    <div class="pcard-cover poster-cover">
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
      <span v-else class="poster-ph">{{ number || '无封面' }}</span>

      <!-- 左上角标 -->
      <span v-if="showBadges" class="poster-badges">
        <span v-if="cnsub" class="badge badge-cnsub">中字</span>
        <span v-if="isUncensored" class="badge badge-uncensored">无码</span>
        <span v-if="crack" class="badge badge-crack">{{ crack }}</span>
      </span>

      <!-- 右上 NEW -->
      <span v-if="isNew" class="poster-new badge badge-new">NEW</span>

      <!-- 已入库徽标（由列表页通过插槽挂入，点击打开 Emby / 本地目录） -->
      <slot name="poster-badge" />
    </div>

    <!-- 下载按钮：同级按钮，不再需要 @click.stop -->
    <button
      v-if="showDownload"
      class="poster-dl"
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
  /* 不设 z-index：让封面内的 LibraryBadge（z-index 4）能盖过整卡点击层（z-index 2） */
  transition: opacity var(--t-fast);
}

.pcard-cover img {
  opacity: 0;
  transition: opacity 0.24s var(--ease);
}
.pcard-cover img.loaded {
  opacity: 1;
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
