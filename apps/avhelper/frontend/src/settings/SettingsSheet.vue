<script setup>
/**
 * 设置容器 — 三级导航栈。
 *
 * 层级（用户要的路径）：
 *   我的 → 设置 → [下载 | 数据源 | 系统] → 具体面板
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
 * 1. **栈式导航**：用数组维护路径，返回就是 pop，天然支持任意深度。
 *    之前用 current/groupKey 两个变量拼，层级一多就乱。
 * 2. **返回标签永远等于上一级标题**：在面板里返回显示分组名，
 *    在分组里返回显示「设置」。不会出现「点了返回却写着别的名字」。
 * 3. **首页没有返回按钮**：首页的上一级是「我的」页面，用右上「完成」关闭。
 */
import { ref, computed } from 'vue'
import GroupPage from './GroupPage.vue'
import RulePanel from './RulePanel.vue'
import SitesPanel from './SitesPanel.vue'
import DownloaderPanel from './DownloaderPanel.vue'
import ScrapePanel from './ScrapePanel.vue'
import CachePanel from './CachePanel.vue'
import DownloadPanel from './DownloadPanel.vue'
import BtPanel from './BtPanel.vue'
import ProxyPanel from './ProxyPanel.vue'
import GeneralPanel from './GeneralPanel.vue'
import TranslatePanel from './TranslatePanel.vue'
import AboutPanel from './AboutPanel.vue'
import { GROUPS } from './meta'

const props = defineProps({
  /**
   * 直接打开某个位置：
   *   ''            → 设置首页
   *   'download'    → 「下载」分组
   *   'rule'        → 「下载规则」面板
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
  rule: { comp: RulePanel, title: '下载规则', group: 'g-download' },
  download: { comp: DownloadPanel, title: '下载设置', group: 'g-download' },
  downloader: { comp: DownloaderPanel, title: '下载器', group: 'g-download' },
  scrape: { comp: ScrapePanel, title: '刮削', group: 'g-download' },
  sites: { comp: SitesPanel, title: 'PT 站点', group: 'g-source' },
  bt: { comp: BtPanel, title: 'BT 资源源', group: 'g-source' },
  proxy: { comp: ProxyPanel, title: '网络代理', group: 'g-source' },
  general: { comp: GeneralPanel, title: 'JavDB 与运行', group: 'g-system' },
  translate: { comp: TranslatePanel, title: '标题翻译', group: 'g-system' },
  cache: { comp: CachePanel, title: '缓存', group: 'g-system' },
  about: { comp: AboutPanel, title: '关于', group: 'g-system' },
}

const GROUP_TITLES = Object.fromEntries(GROUPS.map((g) => [g.slug, g.title]))

/**
 * 导航栈。每层：{ kind: 'group' | 'panel', key }
 * 栈底永远是分组 —— 「设置」这一层已取消，分组列表直接铺在「我的」页面里，
 * 所以从这里打开时一定已经带着分组。
 */
function buildInitialStack(init) {
  /*
   * ⚠️ 必须先查分组，再查面板。
   *
   * 分组 slug 和面板 key 有重名：'download' 既是「下载」分组，
   * 也是「下载设置」面板。如果先查面板，点「下载」会直接跳过分组页
   * 进到「下载设置」—— 用户看到的就是「点下载直接进了下载设置」。
   *
   * （原注释里还有一个 'library' 重名案例，媒体库分组已移除，不再适用。）
   */
  if (GROUP_TITLES[init]) {
    return [{ kind: 'group', key: init }]
  }

  // 是面板？带出它所属的分组，返回时回到分组页
  const p = PANELS[init]
  if (p) {
    return [
      { kind: 'group', key: p.group },
      { kind: 'panel', key: init },
    ]
  }

  // 兜底：默认第一个分组
  const first = GROUPS[0]?.slug || ''
  return [{ kind: 'group', key: first }]
}

const stack = ref(buildInitialStack(props.initial || ''))

const top = computed(() => stack.value[stack.value.length - 1])

/** 当前页标题 */
const title = computed(() => {
  const t = top.value
  if (t.kind === 'panel') return PANELS[t.key].title
  return GROUP_TITLES[t.key] || ''
})

/** 返回按钮的标签 = 上一级标题；栈底（分组）时返回「我的」 */
const backLabel = computed(() => {
  if (stack.value.length <= 1) return '我的'
  const parent = stack.value[stack.value.length - 2]
  if (parent.kind === 'group') return GROUP_TITLES[parent.key] || '我的'
  return '我的'
})

const panelComp = computed(() => (top.value.kind === 'panel' ? PANELS[top.value.key].comp : null))
const groupKey = computed(() => {
  const t = top.value
  if (t.kind === 'group') return t.key
  if (t.kind === 'panel') return PANELS[t.key].group
  return ''
})

function pushPanel(k) {
  stack.value = [...stack.value, { kind: 'panel', key: k }]
}

/** 返回上一级；已在分组层则关闭（回「我的」页面） */
function back() {
  if (stack.value.length <= 1) {
    emit('close')
    return
  }
  stack.value = stack.value.slice(0, -1)
}
</script>

<template>
  <div class="sheet-full">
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

      <button class="nav-right" @click="emit('close')">完成</button>
    </header>

    <!-- 内容 -->
    <div class="nav-body">
      <component :is="panelComp" v-if="top.kind === 'panel'" @back="back" />
      <GroupPage v-else :group-key="groupKey" @open="pushPanel" />
    </div>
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

/* 桌面：居中面板（见 app.css 的 min-width:900px 段）。
   这里只负责让 nav + body 竖排成一块，宽度交给媒体查询控制。 */
@media (min-width: 900px) {
  .sheet-full {
    background: rgba(0, 0, 0, 0.6);
    backdrop-filter: blur(6px);
    -webkit-backdrop-filter: blur(6px);
    align-items: center;
    justify-content: center;
    padding: 40px 24px;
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
</style>
