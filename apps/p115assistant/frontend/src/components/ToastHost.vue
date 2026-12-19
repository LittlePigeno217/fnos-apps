<template>
  <div v-if="toasts.length" class="toast-stack">
    <div
      v-for="t in toasts"
      :key="t.id"
      class="toast"
      :class="{ 'toast-err': t.err }"
      role="status"
    >{{ t.text }}</div>
  </div>
</template>

<script setup>
import { toasts } from '../composables/useToast'
</script>
