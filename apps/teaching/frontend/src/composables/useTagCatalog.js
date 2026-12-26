/**
 * 广场题材分类目录：懒加载一次 /api/tags，按 6 个白名单分组聚合。
 *
 * 只读快照、不新增接口；失败可重试，不在每次打开浮层时重新请求。
 */
import { reactive, computed } from 'vue'
import { api } from '../api'

/** 广场展示的 6 个题材分组（顺序与快照种子一致） */
export const PT_TAG_GROUPS = [
  { id: 'subject', name: '主題' },
  { id: 'role', name: '角色' },
  { id: 'cloth', name: '服裝' },
  { id: 'body', name: '體型' },
  { id: 'behavior', name: '行爲' },
  { id: 'play_method', name: '玩法' },
]
const GROUP_IDS = new Set(PT_TAG_GROUPS.map((g) => g.id))

/** 从扁平 tags 聚合出 6 组选项（保留规范键 category_id:id） */
export function buildPtTagGroups(tags) {
  const map = new Map()
  for (const def of PT_TAG_GROUPS) {
    map.set(def.id, { id: def.id, name: def.name, options: [] })
  }
  for (const t of tags || []) {
    const cid = String(t?.category_id || '')
    if (!GROUP_IDS.has(cid)) continue
    const key = String(t?.key || (cid && t?.id ? `${cid}:${t.id}` : ''))
    if (!key) continue
    const group = map.get(cid)
    group.options.push({
      key,
      id: String(t?.id || ''),
      name: String(t?.name || key),
      group: group.name,
      category_id: cid,
    })
  }
  return PT_TAG_GROUPS.map((def) => map.get(def.id))
}

export function useTagCatalog() {
  const state = reactive({
    loading: false,
    loaded: false,
    error: '',
    tags: [],
    groups: [],
  })
  let seq = 0

  async function load(force = false) {
    if (state.loading) return
    if (state.loaded && !force) return
    const token = ++seq
    state.loading = true
    state.error = ''
    try {
      const d = await api.tags()
      if (token !== seq) return
      if (d?.source === 'builtin') {
        // 快照不可用时 /api/tags 回内置热标签，不含 6 组明细，按不可用处理
        state.tags = []
        state.groups = []
        state.loaded = false
        state.error = 'unavailable'
        return
      }
      const tags = Array.isArray(d?.tags) ? d.tags : []
      const groups = buildPtTagGroups(tags)
      if (!groups.some((g) => g.options.length)) {
        state.tags = []
        state.groups = []
        state.loaded = false
        state.error = 'unavailable'
        return
      }
      state.tags = tags
      state.groups = groups
      state.loaded = true
    } catch (e) {
      if (token !== seq) return
      state.tags = []
      state.groups = []
      state.loaded = false
      state.error = e?.message || 'unavailable'
    } finally {
      if (token === seq) state.loading = false
    }
  }

  function findTag(key) {
    if (!key) return null
    return state.tags.find((t) => t && t.key === key) || null
  }

  function groupOf(categoryId) {
    return state.groups.find((g) => g.id === categoryId) || null
  }

  return { state, load, findTag, groupOf, groups: computed(() => state.groups) }
}
