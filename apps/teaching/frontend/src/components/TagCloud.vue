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
  /** 当前选中的标签 id（选中态高亮） */
  active: { type: String, default: '' },
})
const emit = defineEmits(['pick'])

const q = ref('')

/** 去掉首尾空白后的小写关键词 */
const kw = computed(() => q.value.trim().toLowerCase())

const hotTags = computed(() => props.tags.filter((t) => t && t.hot))

/** 非热门标签按 group 归组，保留后端给的先后顺序 */
const groups = computed(() => {
  const out = []
  const idx = new Map()
  for (const t of props.tags) {
    if (!t || t.hot) continue
    const name = t.group || '其他'
    if (!idx.has(name)) {
      idx.set(name, out.length)
      out.push({ name, tags: [] })
    }
    out[idx.get(name)].tags.push(t)
  }
  return out
})

/** 搜索结果：热门排前，其余按原顺序 */
const matched = computed(() => {
  if (!kw.value) return []
  const hit = props.tags.filter((t) => t && String(t.name || '').toLowerCase().includes(kw.value))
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
        class="tag-search-inp"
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
        <div class="tag-sec-head">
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
      <div v-else class="tag-empty">
        <p class="tag-empty-title">没有匹配的题材</p>
        <button class="tag-empty-btn" type="button" @click="q = ''">清空搜索</button>
      </div>
    </template>

    <!-- 全部题材：热门 + 分组 -->
    <template v-else>
      <section v-if="hotTags.length" class="tag-sec">
        <div class="tag-sec-head">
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
        <div class="tag-sec-head">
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
  </div>
</template>

<style scoped>
.tag-browser {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 4px 0 18px;
}

/* 搜索框：贴着内容宽度，圆角胶囊，图标在左 */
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
  min-height: var(--touch-min, 44px);
  padding: 0 38px 0 36px;
  border-radius: var(--r-full);
  border: 1px solid var(--bd);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-subhead);
  box-sizing: border-box;
  -webkit-appearance: none;
  appearance: none;
}
.tag-search-inp::placeholder {
  color: var(--tx-4);
}
.tag-search-inp:focus {
  outline: none;
  border-color: var(--ac);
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
  border-radius: 999px;
  color: var(--tx-3);
  font-size: 18px;
  line-height: 1;
  background: transparent;
}

.tag-sec {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.tag-sec-head {
  display: flex;
  align-items: baseline;
  gap: 6px;
  padding: 0 2px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-2);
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
  border-radius: var(--r-full);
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

/* 选中态 */
.tchip.active {
  background: var(--ac);
  border-color: var(--ac);
  color: var(--ink);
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

.tag-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 28px 0;
}
.tag-empty-title {
  margin: 0;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
}
.tag-empty-btn {
  min-height: 36px;
  padding: 0 14px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--ac);
  background: transparent;
}
</style>
