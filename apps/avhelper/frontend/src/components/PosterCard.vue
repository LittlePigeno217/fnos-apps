<script setup>
/**
 * 海报卡片 — 移动端核心展示单元。
 *
 * 封面 3:4 竖图，信息精简（番号 + 角标 + 磁力数）。
 * 触摸有按压反馈，点击打开详情。
 */
import { computed, ref } from 'vue'
import { dlMeta, dlDisabled } from '../dlState'
import { mediaUrl } from '../api'

const props = defineProps({
  movie: { type: Object, required: true },
  showBadges: { type: Boolean, default: true },
  /** 是否显示右下角下载按钮（发现页/搜索页传 true，其他场景不显示） */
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
  <div class="pcard" @click="emit('tap', movie)">
    <div class="pcard-cover">
      <img
        v-if="hasImg"
        :src="cover"
        :alt="number"
        referrerpolicy="no-referrer"
        loading="lazy"
        decoding="async"
        :class="{ loaded: imgLoaded }"
        @load="imgLoaded = true"
        @error="imgFailed = true"
      />
      <div v-else class="pcard-noimg">
        <span>{{ number || '无图' }}</span>
      </div>

      <!-- 左上角标 -->
      <div v-if="showBadges" class="pcard-badges">
        <span v-if="cnsub" class="badge badge-cnsub">中字</span>
        <span v-if="isUncensored" class="badge badge-uncensored">无码</span>
        <span v-if="crack" class="badge badge-crack">{{ crack }}</span>
      </div>

      <!-- 右上 NEW -->
      <span v-if="isNew" class="pcard-new">NEW</span>

      <!-- 底部渐变信息 -->
      <div class="pcard-foot">
        <span class="pcard-num">{{ number }}</span>
        <span v-if="duration" class="pcard-dur">{{ duration }} 分钟</span>
      </div>
    </div>

    <div class="pcard-meta">
      <div class="pcard-title clamp-2">{{ title }}</div>
      <div class="pcard-sub">
        <!--
          下载按钮 —— 直接照抄广场页 .pt-dl-btn 的胶囊样式。
          2026-12-12 用户反馈：之前在封面上画的圆形 ↓ 图标太丑，
          要求「直接抄广场页的」。现在两边是同一个按钮外观：
          蓝底「下载」→ 绿底「✅ 已下载」→ 灰底「↺ 曾下载」。
        -->
        <button
          v-if="showDownload"
          class="pcard-dl"
          :class="'tone-' + (dl.tone || 'idle')"
          :disabled="dlOff"
          :title="dl.hint"
          @click.stop="emit('download', movie)"
        >
          <span v-if="dlState === 'busy'" class="pcard-dl-spin" />
          {{ dl.label }}
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.pcard {
  cursor: pointer;
  transition: transform var(--t-fast) var(--ease-ios);
  -webkit-user-select: none;
  user-select: none;
  /* HIG: 触摸目标不小于 44pt */
  min-height: var(--touch-min);
}
.pcard:active {
  transform: scale(0.96);
}

.pcard-cover {
  position: relative;
  /* ⚠️ 2026-12-12 严格对齐原插件：377/538 竖版 + cover + 贴右裁切。
   *
   * 图源实测（2026-12-12 用 vision 逐张确认）：dmm 的 xxxpl.jpg 是
   * **DVD 封套展开图**，不是单张横图 ——
   *   左半边 = 封底（截图墙 / 剧情简介 / 条形码 / 价格标签）
   *   右半边 = 封面（女优画面 + 标题 + 厂牌 Logo）
   *   中间约 4px 竖折痕（书脊折边）
   *
   * 所以必须贴右裁切，把右半边那段封面切出来 —— 这和原插件
   * （javdb 封套展开图）是同一套结构、同一个做法。
   *
   * 裁切计算（800×538 那档）：
   *   盒子 377/538 → 盒子宽 = 538 × 0.7007 = 377
   *   图高 538 = 盒子高 → 缩放比 1:1，横向溢出 800-377 = 423
   *   object-position: 100% → 显示 [423, 800]，左缘 423
   *   折痕实测 [419, 422] → 423 正好在折痕右侧，封面完整、左边干净
   *
   * 注意：绝不能用居中（默认 50%），会正好切在折痕上，
   * 看到「半张封底 + 半张封面」。
   */
  aspect-ratio: 377 / 538;
  border-radius: var(--r-l);
  overflow: hidden;
  background: linear-gradient(145deg, var(--bg-3), var(--bg-2));
}

.pcard-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  /* 贴右：取封套展开图的右半边（封面），避开左侧封底与中间折痕 */
  object-position: 100% 50%;
  display: block;
  opacity: 0;
  transition: opacity 0.28s var(--ease);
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
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-4);
  background: var(--bg-2);
}

.pcard-badges {
  position: absolute;
  top: 6px;
  left: 6px;
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
  max-width: calc(100% - 40px);
}

.pcard-new {
  position: absolute;
  top: 6px;
  right: 6px;
  height: 16px;
  padding: 0 5px;
  border-radius: var(--r-full);
  background: var(--err);
  color: #fff;
  font-size: var(--fs-caption2);
  font-weight: 700;
  display: flex;
  align-items: center;
  letter-spacing: 0.02em;
}

/*
 * 下载按钮 —— 照抄广场页 .pt-dl-btn（2026-12-12 用户要求「直接抄广场页的」）
 *
 * 之前是封面右下角一个圆形 ↓ 图标，用户反馈太丑。
 * 现在改成和信息区同行的小胶囊按钮，视觉上就是广场页那个：
 *   蓝底白字「下载」→ 绿底「✅ 已下载」→ 灰底「↺ 曾下载」
 *
 * 配色走 dlState.js 的 tone，与广场页一套语义，两处改一处生效。
 */
.pcard-dl {
  flex: none;
  margin-left: auto;        /* 推到行尾，和广场页按钮靠右一致 */
  padding: 2px 8px;
  font-size: 11px;
  font-weight: 600;
  font-family: inherit;
  border: 0;
  border-radius: 6px;
  cursor: pointer;
  background: var(--ac);
  color: #fff;
  white-space: nowrap;
  min-height: 22px;
  line-height: 1.35;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  transition: opacity 0.15s ease;
}

.pcard-dl:active:not(:disabled) {
  opacity: 0.75;
}

/* ---------- 配色：与广场页 .pt-dl-btn 完全一致 ---------- */

/* 已下载 / 已提交：绿 */
.pcard-dl.tone-ok {
  background: var(--ok-dim, rgba(48, 209, 88, 0.18));
  color: var(--ok, #30d158);
}

/* 已暂停：黄 */
.pcard-dl.tone-warn {
  background: var(--warn-dim, rgba(255, 214, 10, 0.16));
  color: var(--warn, #ffd60a);
}

/* 曾下载：灰色描边不填色 —— 比「已下载」淡，但和「从没下过」能区分 */
.pcard-dl.tone-muted {
  background: transparent;
  color: var(--tx-3, #8e8e93);
  box-shadow: inset 0 0 0 1px var(--bd, rgba(255, 255, 255, 0.16));
}

/* 下载中 / 提交中：蓝字淡底 */
.pcard-dl.tone-busy {
  background: var(--ac-dim, rgba(10, 132, 255, 0.16));
  color: var(--ac, #0a84ff);
}

.pcard-dl:disabled {
  cursor: default;
  opacity: 0.55;
}

/* 转圈：和广场页 .dl-spin 同一套写法 */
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
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .pcard-dl-spin { animation-duration: 2s; }
}

.pcard-foot {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  padding: 20px 9px 7px;
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 6px;
  background: linear-gradient(to top, rgba(0, 0, 0, 0.88) 25%, transparent);
  pointer-events: none;
}

.pcard-num {
  font-size: var(--fs-footnote);
  font-weight: 700;
  color: #fff;
  letter-spacing: 0.01em;
  text-shadow: 0 1px 3px rgba(0, 0, 0, 0.9);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pcard-dur {
  font-size: var(--fs-caption2);
  color: #fff;
  font-variant-numeric: tabular-nums;
  flex-shrink: 0;
  /* 「120 分钟」比原来的「120′」宽，禁止折行（否则"分钟"会掉到第二行） */
  white-space: nowrap;
  /* 加半透明底，复杂封面上也清晰（视觉检查反馈） */
  padding: 1px 5px;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.55);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}

.pcard-meta {
  padding: 8px 3px 0;
}

.pcard-title {
  font-size: var(--fs-footnote);
  line-height: 1.4;
  color: var(--tx-2);
  min-height: 2.8em;
}

.pcard-sub {
  margin-top: 4px;
  /* 只剩下载按钮了（2026-12-15 用户要求不显示磁力数），右对齐 */
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  min-height: 22px;
}
</style>
