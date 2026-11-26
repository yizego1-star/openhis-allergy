<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { ElAlert, ElButton, ElDialog } from 'element-plus';
import type { Evidence } from './timeline-types';
const props=defineProps<{modelValue:Evidence|null}>();
defineEmits<{'update:modelValue':[Evidence|null]}>();
const zoom=ref(100),loading=ref(true),error=ref(false),retry=ref(0);
const imageUrl=computed(()=>props.modelValue?.case_id && props.modelValue.document_id
 ? `/allergy-review-api/clinic/page-image/${encodeURIComponent(props.modelValue.case_id)}/${encodeURIComponent(props.modelValue.document_id)}/${props.modelValue.page || 1}?retry=${retry.value}` : '');
const pdfUrl=computed(()=>props.modelValue?.case_id && props.modelValue.document_id
 ? `/allergy-review-api/clinic/pdf/${encodeURIComponent(props.modelValue.case_id)}/${encodeURIComponent(props.modelValue.document_id)}#page=${props.modelValue.page || 1}&zoom=100` : '');
watch(()=>props.modelValue,()=>{zoom.value=100;loading.value=true;error.value=false;});
function reload(){error.value=false;loading.value=true;++retry.value;}
</script>
<template>
 <ElDialog :model-value="Boolean(modelValue)" title="历史记录原件" width="88%" top="4vh" destroy-on-close @close="$emit('update:modelValue',null)">
  <div class="original-controls">
   <p v-if="modelValue">《{{modelValue.document_title || modelValue.document_id}}》 · PDF 第 {{modelValue.page || 1}} 页<span v-if="modelValue.row"> · 第 {{modelValue.row}} 行</span> · 已审核 v{{modelValue.version}}</p>
   <ElButton size="small" :disabled="zoom<=50" @click="zoom-=25">缩小</ElButton><span>{{zoom}}%</span><ElButton size="small" :disabled="zoom>=250" @click="zoom+=25">放大</ElButton>
   <a :href="pdfUrl" target="_blank" rel="noopener noreferrer">打开完整 PDF</a>
  </div>
  <ElAlert v-if="error" title="原件页加载失败；可能登录已失效、发布已撤回或文件暂不可用。请关闭后刷新资料，或重试。" type="error" :closable="false"/>
  <ElButton v-if="error" @click="reload">重试原件</ElButton>
  <div v-loading="loading && !error" class="original-page" role="region" aria-label="历史原件页（可滚动）" tabindex="0">
   <img v-if="imageUrl && !error" :key="imageUrl" :src="imageUrl" :alt="`历史原件 PDF 第 ${modelValue?.page || 1} 页`" :style="{width:`${zoom}%`}" @load="loading=false" @error="loading=false;error=true"/>
  </div>
 </ElDialog>
</template>
<style scoped>
.original-controls{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:12px}.original-controls p{margin-right:auto}.original-controls a{color:var(--el-color-primary)}.original-page{height:70vh;overflow:auto;overscroll-behavior:contain;background:var(--el-fill-color-light);border:1px solid var(--el-border-color);scrollbar-gutter:stable}.original-page img{display:block;max-width:none;height:auto}
</style>
