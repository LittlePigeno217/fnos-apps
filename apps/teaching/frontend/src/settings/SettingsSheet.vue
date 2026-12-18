<script setup>
/**
 * 设置容器 — 两级导航栈。
 *
 * 层级（2026-12-16 重做后）：
 *   设置 → 具体面板       （从「设置」平铺项直达，返回一下回「设置」）
 *
 * 历史：曾是「设置 → [分组] → 面板」三级，用户嫌层级太深、
 * 返回要逐层退，已把分组这一层砍掉。分组卡片改为直接铺在「设置」页，
 * 点某一项就把它的面板 key 传进来，这里只压一层栈。
 *
 * ⚠️ 2026-12-08：「媒体库」分组已移除（用户不需要媒体库设置）。
 *   原「媒体服务器」面板删除。
 *
 * ⚠️ 2026-12-10：「通知推送」面板已删除（用户选 A = 撤掉整个面板）。
 *   原因：本服务是独立进程，没有宿主页面的 post_message 通道，
 *   13 个渠道一个都发不出去，面板属于「能配不能用」的空转功能。
 *   用户偏好：宁可撤掉面板也不留半成品。
 *
 * 设计要点
 * --------
 * 1. **栈式导航**：数组维护路径，返回就是 pop。面板直达时栈只有一层，
 *    back() 直接 emit('close') 关闭，不会停在空的分组页。
 * 2. **返回标签永远等于上一级标题**：面板直达上一级是「设置」。
 * 3. **完成按钮关闭**：右上「完成」随时回到「设置」页面。
 * 4. **遮罩点击 / Esc 关闭**（2026-12-16）：桌面点卡片外的遮罩、或按 Esc，
 *    都关闭回到「设置」。手机端为全屏 sheet，没有遮罩区，用左上/右上按钮返回。
 * 5. **未保存改动二次确认**（2026-12-16 P1-7）：任一挂载中的面板 dirty 时，
 *    所有「真正关闭设置页」的入口（遮罩、Esc、右上关闭、栈底返回）都先弹确认，
 *    确认后才 emit('close')，避免静默丢改动。面板之间的返回不受影响。
 */
import { ref, computed, onMounted, onBeforeUnmount, nextTick } from 'vue'
import GroupPage from './GroupPage.vue'
import RulePanel from './RulePanel.vue'
import SitesPanel from './SitesPanel.vue'
import DownloaderPanel from './DownloaderPanel.vue'
import ScrapePanel from './ScrapePanel.vue'
import CachePanel from './CachePanel.vue'
import BtPanel from './BtPanel.vue'
import ProxyPanel from './ProxyPanel.vue'
import GeneralPanel from './GeneralPanel.vue'
import TranslatePanel from './TranslatePanel.vue'
import AboutPanel from './AboutPanel.vue'
import LogsPanel from './LogsPanel.vue'
import { GROUPS } from './meta'
import { hasDirtyPanels } from './useDirty'
import ConfirmDialog from '../components/ConfirmDialog.vue'

const props = defineProps({
  /**
   * 直接打开某个位置：
   *   ''            → 设置首页
   *   'download'    → 「下载」分组
   *   'rule'        → 「订阅规则」面板
   */
  initial: { type: String, default: '' },
})

const emit = defineEmits(['close'])

/**
 * 面板 → 所属分组。
 *
 * ⚠️ group 必须写 GROUPS 的 slug（g-download / g-source / g-system），
 * 不能写 'download' 这类简称 —— 返回栈里存的是分组 slug，
 * 写简称会导致返回分组页时 GroupPage 找不到分组、显示「分组不存在」。
 */
const PANELS = {
  rule: { comp: RulePanel, title: '订阅规则', group: 'g-download' },
  downloader: { comp: DownloaderPanel, title: '下载配置', group: 'g-download' },
  scrape: { comp: ScrapePanel, title: '刮削设置', group: 'g-download' },
  sites: { comp: SitesPanel, title: 'PT 站点', group: 'g-source' },
  bt: { comp: BtPanel, title: 'BT 资源', group: 'g-source' },
  proxy: { comp: ProxyPanel, title: '代理设置', group: 'g-source' },
  general: { comp: GeneralPanel, title: '运行状态', group: 'g-system' },
  translate: { comp: TranslatePanel, title: '标题翻译', group: 'g-system' },
  cache: { comp: CachePanel, title: '缓存管理', group: 'g-system' },
  log: { comp: LogsPanel, title: '运行日志', group: 'g-system' },
  about: { comp: AboutPanel, title: '关于应用', group: 'g-system' },
}

const GROUP_TITLES = Object.fromEntries(GROUPS.map((g) => [g.slug, g.title]))

/**
 * 导航栈。每层：{ kind: 'group' | 'panel', key }
 *
 * 2026-12-16 起主路径是面板直达：「设置」平铺项点一下，传进来的是面板 key，
 * 这里只压一层 [{panel}]，返回一次就关闭回「设置」。
 * 分组（group）分支保留作兼容：若别处以分组 slug 打开，仍进分组页。
 */
function buildInitialStack(init) {
  // 面板直达：只压面板一层，上一级就是「设置」，back() 一次即关闭。
  const p = PANELS[init]
  if (p) {
    return [{ kind: 'panel', key: init }]
  }

  // 兼容：以分组 slug 打开（历史入口），进分组页再选面板。
  if (GROUP_TITLES[init]) {
    return [{ kind: 'group', key: init }]
  }

  // 兜底：默认第一个分组
  const first = GROUPS[0]?.slug || ''
  return [{ kind: 'group', key: first }]
}

const stack = ref(buildInitialStack(props.initial || ''))
/** 导航方向：进入面板从右进来，返回从左进来 */
const navDir = ref('forward')

const top = computed(() => stack.value[stack.value.length - 1])

/** 当前页标题 */
const title = computed(() => {
  const t = top.value
  if (t.kind === 'panel') return PANELS[t.key].title
  return GROUP_TITLES[t.key] || ''
})

/** 返回按钮的标签 = 上一级标题；栈底（分组）时返回「设置」 */
const backLabel = computed(() => {
  if (stack.value.length <= 1) return '设置'
  const parent = stack.value[stack.value.length - 2]
  if (parent.kind === 'group') return GROUP_TITLES[parent.key] || '设置'
  return '设置'
})

const panelComp = computed(() => (top.value.kind === 'panel' ? PANELS[top.value.key].comp : null))
const groupKey = computed(() => {
  const t = top.value
  if (t.kind === 'group') return t.key
  if (t.kind === 'panel') return PANELS[t.key].group
  return ''
})

function pushPanel(k) {
  navDir.value = 'forward'
  stack.value = [...stack.value, { kind: 'panel', key: k }]
}

/** 返回上一级；已在栈底层则关闭（回「设置」页面） */
function back() {
  if (stack.value.length <= 1) {
    requestClose()
    return
  }
  navDir.value = 'back'
  stack.value = stack.value.slice(0, -1)
}

/** 关闭确认框是否打开 */
const confirmClose = ref(false)

/** 真正关闭设置页（只在无未保存改动、或用户确认放弃后调用） */
function doClose() {
  emit('close')
}

/**
 * 统一关闭入口：任一挂载面板 dirty 就先弹确认，确认后才真正关闭。
 * 遮罩、Esc、右上关闭、栈底返回都走这里。
 */
function requestClose() {
  if (hasDirtyPanels()) {
    confirmClose.value = true
    return
  }
  doClose()
}

function onConfirmClose() {
  confirmClose.value = false
  doClose()
}

function onCancelClose() {
  confirmClose.value = false
}

/**
 * 系统返回：先收掉确认框；有未保存改动时仍走统一关闭确认，不静默丢弃。
 * 面板内部自己的确认框打开时，返回交给它处理，不连带关设置页。
 */
function handleBack() {
  if (confirmClose.value) {
    onCancelClose()
    return
  }
  // 子面板自带的确认框正在显示时，返回交给它处理，不连带关设置页。
  // 注意排除 Transition 退场残留（opacity 0 / cd-leave-*），否则会误判为还在显示。
  const mask = document.querySelector('.cd-mask')
  if (
    mask &&
    !mask.classList.contains('cd-leave-active') &&
    getComputedStyle(mask).opacity !== '0'
  ) return
  requestClose()
}
defineExpose({ handleBack })

/**
 * Esc 关闭：只响应真正按在本容器上的 Esc，不拦截子面板可能打开的输入/确认框。
 * 关闭确认框已打开时不再响应 Esc，避免重复触发。
 */
function onKeydown(e) {
  if (e.defaultPrevented) return
  // Tab 焦点圈在弹层内（WCAG 2.1.2）
  if (e.key === 'Tab') {
    trapTab(e)
    return
  }
  if (e.key !== 'Escape') return
  if (confirmClose.value) return
  // 子面板自带的确认框（ConfirmDialog 统一用 .cd-mask）打开时，
  // Esc 交给弹窗自己处理，不要连带关掉设置页。
  if (document.querySelector('.cd-mask')) return
  requestClose()
}

/**
 * 焦点管理（WCAG 2.4.3 / 2.1.2）：
 *   挂载时焦点移入弹层；Tab 循环圈住；卸载时归还触发元素。
 */
const cardEl = ref(null)
let restoreEl = null
const FOCUSABLE =
  'button:not([disabled]),[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'

function trapTab(e) {
  if (!cardEl.value) return
  const els = [...cardEl.value.querySelectorAll(FOCUSABLE)].filter(
    (el) => el.offsetParent !== null,
  )
  if (!els.length) {
    e.preventDefault()
    cardEl.value.focus()
    return
  }
  const first = els[0]
  const last = els[els.length - 1]
  const active = document.activeElement
  if (e.shiftKey && (active === first || !cardEl.value.contains(active))) {
    e.preventDefault()
    last.focus()
  } else if (!e.shiftKey && (active === last || !cardEl.value.contains(active))) {
    e.preventDefault()
    first.focus()
  }
}

onMounted(() => {
  document.addEventListener('keydown', onKeydown)
  // 记住触发元素 + 焦点移入弹层（等面板渲染完）
  restoreEl = document.activeElement
  nextTick(() => {
    const els = cardEl.value
      ? [...cardEl.value.querySelectorAll(FOCUSABLE)].filter((el) => el.offsetParent !== null)
      : []
    ;(els[0] || cardEl.value)?.focus?.()
  })
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onKeydown)
  // 焦点归还触发元素（元素已卸载时不管）
  if (restoreEl && document.contains(restoreEl)) {
    try { restoreEl.focus() } catch { /* 元素不可聚焦时忽略 */ }
  }
  restoreEl = null
})
</script>

<template>
  <div class="sheet-full" @click.self="requestClose">
    <!-- 卡片：桌面居中一张，手机占满全屏 -->
    <div ref="cardEl" class="sheet-card" role="dialog" aria-modal="true" aria-label="设置" tabindex="-1">
      <!-- 导航栏 -->
      <header class="nav">
        <button v-if="backLabel" class="nav-left" @click="back">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" class="nav-chev">
            <path d="M15 5l-7 7 7 7" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          <span class="nav-back-text">{{ backLabel }}</span>
        </button>
        <span v-else class="nav-left nav-placeholder"></span>

        <span class="nav-title">{{ title }}</span>

        <button class="nav-right" @click="requestClose">完成</button>
      </header>

      <!-- 内容 -->
      <div class="nav-body" :class="'nav-' + navDir">
        <component
          :is="panelComp"
          v-if="top.kind === 'panel'"
          :key="'panel-' + top.key"
          @back="back"
        />
        <GroupPage v-else :key="'group-' + groupKey" :group-key="groupKey" @open="pushPanel" />
      </div>
    </div>

    <!-- 未保存改动：关闭前二次确认 -->
    <ConfirmDialog
      :model-value="confirmClose"
      title="放弃未保存的修改？"
      message="当前设置还没有保存，关闭后会丢失这些改动。"
      confirm-text="放弃并关闭"
      cancel-text="继续编辑"
      danger
      @update:model-value="confirmClose = $event"
      @confirm="onConfirmClose"
      @cancel="onCancelClose"
    />
  </div>
</template>

<style scoped>
.sheet-full {
  position: fixed;
  inset: 0;
  z-index: var(--z-fullscreen);
  background: var(--bg-0);
  display: flex;
  flex-direction: column;
}

/* 卡片：手机端占满（flex:1），视觉与改动前一致；桌面端由下面的媒体查询居中成一张卡。 */
.sheet-card {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  outline: none; /* tabindex=-1 编程聚焦容器，不显示焦点环 */
}

/* 桌面：遮罩 + 居中卡片。nav 和 body 同属一张卡，宽度一致、有圆角边框阴影。
   点卡片外的遮罩（.sheet-full 自身）由 @click.self 关闭。 */
@media (min-width: 900px) {
  .sheet-full {
    background: rgba(0, 0, 0, 0.6);
    backdrop-filter: blur(6px);
    -webkit-backdrop-filter: blur(6px);
    align-items: center;
    justify-content: center;
    padding: 40px 24px;
  }
  .sheet-card {
    flex: none;
    width: min(760px, 88vw);
    max-width: 100%;
    height: min(840px, 88vh);
    background: var(--bg-0);
    border: 1px solid var(--bd-2);
    border-radius: 16px;
    box-shadow: 0 24px 80px rgba(0, 0, 0, 0.5);
    overflow: hidden;
  }
}

.nav {
  display: flex;
  align-items: center;
  gap: 6px;
  height: 52px;
  padding: 0 8px;
  padding-top: env(safe-area-inset-top);
  background: var(--bg-1);
  border-bottom: 1px solid var(--bd);
  flex-shrink: 0;
}

.nav-left {
  display: flex;
  align-items: center;
  gap: 1px;
  min-width: 76px;
  max-width: 40%;
  height: 44px;
  padding: 0 8px 0 4px;
  color: var(--ac);
  font-size: var(--fs-body);
  background: transparent;
  -webkit-tap-highlight-color: transparent;
}
.nav-left:active {
  opacity: 0.5;
}
.nav-chev {
  width: 19px;
  height: 19px;
  flex: none;
}
.nav-back-text {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.nav-placeholder {
  min-width: 76px;
}

.nav-title {
  flex: 1;
  text-align: center;
  font-size: var(--fs-headline);
  font-weight: 600;
  color: var(--tx-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.nav-right {
  min-width: 76px;
  height: 44px;
  padding: 0 8px;
  color: var(--ac);
  font-size: var(--fs-body);
  font-weight: 600;
  background: transparent;
  text-align: right;
  -webkit-tap-highlight-color: transparent;
}
.nav-right:active {
  opacity: 0.5;
}

.nav-body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  overscroll-behavior: contain;
  padding: 12px;
  padding-bottom: calc(20px + env(safe-area-inset-bottom));
}

/* 二级导航：进入/返回按方向轻微横滑淡入，回答用户的「进」与「退」 */
@media (prefers-reduced-motion: no-preference) {
  .nav-body.nav-forward > * {
    animation: settings-nav-forward 0.22s var(--ease) both;
  }
  .nav-body.nav-back > * {
    animation: settings-nav-back 0.22s var(--ease) both;
  }
}
@keyframes settings-nav-forward {
  from { opacity: 0; transform: translateX(20px); }
  to { opacity: 1; transform: translateX(0); }
}
@keyframes settings-nav-back {
  from { opacity: 0; transform: translateX(-20px); }
  to { opacity: 1; transform: translateX(0); }
}
</style>
