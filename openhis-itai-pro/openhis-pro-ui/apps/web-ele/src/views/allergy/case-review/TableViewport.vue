<script setup lang="ts">
import {ref} from 'vue';
const scale=ref(100);
</script>
<template>
  <div class="table-viewport">
    <div class="table-zoom"><span>表格</span><button type="button" aria-label="表格缩小" :disabled="scale<=40" @click="scale-=10">−</button>
      <button type="button" aria-label="恢复表格100%" @click="scale=100">{{ scale }}%</button>
      <button type="button" aria-label="表格放大" :disabled="scale>=200" @click="scale+=10">＋</button></div>
    <div class="table-canvas"><div :style="{zoom:scale/100}"><slot /></div></div>
  </div>
</template>
<style scoped>
.table-zoom {display:flex;gap:6px;align-items:center;margin:7px 0;font-size:12px;color:var(--el-text-color-regular);}.table-zoom button {border:1px solid var(--el-border-color);border-radius:4px;background: var(--el-bg-color);padding:3px 8px;cursor:pointer;color:var(--el-text-color-regular);}.table-zoom button:disabled {opacity:.4;cursor:default;}.table-canvas {overflow:auto;min-width:0;}
</style>
