<script setup lang="ts">
import type { ActionBlocker } from './action-blockers.types';

defineProps<{ items: ActionBlocker[] }>();
</script>

<template>
  <section v-if="items.length" class="action-blockers" aria-label="不能执行的原因及处理建议">
    <article v-for="(item, index) in items" :key="`${item.code}-${index}`" class="blocker">
      <h4>{{ item.title }}</h4>
      <p><strong>原因：</strong>{{ item.reason }}</p>
      <p><strong>下一步：</strong>{{ item.next_step }}</p>
      <details>
        <summary>查看原始原因与记录编号</summary>
        <p>{{ item.detail }}</p>
      </details>
    </article>
  </section>
</template>

<style scoped>
.action-blockers { display: grid; gap: 12px; }
.blocker { padding: 14px 16px; border: 1px solid var(--el-color-warning-light-5); border-radius: 8px; background: var(--el-color-warning-light-9); }
.blocker h4 { margin: 0 0 8px; font-weight: 650; color: var(--el-text-color-primary); }
.blocker p { margin: 6px 0; line-height: 1.7; overflow-wrap: anywhere; }
.blocker details { margin-top: 10px; font-size: 12px; color: var(--el-text-color-secondary); }
.blocker summary { cursor: pointer; }
</style>
