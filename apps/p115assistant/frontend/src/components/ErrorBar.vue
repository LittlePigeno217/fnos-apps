<template>
  <div :id="host + 'ErrorBar'" class="ui-errorbar" role="alert" :hidden="!bar.visible">
    <span class="ui-errorbar-msg">{{ bar.msg }}</span>
    <button class="btn btn-sm" @click="onRetry">重试</button>
  </div>
</template>

<script setup>
import { ensureErrorBar, retryErrorBar } from '../api'

const props = defineProps({ host: { type: String, required: true } })
const bar = ensureErrorBar(props.host)

async function onRetry() {
  await retryErrorBar(bar.retryKey)
}
</script>
