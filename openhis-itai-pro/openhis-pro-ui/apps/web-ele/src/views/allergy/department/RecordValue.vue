<script setup lang="ts">
defineOptions({ name: 'AllergyRecordValue' });
import { fieldLabel } from './labels';
const props = defineProps<{ value: any; labels?: Record<string, string> }>();
function labelFor(key: string) {
  return props.labels?.[key] || fieldLabel(key);
}
</script>
<template>
  <dl v-if="value && typeof value === 'object' && !Array.isArray(value)" class="values">
    <template v-for="(entry, key) in value" :key="key"
      ><dt>{{ labelFor(String(key)) }}</dt>
      <dd><AllergyRecordValue :value="entry" :labels="labels" /></dd
    ></template>
  </dl>
  <ol v-else-if="Array.isArray(value)" class="entries">
    <li v-for="(entry, index) in value" :key="index">
      <AllergyRecordValue :value="entry" :labels="labels" />
    </li>
  </ol>
  <span v-else class="scalar">{{
    value === null || value === undefined || value === ''
      ? '未记录'
      : value === true
        ? '是'
        : value === false
          ? '否'
          : value
  }}</span>
</template>
<style scoped>
.values {
  display: grid;
  grid-template-columns: minmax(90px, 160px) minmax(0, 1fr);
  gap: 8px 16px;
  margin: 0;
}
.values dt {
  color: var(--el-text-color-regular);
}
.values dd {
  margin: 0;
  min-width: 0;
}
.entries {
  padding-left: 22px;
  margin: 0;
}
.entries li {
  padding: 5px 0;
  border-bottom: 1px solid var(--el-border-color-lighter);
}
.scalar {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.6;
}
</style>
