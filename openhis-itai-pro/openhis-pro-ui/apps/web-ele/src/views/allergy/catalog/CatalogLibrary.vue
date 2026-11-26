<script setup lang="ts">
import { computed, ref } from 'vue';
import { ElAlert, ElInput, ElOption, ElSelect, ElTag } from 'element-plus';
import manifest from './manifest.json';

const search = ref('');
const kind = ref('all');
const entries = [
  ...manifest.medications.map((item, i) => ({ ...item, spec:item.spec.replace('模拟盒','盒'), kind: 'medication', nativeId: String(331010000000020000n + BigInt(i + 1)), status: '药品目录说明', path: '门诊医生站 → 开立医嘱 → 西药；按通用名和规格选择。' })),
  ...manifest.services.map((item, i) => ({ ...item, spec: '1次', kind: 'service', nativeId: String(331010000000020100n + BigInt(i + 1)), status: '检查目录说明', path: `门诊医生站 → 开立医嘱 / 申请单 → ${item.category === '22' ? '检验' : '检查'}；按临床问题单项选择。` })),
  ...manifest.references.map(item => ({ ...item, kind: 'reference', nativeId: '', status: '仅资料·待核准', path: '尚未加入可开方/执行目录；核准真实产品及流程后再启用。' })),
];
const visible = computed(() => entries.filter(item => {
  const needle = search.value.trim().toLowerCase();
  return (kind.value === 'all' || item.kind === kind.value) &&
    (!needle || JSON.stringify(item).toLowerCase().includes(needle));
}));
function source(key: string) {
  return (manifest.sources as Record<string, { title: string; url: string }>)[key];
}
</script>

<template>
  <section class="catalog-library">
    <header>
      <h2>选药与检查说明</h2>
      <p>医生查阅用途、风险及来源的只读说明，不是药房，也不是库存或开方入口。</p>
      <p>{{manifest.medications.length}} 个药品规格 · {{manifest.services.length}} 个检查项目 · {{manifest.references.length}} 项待核准资料 · 资料核对日期 {{ manifest.reviewed_at }}</p>
    </header>
    <ElAlert title="本机演练目录：仅用于流程验证，不作为真实药品、库存或检查结果的依据。" type="warning" :closable="false" show-icon />
    <p>医生在“门诊医生站 → 开立医嘱／申请单”选用原生目录；药师在药房处理处方审核、发药及库存；医技科室执行检查、审核报告。本说明不维护第二份业务目录，可开立状态与库存以原生模块实时查询为准。</p>
    <details class="boundary"><summary>目录使用范围与核准说明</summary><p>{{manifest.scope}}</p><p>目录保留独立测试批号和0元价格；不是实际采购或库存盘点。剂量、频次、疗程均须主动核对填写。检查申请不代表设备/LIS已连接，也不会自动产生结果或过敏诊断。</p></details>
    <div class="filters">
      <ElInput v-model="search" clearable placeholder="搜索药名、检查、辅舒良、d1/d2、规格或风险" aria-label="搜索过敏科资料库" />
      <ElSelect v-model="kind" aria-label="资料库分类">
        <ElOption label="全部资料" value="all" />
        <ElOption label="药品" value="medication" />
        <ElOption label="检查/检验" value="service" />
        <ElOption label="待核准资料" value="reference" />
      </ElSelect>
      <span>{{ visible.length }} 项</span>
    </div>
    <p v-if="!visible.length">未找到匹配资料，请换一个通用名称或检查名称。</p>
    <div class="entries">
      <article v-for="item in visible" :key="item.key">
        <div class="entry-head"><h3>{{ item.name }}</h3><ElTag :type="item.kind === 'reference' ? 'warning' : 'info'">{{ item.status }}</ElTag></div>
        <p>{{ item.group }} · {{ item.spec }}</p>
        <p>{{ item.path }}</p>
        <p class="warning">{{ item.warnings }}</p>
        <p v-if="item.nativeId" class="metadata">原生目录ID：{{ item.nativeId }} · 不是医保编码</p>
        <p v-if="item.history.length" class="metadata">已审核历史关联：{{ item.history.join('；') }}。历史记录不代表本次处方。</p>
        <div class="sources">
          <a v-for="key in item.sources" :key="key" :href="source(key)?.url" target="_blank" rel="noopener noreferrer">{{ source(key)?.title }}</a>
          <span v-if="!item.sources.length">未取得可核准的本品说明书，仅保留历史线索。</span>
        </div>
      </article>
    </div>
  </section>
</template>

<style scoped>
.catalog-library { padding: 20px; background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; }
h2, h3 { margin: 0; } header p, .metadata { color: #64748b; font-size: 13px; }
.boundary { line-height: 1.7; color: #475569; }
.filters { display: flex; gap: 12px; align-items: center; margin: 20px 0; }
.filters .el-input { max-width: 560px; }.filters .el-select { width: 200px; }.filters span { white-space: nowrap; }
.entries { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 16px; }
article { border: 1px solid #e2e8f0; border-radius: 8px; padding: 18px; overflow-wrap: anywhere; }
.entry-head { display: flex; align-items: flex-start; gap: 8px; justify-content: space-between; }
h3 { font-size: 16px; } p { line-height: 1.65; }.warning { background: #fff8eb; padding: 10px; border-radius: 5px; }
.sources { display: flex; flex-direction: column; gap: 8px; font-size: 13px; } a { color: #2563eb; }
@media (max-width: 640px) { .filters { flex-wrap: wrap; }.entries { grid-template-columns: 1fr; }.catalog-library { padding: 12px; } }
</style>
