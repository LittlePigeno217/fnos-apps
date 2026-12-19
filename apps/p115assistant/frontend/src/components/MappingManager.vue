<template>
  <div id="mappingManager" class="mapping-manager">
    <div class="mapping-manager-body">
      <div id="mappingWrap" class="table-wrap" :hidden="!mappingCards.length">
        <table id="mappingTable" class="table upload-map-table">
          <thead>
            <tr>
              <th class="col-name">名称</th>
              <th class="col-target">目标</th>
              <th class="col-status">状态</th>
              <th class="ops">操作</th>
            </tr>
          </thead>
          <tbody id="mappingList">
            <MappingRow v-for="m in mappingCards" :key="m._key" :m="m" />
          </tbody>
        </table>
      </div>
      <div id="uploadEmpty" class="empty-state empty-no-data" :hidden="mappingCards.length > 0">
        <div class="empty-title">还没有配对</div>
        <div class="empty-desc">点下方「添加配对」，选好「本地目录 → 115 目录」，放进来的文件会自动上传。</div>
      </div>
      <div class="toolbar mapping-toolbar">
        <span class="grow"></span>
        <button class="btn btn-sm" @click="addMappingCard">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>
          添加配对
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import MappingRow from './MappingRow.vue'
import { mappingCards, addMappingCard } from '../composables/useMappings'
</script>
