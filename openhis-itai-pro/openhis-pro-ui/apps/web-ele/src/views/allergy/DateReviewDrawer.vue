<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue';
import { ElAlert, ElButton, ElCheckbox, ElDrawer, ElInput, ElMessage, ElMessageBox, ElOption, ElSelect } from 'element-plus';
import { allergyHeaders, openClinicSession } from './department/api';
import type { Evidence, TimelineEvent } from './timeline-types';
import { notifyClinicalHistoryMutation } from '#/utils/clinical-history-invalidation';
interface DateContext {
 case_id:string;record_id:string;document_id:string;page_id:string;pdf_page:number;expected_revision:number;
 publication_state:{version:number;event_id:number;status:string};
 date:string;date_valid:boolean;row:number;title:string;field_label:string;remaining:number;
 date_review:{state:string;reason:string};
 source_document_title:string;source_file_name:string;document_page_count:number|null;
 page_record_number:number;page_record_count:number;sections:string[];scope_note:string;
 source_excerpt:string;record_preview:string;
 record_location:[number,number,number,number]|null;
}
interface QueueItem {source:Evidence;title:string;source_document_title?:string;document_page_count?:number|null}
const props=defineProps<{open:boolean;patientId:string;initial:Evidence;items:TimelineEvent[]}>();
const emit=defineEmits<{'update:open':[boolean];saved:[];published:[]}>();
const queue=ref<QueueItem[]>([]),index=ref(0),context=ref<DateContext|null>(null);
const date=ref(''),confirmed=ref(false),busy=ref(false),error=ref(''),pending=ref(false),loading=ref(false);
const unknownReason=ref('原件未载完整日期，已对照本页表头和记录确认，保留未知。');
const zoom=ref(100),loadedImage=ref(''),failedImage=ref(''),imageRetry=ref(0);
const pageScroller=ref<HTMLElement>(),pageCanvas=ref<HTMLElement>();
let generation=0,openedInitial='';
const key=(s:Evidence)=>`${s.case_id}:${s.record_id}:${s.row||0}`;
const dirty=computed(()=>Boolean(context.value && date.value!==context.value.date));
const pdfUrl=computed(()=>context.value?`/allergy-review-api/cases/${encodeURIComponent(context.value.case_id)}/pdf/${encodeURIComponent(context.value.document_id)}#page=${context.value.pdf_page}&zoom=100`:'');
const pageImageUrl=computed(()=>context.value?`/allergy-review-api/cases/${encodeURIComponent(context.value.case_id)}/page-image/${encodeURIComponent(context.value.page_id)}?retry=${imageRetry.value}`:'');
const imageReady=computed(()=>Boolean(pageImageUrl.value && loadedImage.value===pageImageUrl.value));
const imageFailed=computed(()=>Boolean(pageImageUrl.value && failedImage.value===pageImageUrl.value));
const regionStyle=computed(()=>{
 const box=context.value?.record_location;
 return box?{left:`${box[0]/10}%`,top:`${box[1]/10}%`,width:`${(box[2]-box[0])/10}%`,height:`${(box[3]-box[1])/10}%`}:{};
});
async function focusRecord(){
 await nextTick();const box=context.value?.record_location;
 if(!imageReady.value || !box || !pageScroller.value || !pageCanvas.value)return;
 pageScroller.value.scrollTo({top:Math.max(0,pageCanvas.value.offsetHeight*box[1]/1000-45),left:0,behavior:'auto'});
}
const queueLabel=(item:QueueItem,i:number)=>`${i+1}. ${item.source_document_title || item.source.document_id || '原始文书'} · PDF 第 ${item.source.page || '?'} 页 · ${item.title}`;
function imageResult(event:Event,success:boolean){
 const src=(event.target as HTMLImageElement).getAttribute('src') || '';
 if(src!==pageImageUrl.value)return;
 if(success){loadedImage.value=src;void focusRecord();}else failedImage.value=src;
}
watch(()=>`${context.value?.case_id}:${context.value?.page_id}`,()=>{zoom.value=100;});
watch(()=>context.value?.record_id,()=>{void focusRecord();});
const dateApi=(source:Evidence)=>`/cases/${encodeURIComponent(source.case_id!)}/record-date/${encodeURIComponent(source.record_id!)}`;
async function request<T>(path:string,body?:unknown):Promise<T>{
 const response=await fetch(`/allergy-review-api${path}`,{method:body===undefined?'GET':'POST',cache:'no-store',
  headers:{...allergyHeaders(),'Content-Type':'application/json'},...(body===undefined?{}:{body:JSON.stringify(body)})});
 const result=await response.json();if(!response.ok)throw new Error(result.error||'日期核查暂时不可用');
 notifyClinicalHistoryMutation(`/allergy-review-api${path}`,body===undefined?'GET':'POST',true);return result;
}
async function mayDiscard(){
 if(!dirty.value)return true;
 try{await ElMessageBox.confirm('日期尚未保存，放弃修改并继续？','未保存的日期',{confirmButtonText:'放弃修改',cancelButtonText:'继续编辑'});return true;}
 catch{return false;}
}
async function loadAt(next:number){
 const item=queue.value[next];if(!item)return;
 const call=++generation;index.value=next;confirmed.value=false;loading.value=true;error.value='';
 try{
  const result=await request<DateContext>(`${dateApi(item.source)}?version=${item.source.version}&row=${item.source.row||0}`);
  if(call!==generation)return;context.value=result;date.value=result.date;
  queue.value[next]={...item,title:result.title+(result.row?` · 第 ${result.row} 行`:''),
   source_document_title:result.source_document_title,document_page_count:result.document_page_count};
  pending.value ||=result.publication_state.status==='withdrawn';
 }catch(e){if(call===generation){context.value=null;error.value=String(e);}}
 finally{if(call===generation)loading.value=false;}
}
async function move(next:number){if(!busy.value && !loading.value && next!==index.value && await mayDiscard())await loadAt(next);}
async function start(){
 const target=key(props.initial)===openedInitial && queue.value[index.value]?key(queue.value[index.value]!.source):key(props.initial);
 openedInitial=key(props.initial);
 const call=++generation;error.value='';loading.value=true;
 try{
  await openClinicSession();
  const result=await request<{items:QueueItem[]}>(`/cases/${encodeURIComponent(props.initial.case_id!)}/date-review-queue?version=${props.initial.version}`);
  if(call!==generation)return;
  const entries=new Map(result.items.map(item=>[key(item.source),item]));
  for(const item of props.items){
   if(item.clinical_time || (item.date_review && item.date_review.state!=='needs_review'))continue;
   const source=item.evidence.find(e=>e.case_id===props.initial.case_id && e.record_id);
   if(source && !entries.has(key(source)))entries.set(key(source),{source,title:item.title});
  }
  if(props.initial.record_id && !entries.has(key(props.initial)))entries.set(key(props.initial),{source:props.initial,title:'当前记录'});
  queue.value=[...entries.values()].sort((a,b)=>(a.source.document_id||'').localeCompare(b.source.document_id||'') || (a.source.page||0)-(b.source.page||0) || (a.source.row||0)-(b.source.row||0) || (a.source.record_id||'').localeCompare(b.source.record_id||''));
  if(!queue.value.length){context.value=null;loading.value=false;error.value='当前没有可核查的检查日期记录';return;}
  await loadAt(Math.max(0,queue.value.findIndex(item=>key(item.source)===target)));
 }catch(e){if(call===generation){error.value=String(e);loading.value=false;}}
}
async function save(next=false,unknown=false){
 const item=queue.value[index.value],current=context.value;
 if(!item || !current || busy.value || loading.value || !imageReady.value || !confirmed.value)return;
 busy.value=true;error.value='';
 try{
  const result=await request<{saved:boolean;context:DateContext}>(dateApi(item.source),{version:item.source.version,row:item.source.row||0,date:date.value,
   action:unknown?'confirm_unknown':'set_date',reason:unknown?unknownReason.value:undefined,
   expected_revision:current.expected_revision,expected_event_id:current.publication_state.event_id,confirmed:true,reviewer:'日期核查'});
  context.value=result.context;date.value=result.context.date;pending.value=true;confirmed.value=false;emit('saved');
  ElMessage.success(unknown?'已确认保留未知；发布后不再重复提醒本条日期':'日期已保存；本轮核查完成后统一发布');
  if(next && index.value<queue.value.length-1)await loadAt(index.value+1);
 }catch(e){error.value=String(e);}finally{busy.value=false;}
}
async function publish(){
 const current=context.value;if(!current || busy.value || loading.value)return;
 if(dirty.value)return ElMessage.warning('请先保存当前日期');
 busy.value=true;error.value='';
 try{
  const path=`/cases/${encodeURIComponent(current.case_id)}`;
  const preview=await request<{record_count:number;missing_exam_dates:unknown[]}>(`${path}/preview`);
  await ElMessageBox.confirm(`发布本轮已保存的更正，共 ${preview.record_count} 条记录。${preview.missing_exam_dates.length?`仍有 ${preview.missing_exam_dates.length} 份检查表日期待核查，可继续对照原件。`:''}`,
   '发布日期更正',{confirmButtonText:'发布更正',cancelButtonText:'继续核查'});
  const result=await request<{version:number;native_import?:{state:string}}>(`${path}/publish`,{reviewer:'日期核查'});
  pending.value=false;emit('published');
  emit('update:open',false);ElMessage.success(`更正已发布为 v${result.version}，历史资料已更新`);
  if(result.native_import?.state==='pending')ElMessage.warning('发布已完成，全院患者关联暂未完成，请稍后刷新核对');
 }catch(e){if(e!=='cancel' && e!=='close')error.value=String(e);}finally{busy.value=false;}
}
async function beforeClose(done:()=>void){if(!busy.value && await mayDiscard()){++generation;loading.value=false;done();}}
watch(()=>[props.open,props.initial.case_id,props.initial.version,props.initial.record_id,props.initial.row],()=>{if(props.open)void start();else{++generation;loading.value=false;}},{immediate:true});
onBeforeUnmount(()=>{++generation;});
</script>
<template>
 <ElDrawer :model-value="open" title="连续核查记录日期" size="92%" :before-close="beforeClose" :close-on-click-modal="false" :body-style="{padding:'0',overflow:'hidden'}" @update:model-value="$emit('update:open',$event)">
  <div class="date-review" v-loading="loading" :aria-busy="loading" element-loading-text="正在定位对应文书、PDF 页码及记录…">
   <header><strong>核查项 {{index+1}} / {{queue.length || 1}}</strong>
    <ElSelect :model-value="index" aria-label="按文书页码表名跳转核查项" filterable :disabled="busy || loading" class="review-jump" @change="move">
     <ElOption v-for="(item,i) in queue" :key="key(item.source)" :value="i" :label="queueLabel(item,i)" :title="queueLabel(item,i)"/>
    </ElSelect>
    <ElButton :disabled="busy || loading || index===0" @click="move(index-1)">上一条</ElButton><ElButton :disabled="busy || loading || index>=queue.length-1" @click="move(index+1)">下一条</ElButton></header>
   <ElAlert v-if="error" :title="error" type="error" :closable="false"/>
   <div v-if="context" class="source-location" aria-label="当前核查来源位置">
    <div><small>哪份文书</small><strong>《{{context.source_document_title}}》</strong><span>{{context.source_file_name}}</span></div>
    <b class="location-arrow">›</b><div><small>哪一页</small><strong>PDF 第 {{context.pdf_page}} / {{context.document_page_count || '?'}} 页</strong><span>按文件顺序计页，不是核查项序号</span></div>
    <b class="location-arrow">›</b><div class="table-location"><small>哪个表 / 栏目</small><strong>{{context.title}}<template v-if="context.row"> · 第 {{context.row}} 行</template></strong><span>本页第 {{context.page_record_number}} / {{context.page_record_count}} 条提取记录 · {{context.record_id}}</span></div>
   </div>
   <div class="date-review-body">
    <section v-if="context" class="source-preview" aria-label="对应页原件预览">
     <div class="preview-toolbar"><strong>原件单页 · PDF 第 {{context.pdf_page}} 页</strong><span>{{zoom}}%</span>
      <ElButton size="small" :disabled="zoom<=75" aria-label="缩小原件" @click="zoom-=25">−</ElButton><ElButton size="small" :disabled="zoom>=200" aria-label="放大原件" @click="zoom+=25">＋</ElButton><ElButton size="small" @click="zoom=100">适宽</ElButton>
      <a :href="pdfUrl" target="_blank" rel="noopener noreferrer">打开完整 PDF</a>
     </div>
     <div class="preview-note"><template v-if="context.record_location">蓝框：该记录的 OCR 大致区域，并非日期格。<ElButton text size="small" :disabled="!imageReady" @click="focusRecord">回到记录区域</ElButton></template><template v-else>未识别出可靠的局部位置，请按右侧表名、栏目和内容对照本页原件。</template></div>
     <div :key="`${context.case_id}:${context.page_id}`" ref="pageScroller" class="page-scroll">
      <ElAlert v-if="imageFailed" title="原件单页加载失败，请重试；未成功显示原件前不能确认保存。" type="error" :closable="false"/>
      <ElButton v-if="imageFailed" @click="imageRetry++">重新加载原件</ElButton>
      <p v-else-if="!imageReady" class="image-loading">正在加载《{{context.source_document_title}}》PDF 第 {{context.pdf_page}} 页…</p>
      <div ref="pageCanvas" class="page-canvas" :style="{width:`${zoom}%`}"><img :key="pageImageUrl" :src="pageImageUrl" :alt="`《${context.source_document_title}》PDF 第 ${context.pdf_page} 页原件`" @load="imageResult($event,true)" @error="imageResult($event,false)"/>
       <div v-if="imageReady && context.record_location" class="record-region" :style="regionStyle" aria-hidden="true"/>
      </div>
     </div>
    </section>
    <div class="date-fields" v-if="context">
     <section class="target-card"><small>本次要改的记录</small><h3>{{context.title}}<template v-if="context.row"> · 第 {{context.row}} 行</template></h3>
      <p>{{context.scope_note}}</p><p v-if="context.sections.length" class="section-names">包含栏目：{{context.sections.join('、')}}</p>
      <details :key="`${context.record_id}:${context.row}`"><summary>查看该条已录入内容（用于对照原表）</summary><pre>{{context.record_preview}}</pre></details>
     </section>
     <label>{{context.field_label}}<ElInput v-model="date" aria-label="核查日期时间" placeholder="YYYY-MM-DD，可附 HH:mm" :disabled="busy || loading"/></label>
     <p class="hint">原件仅有日期时填写日期即可；未写时间或看不清时保留未知，不使用挂号日期代替。</p>
     <ElAlert v-if="context.date_review.state==='unknown_confirmed'" :title="`已核查，原件无明确日期：${context.date_review.reason}`" type="info" :closable="false"/>
     <ElCheckbox v-model="confirmed" :disabled="busy || loading || !imageReady">已对照上述文书、页码及记录核查日期</ElCheckbox>
     <ElButton type="primary" :disabled="!confirmed || !date.trim() || busy || loading || !imageReady" @click="save()">保存日期</ElButton>
     <ElButton type="primary" plain :disabled="!confirmed || !date.trim() || busy || loading || !imageReady || index>=queue.length-1" @click="save(true)">保存并核查下一条</ElButton>
     <details v-if="!context.date_valid"><summary>原件确实没有完整日期？</summary><p class="hint">只确认当前记录 / 当前行；不会自动给其他记录盖章。若原件已有日期，请填写上方日期。</p>
      <ElInput v-model="unknownReason" type="textarea" aria-label="原件无日期核查说明" maxlength="500" :disabled="busy || loading"/>
      <ElButton :disabled="!confirmed || !unknownReason.trim() || dirty || busy || loading || !imageReady" @click="save(index<queue.length-1,true)">确认原件无明确日期，保留未知</ElButton>
     </details>
     <details v-if="context.source_excerpt" class="source-quote" :key="context.record_id"><summary>原件文字定位线索（OCR，仅供定位）</summary><p>{{context.source_excerpt}}</p></details>
     <ElAlert v-if="pending" title="本轮日期更正已保存，尚未发布。可连续核查，完成后统一发布。" type="info" :closable="false"/>
     <ElAlert v-if="context.remaining" :title="`该病例还有 ${context.remaining} 个审核步骤待完成，可继续保存日期，再到病例审核完成其他核对。`" type="warning" :closable="false"/>
    </div>
   </div>
   <footer><span>返回历史资料时保留患者、筛选、分页及滚动位置。</span><ElButton type="success" :disabled="!pending || busy || loading || Boolean(context?.remaining)" @click="publish">发布本轮更正</ElButton></footer>
  </div>
 </ElDrawer>
</template>
<style scoped>
.date-review{display:flex;height:100%;min-height:0;flex-direction:column}.date-review header,.date-review footer{display:flex;align-items:center;gap:10px;padding:12px 16px;flex-wrap:wrap;flex-shrink:0}.review-jump{flex:1;min-width:200px}.source-location{display:flex;align-items:center;gap:14px;padding:12px 18px;background:var(--el-color-primary-light-9);border-top:1px solid var(--el-border-color-light);flex-shrink:0}.source-location>div{display:flex;flex-direction:column;gap:4px;min-width:0}.source-location small,.target-card small{color:var(--el-text-color-secondary);font-size:12px}.source-location strong{font-size:15px;overflow-wrap:anywhere}.source-location span{font-size:12px;color:var(--el-text-color-secondary)}.location-arrow{font-size:24px;color:var(--el-color-primary)}.table-location{flex:1}.date-review-body{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(330px,1fr);flex:1;min-height:0;border-block:1px solid var(--el-border-color-light)}.source-preview{display:flex;flex-direction:column;min-width:0;min-height:0}.preview-toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:10px 12px;border-bottom:1px solid var(--el-border-color-light);flex-shrink:0}.preview-toolbar strong{margin-right:auto;font-size:13px}.preview-toolbar span{font-size:12px;color:var(--el-text-color-secondary)}.preview-toolbar a{font-size:13px;color:var(--el-color-primary)}.preview-toolbar .el-button+.el-button{margin-left:0}.page-scroll{flex:1;min-height:0;overflow:auto;background:var(--el-fill-color-light);padding:12px}.page-scroll img{display:block;max-width:none;height:auto;box-shadow:0 1px 6px #0002}.image-loading{padding:16px;color:var(--el-text-color-secondary)}.date-fields{padding:18px;overflow:auto;display:flex;flex-direction:column;gap:16px;border-left:1px solid var(--el-border-color-light)}.target-card{background:var(--el-fill-color-lighter);border:1px solid var(--el-border-color-light);border-radius:6px;padding:12px}.target-card h3{font-size:16px;margin:6px 0 8px}.target-card p{font-size:13px;line-height:1.7;margin:6px 0}.section-names{color:var(--el-color-primary)}details{font-size:13px;line-height:1.7}summary{cursor:pointer;color:var(--el-color-primary)}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:220px;overflow:auto;font-size:12px;margin-top:8px}.source-quote p{white-space:pre-wrap;overflow-wrap:anywhere;color:var(--el-text-color-secondary);max-height:180px;overflow:auto}label .el-input{margin-top:8px}.hint,footer span{color:var(--el-text-color-secondary);font-size:13px;line-height:1.7;margin:0}.date-fields .el-checkbox{height:auto;white-space:normal}.date-fields :deep(.el-checkbox__label){white-space:normal;line-height:1.6}footer span{margin-right:auto}@media(max-width:900px){.source-location{align-items:flex-start;flex-wrap:wrap}.date-review-body{grid-template-columns:1fr;overflow:auto}.source-preview{min-height:45vh;height:55vh}.date-fields{overflow:visible}}
</style>
<style scoped>
.preview-note{padding:6px 12px;color:var(--el-text-color-secondary);font-size:12px;line-height:1.7;border-bottom:1px solid var(--el-border-color-light);flex-shrink:0}.page-canvas{position:relative}.page-canvas img{width:100%}.record-region{position:absolute;border:2px solid var(--el-color-primary);background:#409eff0a;box-shadow:0 0 0 2px #fff9;pointer-events:none}
</style>
