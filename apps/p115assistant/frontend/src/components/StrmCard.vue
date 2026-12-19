<template>
  <div class="pane strm-card">
    <div class="field-row strm-card-head">
      <input
        class="input mono strm-card-name"
        :value="nameDraft"
        placeholder="配对名称"
        aria-label="配对名称"
        @input="onNameInput"
      />
      <label class="switch" title="启用/关闭">
        <input type="checkbox" :checked="m.enabled !== false" @change="onEnabled" />
        <span class="track"></span>
      </label>
      <button class="btn btn-sm btn-danger" @click="removeStrmCard(m)">删除</button>
    </div>
    <div class="field-row strm-card-field">
      <span class="muted strm-field-label">115 目录</span>
      <button class="btn btn-sm" @click="pickStrmSource(m)">选择 115 目录</button>
      <div class="strm-field-value" data-role="src-show">
        <span v-if="m.source_cid" class="mono strm-path" :title="m.source_name || m.source_cid">{{ m.source_name || m.source_cid }}</span>
        <span v-else class="muted">未选择 115 目录</span>
      </div>
    </div>
    <div class="field-row strm-card-field">
      <span class="muted strm-field-label">输出目录</span>
      <button class="btn btn-sm" @click="pickStrmTarget(m)">选择输出目录</button>
      <div class="strm-field-value" data-role="tgt-show">
        <span v-if="m.target_dir" class="mono strm-path" :title="m.target_dir">{{ m.target_dir }}</span>
        <span v-else class="muted">未选择输出目录</span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref } from 'vue'
import { saveStrmCard, pickStrmSource, pickStrmTarget, removeStrmCard } from '../composables/useStrm'

const props = defineProps({ m: { type: Object, required: true } })
const nameDraft = ref(props.m.name || '')

function onNameInput(ev) {
  nameDraft.value = ev.target.value
  props.m.name = ev.target.value.trim() || '未命名配对'
  saveStrmCard(props.m)
}

function onEnabled(ev) {
  props.m.enabled = ev.target.checked
  saveStrmCard(props.m)
}
</script>
