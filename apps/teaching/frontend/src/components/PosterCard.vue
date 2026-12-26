<script setup>
/**
 * 海报卡片 — 列表里的「档案条目」（全站唯一海报模块）。
 *
 * 结构：封面帧 + 顶部角标（左信息 / 右促销）+ 底部浮层（状态 / 标题 / 番号 / 规格）
 * + 可选右下下载键或悬浮操作组。封面是主角，其余装饰克制；
 * 徽标只编码状态（中字/无码/破解/NEW/清晰度/版本数/下载状态）。
 *
 * 各页面只传数据与事件，不再各自拼海报 DOM：
 *   · movie       条目本体（番号、标题、封面回退字段、状态字段）
 *   · cover       原始封面地址（组件内统一 imgUrl 代理；未传时回落 movie.cover / movie.thumb）
 *   · badgeItems  左上一行自定义角标 [{ text, cls }]（showBadges=false 时完全由它控制）
 *   · promo       右上角促销标 { text, cls }（未传且 movie 带 NEW 标记时自动显示 NEW）
 *   · showTitle / subtitle  普通标题（posterTitle 两行截断）或副标题模式（广场页）
 *   · date / spec / #foot   番号行右侧日期、底部规格行或完全自定义底栏（下载页进度条）
 *   · showDownload / dlState 右下下载键（发现/广场/搜索）
 *   · #acts       右下悬浮操作组（演员页 / 订阅页 / 下载页）
 *   · eager / priority      首屏加载策略（订阅页始终 eager，避免 WebView 不触发懒加载）
 */
import { claimClick } from '../composables/riskPolicy.js'
import {
  computed,
  ref,
  useSlots,
  watch,
  onMounted,
  onActivated,
  onDeactivated,
  onBeforeUnmount,
} from 'vue'
import { dlMeta, dlDisabled } from '../dlState'
import { imgUrl } from '../api'
import { posterTitle, enqueuePosterTitle, isRefusalTitle, isReleaseName, hasKana } from '../composables/posterTitle'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import { titleFor as libraryTitleFor } from '../composables/useLibraryBadges'
import { useDetailPrefetch } from '../composables/useDetailPrefetch'
import PosterStatus from './PosterStatus.vue'

const props = defineProps({
  /** 条目本体：番号/标题/封面回退与状态字段都从这里取 */
  movie: { type: Object, required: true },
  /** 原始封面地址（不含 /api/img 前缀），组件统一走 imgUrl() 代理 */
  cover: { type: String, default: '' },
  /** 根元素标签：网格里在 <ul> 下传 li，其余默认 article */
  tag: { type: String, default: 'article' },
  /** 是否自动显示 movie 上的中字/无码/破解角标（默认开；自定义 badgeItems 时关掉） */
  showBadges: { type: Boolean, default: true },
  /** 左上角标补充项：[{ text, cls }]，与自动角标同一行不换行 */
  badgeItems: { type: Array, default: () => [] },
  /** 右上角促销/NEW 标：{ text, cls }，不传时若 movie 带 NEW 标记则自动显示 NEW */
  promo: { type: Object, default: null },
  /** 是否显示海报标题（普通模式） */
  showTitle: { type: Boolean, default: true },
  /** 标题为空时用番号兜底（演员页作品卡） */
  titleFallback: { type: Boolean, default: false },
  /** 可选副标题（广场页沿用 posterTitle 作为副标题，显示在番号行下方） */
  subtitle: { type: String, default: '' },
  /** 番号行右侧日期（演员页） */
  date: { type: String, default: '' },
  /** 是否显示 movie.duration 的时长（发现/搜索页默认显示） */
  showDuration: { type: Boolean, default: true },
  /** 底部规格行文本（资源页：大小 · 做种） */
  spec: { type: String, default: '' },
  /** 占位态附加副标题（广场页占位显示番号 + 标题） */
  placeholderSub: { type: String, default: '' },
  /** 是否显示下载按钮（发现页/搜索页/广场页传 true） */
  showDownload: { type: Boolean, default: false },
  /**
   * 下载状态，与广场页同一套语义（见 dlState.js）：
   *   '' | completed | paused | deleted | downloading | busy | done | nodl
   */
  dlState: { type: String, default: '' },
  /** 首屏前几张传 true：不懒加载，避免 WebView 首屏迟迟不出图 */
  eager: { type: Boolean, default: false },
  /** 首屏第一张传 true：fetchpriority=high */
  priority: { type: Boolean, default: false },
  /** 自定义整卡按钮的 aria-label */
  ariaLabel: { type: String, default: '' },
  /** 是否在卡片进入视口时预热详情（默认开；下载页已有 hover 预热可关） */
  prefetch: { type: Boolean, default: true },
  /** 已入库时优先显示媒体库里的片名（订阅页/下载页开；零额外请求） */
  useLibraryTitle: { type: Boolean, default: false },
  /** 订阅页左下角已有「已入库」规格行，隐藏海报里的重复「已入库」角标 */
  hideLibChip: { type: Boolean, default: false },
})

const emit = defineEmits(['tap', 'download', 'hover', 'leave'])

const slots = useSlots()
const imgFailed = ref(false)
const imgLoaded = ref(false)

// 视口预热：进入屏幕并停留就提前备好详情，手机端点开即秒显（内部带额度限流）。
// mid 与 App.vue 详情抽屉保持一致（movie.id 即 javdb 内部 id），
// 否则预热走「按番号搜索+详情」两次请求，点开却按 id 查，白白多耗额度。
const number = computed(() => props.movie?.number || props.movie?.id || '')
const mid = computed(() => props.movie?.mid || props.movie?.id || '')
const taps = new Map()
function tapMovie(event) {
  const key = String(number.value || props.movie?.id || '').toUpperCase()
  if (claimClick(taps, key)) emit(event, props.movie)
}
const { prefetchEl } = useDetailPrefetch(
  () => (props.prefetch ? number.value : ''),
  () => mid.value,
)

// 标题懒翻译：卡片进入视口附近先进入 50ms 收集队列，批量触发 ensurePosterTitles，
// 不再在列表整批加载时把所有日文标题一次发出去；根元素同一个 ref 同时喂给
// useDetailPrefetch 和这里的观察器，卸载时自动断开避免泄漏。
let transObserver = null
let transEl = null
let transVisible = false

// 已入库的片用媒体库中文标题展示，无需再为背后日文原字段发翻译请求（省额度）
function hasLibraryTitle() {
  return !!(props.useLibraryTitle && number.value && libraryTitleFor(number.value))
}

function triggerCardTranslate() {
  if (!transVisible || hasLibraryTitle()) return
  enqueuePosterTitle(props.movie)
}

function setCardEl(node) {
  prefetchEl(node)
  const next = node || null
  if (next === transEl) return
  if (transObserver && transEl) transObserver.unobserve(transEl)
  transEl = next
  if (transObserver && transEl) transObserver.observe(transEl)
}

function inViewportNear(node) {
  if (!node || typeof node.getBoundingClientRect !== 'function') return false
  const r = node.getBoundingClientRect()
  const vh = window.innerHeight || document.documentElement?.clientHeight || 0
  return r.bottom >= -200 && r.top <= vh + 200
}

onMounted(() => {
  if (typeof IntersectionObserver === 'undefined') {
    // 兜底：不支持视口观察的老 WebView 仍按原逻辑立即翻译
    transVisible = true
    triggerCardTranslate()
    return
  }
  transObserver = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.target !== transEl) continue
        transVisible = entry.isIntersecting
        if (transVisible) triggerCardTranslate()
      }
    },
    { rootMargin: '200px 0px', threshold: 0.01 },
  )
  if (transEl) transObserver.observe(transEl)
})

onActivated(() => {
  // KeepAlive 切回来时元素可能已经在视口里，但观察器不一定会重新回调
  if (inViewportNear(transEl)) {
    transVisible = true
    triggerCardTranslate()
  }
})

onDeactivated(() => {
  transVisible = false
})

onBeforeUnmount(() => {
  if (transObserver) {
    transObserver.disconnect()
    transObserver = null
  }
  transEl = null
  transVisible = false
})

/** 原始封面：显式 cover 优先，未传时回落条目自带字段；统一在组件内走 imgUrl 代理 */
const cover = computed(() =>
  imgUrl(props.cover || props.movie.cover || props.movie.thumb || ''),
)
const title = computed(() => posterTitle(props.movie))
/**
 * 订阅/下载页：已入库的片用媒体库里的中文片名（status.title），零额外请求。
 * 媒体库标题带番号前缀，喂给 posterTitle 复用它的清理逻辑（去番号/方括号）。
 * 后端已按番号补过 title_zh 时优先用它（如只有种子发布名的 JUL-665），
 * 库标题含假名时保留日文原标题，绝不让种子发布名顶替片名。
 */
const displayTitle = computed(() => {
  if (props.useLibraryTitle && number.value) {
    const zh = String(props.movie?.title_zh || '').trim()
    if (zh && !hasKana(zh) && !isRefusalTitle(zh) && !isReleaseName(zh)) {
      return posterTitle(props.movie) || zh
    }
    const libTitle = libraryTitleFor(number.value)
    if (libTitle && !isRefusalTitle(libTitle)) {
      return posterTitle({ ...props.movie, title_zh: libTitle }) || libTitle
    }
  }
  const t = title.value
  return t && !isReleaseName(t) ? t : (props.titleFallback ? number.value : '')
})
watch(
  () => props.movie,
  (m) => {
    if (m && transVisible && !hasLibraryTitle()) enqueuePosterTitle(m)
  },
)
watch(cover, () => {
  imgFailed.value = false
  imgLoaded.value = false
})

const duration = computed(() => props.movie.duration || 0)

const hasImg = computed(() => !!cover.value && !imgFailed.value)

/** 自动角标（共用 posterBadges）+ 页面自定义角标；顺序由 posterBadges 统一 */
const allBadges = computed(() => {
  const out = props.showBadges ? posterBadgeItems(props.movie) : []
  for (const b of props.badgeItems || []) {
    if (!b) continue
    out.push(typeof b === 'string' ? { text: b, cls: '' } : b)
  }
  return out
})

/** 右上角：显式促销标优先，否则使用共用计算（折扣 / NEW） */
const rightBadge = computed(() => {
  if (props.promo) return props.promo
  return posterPromo(props.movie)
})

const hasFoot = computed(() => !!props.spec || !!slots.foot)

/** 下载按钮的展示配置（与广场页同一套，见 dlState.js） */
const dl = computed(() => dlMeta(props.dlState))
const dlOff = computed(() => dlDisabled(props.dlState))

const hitLabel = computed(
  () => props.ariaLabel || `查看 ${number.value || displayTitle.value || '详情'}`,
)
</script>

<template>
  <!--
    整卡点击层与下载按钮是同级 <button>，不能嵌套（HTML 规范禁止按钮里再放按钮，
    读屏与键盘焦点会不可预测）。点击层铺满整卡（局部层级 1），下载按钮/操作组绝对定位右下（局部 4）。
    卡片用 isolation 隔离出独立层叠上下文，封面内角标（局部 2/3）盖在点击层之上。
  -->
  <component
    :is="tag"
    :ref="setCardEl"
    class="pcard poster-card"
    :class="{ 'has-dl': showDownload, 'has-foot': hasFoot }"
  >
    <button
      class="pcard-hit"
      type="button"
      :aria-label="hitLabel"
      @click="tapMovie('tap')"
      @mouseenter="emit('hover', movie)"
      @mouseleave="emit('leave')"
      @focus="emit('hover', movie)"
      @blur="emit('leave')"
    >
      <!-- 底部信息浮层：状态 / 标题 / 番号 / 规格 -->
      <span class="poster-overlay">
        <PosterStatus :number="String(number || '')" :hide-lib-chip="hideLibChip" />
        <span v-if="showTitle && displayTitle" class="poster-title" :title="displayTitle">{{ displayTitle }}</span>
        <span class="poster-num-row">
          <span class="poster-num">{{ number || '—' }}<template v-if="showDuration && duration"> · {{ duration }}分钟</template></span>
          <span v-if="date" class="poster-sub poster-date">{{ date }}</span>
        </span>
        <span v-if="subtitle" class="poster-sub" :title="subtitle">{{ subtitle }}</span>
        <span v-if="hasFoot" class="poster-foot">
          <slot name="foot">
            <span v-if="spec" class="poster-spec" :title="spec">{{ spec }}</span>
          </slot>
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
      <span v-else class="poster-ph">
        <template v-if="placeholderSub">
          <span class="poster-ph-num">{{ number || '·' }}</span>
          <span class="poster-ph-sub">{{ placeholderSub }}</span>
        </template>
        <template v-else>{{ number || '无封面' }}</template>
      </span>

      <!-- 左上角标：单行不换行 -->
      <span v-if="allBadges.length" class="poster-badges" :class="{ 'has-promo': !!rightBadge }">
        <span v-for="(b, i) in allBadges" :key="i" class="badge" :class="b.cls">{{ b.text }}</span>
      </span>

      <!-- 右上角：促销（FREE / 折扣）或 NEW -->
      <span v-if="rightBadge" class="poster-promo" :class="rightBadge.cls">{{ rightBadge.text }}</span>
    </div>

    <!-- 页面自定义悬浮操作组（演员页/订阅页/下载页） -->
    <slot name="acts" />

    <!-- 下载按钮：同级按钮，不再需要 @click.stop -->
    <button
      v-if="showDownload"
      class="poster-dl"
      type="button"
      :class="'tone-' + (dl.tone || 'idle')"
      :disabled="dlOff"
      :title="dl.hint"
      :aria-label="dl.hint || '下载'"
      @click="tapMovie('download')"
    >
      <span v-if="dlState === 'busy'" class="spinner spinner-sm" />
      <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
        <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </button>
  </component>
</template>

<style scoped>
/* 独立层叠上下文：卡内局部层级（1/2/3/4）不外溢盖住吸顶栏与弹层 */
.pcard.poster-card {
  isolation: isolate;
}

/* 整卡点击层：铺满卡片，作为独立按钮盖在封面上，位于卡内最底层 */
.pcard-hit {
  position: absolute;
  inset: 0;
  z-index: var(--z-base);
  display: block;
  width: 100%;
  min-height: 0;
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
  /* 不设 z-index：让封面内的角标（局部 2/3）能盖过整卡点击层（局部 1） */
  transition: opacity var(--t-fast) var(--ease);
}

.pcard-cover img {
  opacity: 0;
  transition: opacity var(--t-view) var(--ease-out);
}
.pcard-cover img.loaded {
  opacity: 1;
}

.poster-dl .spinner {
  border-color: currentColor;
  border-top-color: transparent;
}
</style>
