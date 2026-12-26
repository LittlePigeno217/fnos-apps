<script setup>
/**
 * 设置面板容器 — 单层面板直达。
 *
 * 层级（2026-12-16 重做后）：
 *   设置总览（SettingsView）→ 具体面板（本组件）
 *
 * 历史：曾是「设置 → [分组] → 面板」三级，用户嫌层级太深、
 * 返回要逐层退，已把分组这一层砍掉。分组只作为设置总览里的归类标题，
 * 点某一项就把它的面板 key 传进来，这里直接渲染该面板，返回一下回到「设置」。
 * 旧的分组分支（GroupPage）与默认分组兜底已移除；未知 key 回退到第一个面板。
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
 *    所有「真正关闭设置页」的入口（遮罩、Esc、右上完成、返回）都先弹确认，
 *    确认后才 emit('close')，避免静默丢改动。
 * 6. **弹层栈协调**（审计 P1-6）：与 ConfirmDialog / Sheet / Lightbox 共用挂在
 *    document 上的 `teaching.modalStack`。有更高层弹窗时，本组件的 Tab 圈定与
 *    Esc / 系统返回都让路，不再用 DOM 选择器嗅探确认框。
 */
import { ref, computed, onMounted, onBeforeUnmount, nextTick } from 'vue'
import DownloaderPanel from './DownloaderPanel.vue'
import RulePanel from './RulePanel.vue'
import ScrapeSettingsPanel from './ScrapeSettingsPanel.vue'
import LibrarySettingsPanel from './LibrarySettingsPanel.vue'
import TranslateSettingsPanel from './TranslateSettingsPanel.vue'
import DataSourcePanel from './DataSourcePanel.vue'
import SystemPanel from './SystemPanel.vue'
import { hasDirtyPanels } from './useDirty'
import ConfirmDialog from '../components/ConfirmDialog.vue'

const props = defineProps({
  /**
   * 直接打开的面板 key（download / scrape / library / translate / sites / system 见 PANELS）。
   * 空或未知值回退到第一个面板。
   */
  initial: { type: String, default: '' },
})

const emit = defineEmits(['close'])

/** 面板 key → 组件与标题 */
const PANELS = {
  downloader: { comp: DownloaderPanel, title: '下载器与保存位置' },
  rules: { comp: RulePanel, title: '订阅规则明细' },
  scrape: { comp: ScrapeSettingsPanel, title: '刮削与命名' },
  library: { comp: LibrarySettingsPanel, title: '媒体库来源' },
  translate: { comp: TranslateSettingsPanel, title: '翻译来源与密钥' },
  sites: { comp: DataSourcePanel, title: 'PT 站点与代理' },
  system: { comp: SystemPanel, title: 'JavDB 与缓存' },
}

/** 兜底面板：传空或未知 key 时打开它 */
const FALLBACK_PANEL = 'downloader'

function resolvePanel(init) {
  return PANELS[init] ? init : FALLBACK_PANEL
}

/** 当前面板 key（单层直达，不再维护导航栈） */
const panelKey = ref(resolvePanel(props.initial || ''))
/** 面板内跳转（如刮削设置 → 标题翻译）来时的上一面板，返回时回到它 */
const previousPanel = ref('')
/** 切换面板前若当前面板有未保存改动，先确认 */
const confirmSwitch = ref(false)
const switchTarget = ref('')
/** 本次待确认的切换是否是「返回来时的面板」 */
const switchIsBack = ref(false)

function doOpenPanel(key, isBack = false) {
  if (!PANELS[key] || key === panelKey.value) return
  navDir.value = isBack ? 'back' : 'forward'
  if (isBack) {
    previousPanel.value = ''
  } else {
    previousPanel.value = panelKey.value
  }
  panelKey.value = key
}

/** 面板内部入口：切到另一个设置面板 */
function openPanel(key) {
  if (!PANELS[key] || key === panelKey.value) return
  if (hasDirtyPanels()) {
    switchTarget.value = key
    switchIsBack.value = false
    confirmSwitch.value = true
    return
  }
  doOpenPanel(key)
}

function onConfirmSwitch() {
  confirmSwitch.value = false
  const key = switchTarget.value
  const isBack = switchIsBack.value
  switchTarget.value = ''
  switchIsBack.value = false
  doOpenPanel(key, isBack)
}

function onCancelSwitch() {
  confirmSwitch.value = false
  switchTarget.value = ''
  switchIsBack.value = false
}

/**
 * 导航方向：首开由外层卡片入场动画承担，不再叠一层横滑；
 * 面板内进入为 forward，返回上一面板为 back。
 */
const navDir = ref('')

/** 当前页标题 */
const title = computed(() => PANELS[panelKey.value]?.title || '设置')

/** 返回按钮的标签：从面板内跳转过来时回到上一个面板，否则回「设置」 */
const backLabel = computed(() =>
  previousPanel.value ? PANELS[previousPanel.value]?.title || '设置' : '设置',
)

/** 当前面板组件 */
const panelComp = computed(() => PANELS[panelKey.value]?.comp || null)

/** 返回：面板内跳转过来就回上一个面板，否则关闭设置页（有未保存改动先确认） */
function back() {
  if (previousPanel.value && PANELS[previousPanel.value]) {
    if (hasDirtyPanels()) {
      switchTarget.value = previousPanel.value
      switchIsBack.value = true
      confirmSwitch.value = true
      return
    }
    const prev = previousPanel.value
    doOpenPanel(prev, true)
    return
  }
  requestClose()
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

/* ---------------------------------------------------------------
 * 弹层栈：与 ConfirmDialog / Sheet / Lightbox 共享（Symbol 挂在 document 上）。
 * 本组件不向栈里压自己的层（它渲染在 #app 内；ConfirmDialog 打开时由栈
 * 统一给 #app 加 inert），只用栈判断「上面是否还有更高层弹窗」。
 * --------------------------------------------------------------- */
const STACK_KEY = Symbol.for('teaching.modalStack')
const rootEl = ref(null)
function modalStack() {
  if (!document[STACK_KEY]) document[STACK_KEY] = []
  return document[STACK_KEY]
}
function hasHigherModal() {
  const stack = modalStack()
  const top = stack[stack.length - 1]
  if (!top) return false
  // 防御：万一栈顶元素挂在本设置页内部，不算更高层
  if (top.el && rootEl.value?.contains(top.el)) return false
  return true
}

/**
 * 系统返回：先收掉确认框；更高层弹窗在场时交给它处理，不连带关设置页；
 * 其余情况走统一关闭确认（有未保存改动时不静默丢弃）。
 */
function handleBack() {
  if (confirmClose.value) {
    onCancelClose()
    return
  }
  if (confirmSwitch.value) {
    onCancelSwitch()
    return
  }
  if (hasHigherModal()) return
  back()
}
defineExpose({ handleBack })

/**
 * 键盘处理（document 冒泡阶段）：
 *   - 更高层弹窗在场（共享栈非空，如面板里的 ConfirmDialog）时全部让路，
 *     Tab 圈定与 Esc 由顶层弹窗自己负责（它在 window 捕获阶段已处理并阻止传播）；
 *   - Tab 焦点圈在设置卡片内（WCAG 2.1.2）；
 *   - Esc 走统一关闭入口，确认框已打开时不重复触发。
 */
function onKeydown(e) {
  if (e.defaultPrevented) return
  if (hasHigherModal()) return
  if (e.key === 'Tab') {
    trapTab(e)
    return
  }
  if (e.key !== 'Escape') return
  if (confirmClose.value) return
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
  <div ref="rootEl" class="sheet-full" @click.self="requestClose">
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
          v-if="panelComp"
          :key="'panel-' + panelKey"
          @back="back"
          @open-panel="openPanel"
        />
      </div>
    </div>

    <!-- 面板内跳转（如刮削设置 → 标题翻译）前当前面板有未保存改动 -->
    <ConfirmDialog
      :model-value="confirmSwitch"
      title="放弃未保存的修改？"
      message="当前面板还有没保存的改动，切换后会丢失这些改动。"
      confirm-text="放弃并切换"
      cancel-text="继续编辑"
      danger
      @update:model-value="confirmSwitch = $event"
      @confirm="onConfirmSwitch"
      @cancel="onCancelSwitch"
    />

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
@media (min-width: 768px) {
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
    border: 1px solid var(--bd);
    border-radius: var(--r-xl);
    box-shadow: var(--sh-float);
    overflow: hidden;
  }
}

.nav {
  display: flex;
  align-items: center;
  gap: 6px;
  /* 刘海屏：安全区高度叠加到 52px 内容区上，不挤扁标题/按钮 */
  min-height: calc(52px + env(safe-area-inset-top, 0px));
  height: auto;
  padding: 0 8px;
  padding-top: env(safe-area-inset-top, 0px);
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
  color: var(--tx-2);
  font-size: var(--fs-body);
  background: transparent;
  -webkit-tap-highlight-color: transparent;
  transition: opacity var(--t-fast) var(--ease), background var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease);
}
.nav-left:hover {
  color: var(--tx-1);
}
.nav-left:focus-visible {
  color: var(--verd);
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
  color: var(--tx-2);
  font-size: var(--fs-body);
  font-weight: 600;
  background: transparent;
  text-align: right;
  -webkit-tap-highlight-color: transparent;
  transition: opacity var(--t-fast) var(--ease), background var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease);
}
.nav-right:hover {
  color: var(--tx-1);
}
.nav-right:focus-visible {
  color: var(--verd);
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
  padding: 12px 16px; /* 与各视图 .view 的 12px 16px 内容节奏一致 */
  padding-bottom: calc(20px + env(safe-area-inset-bottom));
}

/* 二级导航：进入/返回按方向轻微横滑淡入，回答用户的「进」与「退」 */
@media (prefers-reduced-motion: no-preference) {
  .nav-body.nav-forward > * {
    animation: settings-nav-forward var(--t-view) var(--ease-out) both;
  }
  .nav-body.nav-back > * {
    animation: settings-nav-back var(--t-view) var(--ease-out) both;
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
