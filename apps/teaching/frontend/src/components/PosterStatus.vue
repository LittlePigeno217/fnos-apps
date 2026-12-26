<script setup>
/**
 * 海报状态角标：已入库 / 已订阅+未入库。
 *
 * 放在海报底部信息浮层里（不是绝对定位），只有对应状态才出现、否则不占位。
 * 与海报角标同款小方签：纯色底，无渐变无装饰；
 * 已入库优先，只显示「已入库」一个签（媒体库已有这部，订阅状态不再重复显示）；
 * 已订阅但未入库显示「已订阅」「未入库」两个签，一眼能分开。
 */
import { computed, watch } from 'vue'
import { useLibraryBadges } from '../composables/useLibraryBadges'
import { ensureSubBadges, subFor } from '../composables/useSubBadges'

const props = defineProps({
  number: { type: String, default: '' },
  /** 订阅页左下角已有「已入库」规格行，隐藏本角标避免重复 */
  hideLibChip: { type: Boolean, default: false },
})

const { statusFor, ensureNumbers, epoch } = useLibraryBadges()
const lib = computed(() => (props.number ? statusFor(props.number) : null))
const sub = computed(() => (props.number ? subFor(props.number) : null))
const inLib = computed(() => !!(lib.value && lib.value.in_library) || !!sub.value?.in_library)

watch(
  () => [props.number, epoch.value],
  ([n]) => {
    if (!n) return
    ensureNumbers([n])
    void ensureSubBadges()
  },
  { immediate: true },
)
</script>

<template>
  <span v-if="(inLib && !hideLibChip) || (!inLib && sub)" class="poster-status">
    <span v-if="inLib" class="ps-chip ps-lib" title="已入库：媒体库里已有这部">已入库</span>
    <template v-else>
      <span class="ps-chip ps-sub" :title="sub.downloaded ? '已订阅，且已下载完成，还没入库' : '已订阅，有新资源会通知，还没入库'">已订阅</span>
      <span class="ps-chip ps-notlib" title="还没入库到媒体库">未入库</span>
    </template>
  </span>
</template>
