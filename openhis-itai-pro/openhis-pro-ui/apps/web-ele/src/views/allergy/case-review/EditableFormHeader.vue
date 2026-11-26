<script setup lang="ts">
defineProps<{ value: string; editing: boolean; label: string }>();
const emit = defineEmits<{ change: [string] }>();
</script>
<template>
  <input v-if="editing" class="header-editor" :value="value" :aria-label="`表头 ${label}`" :title="value"
    @change="emit('change', ($event.target as HTMLInputElement).value)" />
  <span v-else>{{ value }}</span>
</template>
<style scoped>
.header-editor { width: 100%; min-width: 0; height: 28px; box-sizing: border-box; border: 1px solid var(--el-color-primary); padding: 3px; font-size: 11px; writing-mode: horizontal-tb; background: var(--el-bg-color); }
.header-editor:focus { position: relative; width: max(100%, 140px); z-index: 10; outline: 2px solid var(--el-color-primary); }
</style>
