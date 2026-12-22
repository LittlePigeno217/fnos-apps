<script setup>
/**
 * 题材标签浏览器（发现页 / 广场共用）。
 *
 * 布局：
 *   · 顶部搜索框：120+ 个标签里直接搜，不用翻
 *   · 热门：后端按常用度排好、单独一块（hot=true），最醒目的位置
 *   · 分组：主題 / 角色 / 服裝 / 體型 / 行爲 / 玩法 / 類別 / 時長
 *     标题带数量，标签紧凑排列，方便扫一眼挑一个
 *
 * 只负责展示和点击，不发请求（tg 点选后由父组件去查）。
 */
import { computed, ref } from 'vue'

const props = defineProps({
  tags: { type: Array, default: () => [] },
  /** 只显示该 CLI 分组标签（空串=全部分组） */
  group: { type: String, default: '' },
  /** 当前选中的标签 id（选中态高亮） */
  active: { type: String, default: '' },
})
const emit = defineEmits(['pick'])

const q = ref('')

/** 去掉首尾空白后的小写关键词 */
const kw = computed(() => q.value.trim().toLowerCase())

/** 当前分组范围（空 group 为全部标签） */
const scopeTags = computed(() => {
  if (!props.group) return props.tags
  return props.tags.filter((t) => t && (t.group || '其他') === props.group)
})

const hotTags = computed(() => (props.group ? [] : scopeTags.value.filter((t) => t && t.hot)))

/** 非热门标签按 group 归组，保留后端给的先后顺序；指定分组时保留该组全部标签 */
const groups = computed(() => {
  const out = []
  const idx = new Map()
  for (const t of scopeTags.value) {
    if (!t) continue
    if (!props.group && t.hot) continue
    const name = t.group || '其他'
    if (!idx.has(name)) {
      idx.set(name, out.length)
      out.push({ name, tags: [] })
    }
    out[idx.get(name)].tags.push(t)
  }
  return out
})

/** 搜索结果：热门排前，其余按原顺序（仅当前分组范围内） */
const matched = computed(() => {
  if (!kw.value) return []
  const hit = scopeTags.value.filter((t) => t && String(t.name || '').toLowerCase().includes(kw.value))
  return hit.sort((a, b) => Number(!!b.hot) - Number(!!a.hot))
})

function pick(t) {
  emit('pick', t)
}
</script>

<template>
  <div class="tag-browser">
    <div class="tag-search">
      <svg class="tag-search-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <circle cx="11" cy="11" r="7" />
        <path d="M20 20l-3.5-3.5" stroke-linecap="round" />
      </svg>
      <input
        v-model="q"
        class="input tag-search-inp"
        type="search"
        placeholder="搜题材，如 女教師 / 制服"
        enterkeyhint="search"
        autocapitalize="off"
        autocorrect="off"
        spellcheck="false"
      />
      <button v-if="q" class="tag-search-clear" type="button" aria-label="清空搜索" @click="q = ''">×</button>
    </div>

    <!-- 搜索结果 -->
    <template v-if="kw">
      <div v-if="matched.length" class="tag-sec">
        <div class="sec-title tag-sec-head">
          <span>搜索</span>
          <span class="tag-sec-num">{{ matched.length }}</span>
        </div>
        <div class="tag-chips">
          <button
            v-for="t in matched"
            :key="t.id"
            class="tchip"
            :class="{ hot: t.hot, active: active === t.id }"
            type="button"
            @click="pick(t)"
          >{{ t.name }}</button>
        </div>
      </div>
      <div v-else class="empty empty-compact">
        <p class="empty-title">没有匹配的题材</p>
        <button class="btn btn-sm btn-ghost" type="button" @click="q = ''">清空搜索</button>
      </div>
    </template>

    <!-- 全部题材：热门 + 分组 -->
    <template v-else>
      <div v-if="!scopeTags.length" class="empty empty-compact">
        <p class="empty-title">该分组暂无题材</p>
      </div>
      <template v-else>
      <section v-if="hotTags.length" class="tag-sec">
        <div class="sec-title tag-sec-head">
          <span>热门</span>
          <span class="tag-sec-num">{{ hotTags.length }}</span>
        </div>
        <div class="tag-chips">
          <button
            v-for="t in hotTags"
            :key="t.id"
            class="tchip hot"
            :class="{ active: active === t.id }"
            type="button"
            @click="pick(t)"
          >{{ t.name }}</button>
        </div>
      </section>

      <section v-for="g in groups" :key="g.name" class="tag-sec">
        <div class="sec-title tag-sec-head">
          <span>{{ g.name }}</span>
          <span class="tag-sec-num">{{ g.tags.length }}</span>
        </div>
        <div class="tag-chips">
          <button
            v-for="t in g.tags"
            :key="t.id"
            class="tchip"
            :class="{ active: active === t.id }"
            type="button"
            @click="pick(t)"
          >{{ t.name }}</button>
        </div>
      </section>
      </template>
    </template>
  </div>
</template>

<style scoped>
.tag-browser {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 4px 0 18px;
}

/* 搜索框：走全局 .input 规格（44px / 6px 圆角 / 金聚焦），两侧留出图标位 */
.tag-search {
  position: relative;
  display: flex;
  align-items: center;
}
.tag-search-ico {
  position: absolute;
  left: 12px;
  width: 16px;
  height: 16px;
  color: var(--tx-4);
  pointer-events: none;
}
.tag-search-inp {
  width: 100%;
  padding: 0 38px 0 36px;
  box-sizing: border-box;
  -webkit-appearance: none;
  appearance: none;
}
.tag-search-inp::-webkit-search-cancel-button {
  display: none;
}
.tag-search-clear {
  position: absolute;
  right: 6px;
  width: 32px;
  height: 32px;
  min-height: 0;
  border-radius: var(--r-full);
  color: var(--tx-3);
  font-size: var(--fs-title3);
  line-height: 1;
  background: transparent;
}
.tag-search-clear::after {
  content: "";
  position: absolute;
  inset: -6px;
}

.tag-sec {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.tag-sec-head {
  align-items: baseline;
  gap: 6px;
}
.tag-sec-num {
  font-size: var(--fs-caption2);
  font-weight: 400;
  color: var(--tx-4);
  font-variant-numeric: tabular-nums;
}

.tag-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

/* 普通题材：紧凑胶囊，细边浅底，不抢眼 */
.tchip {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-height: 32px;
  padding: 0 12px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-footnote);
  line-height: 1.2;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
.tchip:active {
  transform: scale(0.96);
}

/* 热门题材：实心主色浅底 + 主色字，比普通略大，一眼看到 */
.tchip.hot {
  min-height: 36px;
  padding: 0 14px;
  border-color: transparent;
  background: var(--ac-dim);
  color: var(--ac);
  font-size: var(--fs-subhead);
  font-weight: 600;
}

/* 选中态：金边 + 淡金底 + 金字（与全局选中语义一致，不做实心金块） */
.tchip.active {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
  font-weight: 600;
}

@media (prefers-reduced-motion: reduce) {
  .tchip { transition: none; }
  .tchip:active { transform: none; }
}

@media (pointer: coarse) {
  .tchip {
    min-height: 38px;
    padding: 0 14px;
    font-size: var(--fs-subhead);
  }
  .tchip.hot {
    min-height: 42px;
    padding: 0 16px;
  }
}

</style>
