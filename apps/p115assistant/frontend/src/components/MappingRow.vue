<template>
  <tr class="upload-map-row" :class="{ editing }" :data-mid="m.id || undefined">
    <td class="col-name" data-role="name-cell">
      <span
        v-if="!nameEditing"
        class="name-view mono"
        data-role="name-view"
        role="button"
        tabindex="0"
        :title="(m.name || '未命名配对') + '（点重命名）'"
        @click="beginNameEdit"
        @keydown.enter.prevent="beginNameEdit"
        @keydown.space.prevent="beginNameEdit"
      >{{ m.name || '未命名配对' }}</span>
      <input
        v-else
        ref="nameInput"
        class="input mono"
        :value="nameDraft"
        placeholder="配对名称"
        aria-label="配对名称"
        @input="nameDraft = $event.target.value"
        @keydown.enter.prevent="commitNameEdit"
        @keydown.esc.prevent="cancelNameEdit"
        @blur="commitNameEdit"
      />
    </td>
    <td class="col-target" data-role="target-cell" :title="mappingTargetTitle(m)">
      <div class="cell-ellipsis mono" :class="{ muted: !m.source }" data-role="src-show" :title="m.source || '未选择本地目录'">{{ m.source || '未选择本地目录' }}</div>
      <div
        class="cell-ellipsis muted"
        data-role="tgt-show"
        :title="m.target_path ? `115：${m.target_path} (cid ${m.target_cid || '0'})` : '115 根目录'"
      >{{ m.target_path ? `→ ${m.target_path} (${m.target_cid || '0'})` : '→ 115 根目录' }}</div>
      <div class="row-picks">
        <button class="btn btn-sm" @click="pickMappingSource(m)">选本地</button>
        <button class="btn btn-sm" @click="pickMappingTarget(m)">选网盘</button>
      </div>
    </td>
    <td class="col-status">
      <label class="switch" title="启用/关闭">
        <input type="checkbox" :checked="m.enabled !== false" aria-label="启用配对" @change="onEnabledChange" />
        <span class="track"></span>
      </label>
      <span class="row-badge" :class="status.cls" :title="status.title">{{ status.text }}</span>
    </td>
    <td class="ops">
      <div class="ops-btns">
        <button class="btn btn-sm" @click="editing = !editing">{{ editing ? '完成' : '编辑' }}</button>
        <button class="btn btn-sm btn-danger" @click="removeMappingCard(m)">删除</button>
      </div>
    </td>
  </tr>
</template>

<script setup>
import { ref, computed, watch, nextTick } from 'vue'
import {
  mappingTargetTitle,
  mappingStatus,
  markMappingDraft,
  removeMappingCard,
  pickMappingSource,
  pickMappingTarget,
  lastAddedKey,
} from '../composables/useMappings'

const props = defineProps({ m: { type: Object, required: true } })

const editing = ref(false)
const nameEditing = ref(false)
const nameDraft = ref('')
const nameInput = ref(null)

const status = computed(() => mappingStatus(props.m))

function beginNameEdit() {
  nameDraft.value = props.m.name || ''
  nameEditing.value = true
  nextTick(() => {
    const input = nameInput.value
    if (input) {
      input.focus()
      input.select()
    }
  })
}

function commitNameEdit() {
  if (!nameEditing.value) return
  const v = nameDraft.value.trim() || '未命名配对'
  if (v !== props.m.name) {
    props.m.name = v
    markMappingDraft(props.m)
  }
  nameEditing.value = false
}

function cancelNameEdit() {
  nameDraft.value = props.m.name || ''
  nameEditing.value = false
}

function onEnabledChange(ev) {
  props.m.enabled = ev.target.checked
  markMappingDraft(props.m)
}

watch(
  lastAddedKey,
  (key) => {
    if (key && key === props.m._key) beginNameEdit()
  },
  { immediate: true }
)
</script>
