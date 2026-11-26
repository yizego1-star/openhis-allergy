<script setup lang="ts">
import { computed, onActivated, onDeactivated, onMounted, ref, watch } from 'vue';
import ActionBlockers from '#/components/action-blockers.vue';
import { blockerItems } from '#/components/action-blockers.types';
import { useEventListener } from '@vueuse/core';
import { useRoute, useRouter } from 'vue-router';
import { ElAlert, ElButton, ElDatePicker, ElDialog, ElEmpty, ElInput, ElMessage, ElOption, ElSelect, ElTag } from 'element-plus';
import { createPatientApi, patientInitApi } from '#/api/basic/patient';
import { useAuthStore } from '#/store';
import { useDoctorPatientStore } from '#/views/outpatient/doctor-station/doctorPatientStore';
import { hospitalRequest, openClinicSession, clinicRequest } from './department/api';
import SharedHistory from './SharedHistory.vue';
import DepartmentContextDialog from '#/components/department-context-dialog.vue';

const router=useRouter(), route=useRoute(), session=ref<any>(null), patients=ref<any[]>([]), selected=ref<any>(null);
const authStore=useAuthStore();
const doctorPatientStore=useDoctorPatientStore();
let loadGeneration=0;
let active=true,invalidations=0,loadedInvalidation=0;
const query=ref(String(route.query.q||'')), busy=ref(false), error=ref(''), createOpen=ref(false);
const name=ref(''), gender=ref(''), birth=ref(''), genders=ref<any[]>([]);
const registrationOpen=ref(false),registrationPatient=ref<any>(null),doctors=ref<any[]>([]),doctorId=ref('');
const registrationRequest=ref('');
const departmentDialogOpen=ref(false);
const showDeleted=ref(route.query.deleted==='1'),changeOpen=ref(false),changePatient=ref<any>(null),preview=ref<any>(null);
const changeAction=ref<'delete'|'restore'>('delete'),changeReason=ref(''),confirmBusNo=ref('');
const changeError=ref('');
const deletionBlockers=computed(()=>blockerItems(preview.value?.blocker_details,preview.value?.blockers));
const changeHint=computed(()=>busy.value?'正在核对，请等待结果。':changeAction.value==='delete'&&!preview.value?.can_delete?'请先处理上方阻塞，未取得通过的预览前不能移入回收站。':!changeReason.value.trim()?'请填写操作原因。':confirmBusNo.value!==changePatient.value?.bus_no?'请输入与上方一致的患者病历号。':'填写条件已满足，确认时仍会核对当前业务状态。');
async function load() {
 const generation=++loadGeneration;
 const revision=invalidations;
 busy.value=true;error.value='';
 try { const nextSession=await openClinicSession();const nextPatients=(await hospitalRequest(`/${showDeleted.value?'deleted-patients':'patients'}?q=${encodeURIComponent(query.value)}`)).patients;
  if(generation!==loadGeneration)return;
  session.value=nextSession;patients.value=nextPatients;
  loadedInvalidation=revision;
  const selectedId=String(route.query.patient_id||selected.value?.id||'');
  selected.value=showDeleted.value?null:patients.value.find(p=>p.id===selectedId)||null;
 }
 catch(e){if(generation===loadGeneration)error.value=String(e);} finally{if(generation===loadGeneration){
  busy.value=false;
  if(active && !error.value && loadedInvalidation<invalidations && !changeOpen.value && !registrationOpen.value && !createOpen.value)void load();
 }}
}
async function beginCreate() {
 try { const init=await patientInitApi();genders.value=init.sex || [];name.value='';gender.value='';birth.value='';createOpen.value=true; }
 catch(e){ElMessage.error(String(e));}
}
async function toggleTrash(){showDeleted.value=!showDeleted.value;selected.value=null;patients.value=[];await load();}
async function beginChange(patient:any,action:'delete'|'restore'){
 if(busy.value)return;
 changePatient.value=patient;changeAction.value=action;changeReason.value='';confirmBusNo.value='';preview.value=null;changeError.value='';changeOpen.value=true;
 if(action==='delete')await refreshChangePreview();
}
async function refreshChangePreview(){
 if(busy.value||!changePatient.value)return;
 busy.value=true;
 changeError.value='';preview.value=null;
 try{preview.value=await hospitalRequest(`/patients/${changePatient.value.id}/deletion-preview`);changePatient.value=preview.value.patient;
 }catch(e){changeError.value=String(e);}finally{busy.value=false;}
}
async function confirmChange(){
 if(busy.value||(changeAction.value==='delete'&&!preview.value?.can_delete)||!changeReason.value.trim()||confirmBusNo.value!==changePatient.value?.bus_no)return;
 busy.value=true;
 changeError.value='';
 try{await hospitalRequest(`/${changeAction.value==='delete'?'delete-patient':'restore-patient'}`,{patient_id:changePatient.value.id,expected_version:changePatient.value.version,reason:changeReason.value.trim(),confirm_bus_no:confirmBusNo.value});
  changeOpen.value=false;selected.value=null;await load();ElMessage.success(changeAction.value==='delete'?'患者已移入回收站，原有记录保留':'患者已恢复，原有病历号和记录不变');
 }catch(e){changeError.value=String(e);}finally{busy.value=false;}
}
async function create() {
 if(!name.value.trim()) return ElMessage.warning('请填写患者姓名');
 busy.value=true;
 try { await openClinicSession();const created:any=await createPatientApi({name:name.value.trim(),activeFlag:true,
  genderEnum:gender.value || 'UNKNOWN',...(birth.value?{birthDate:birth.value}:{})});
  createOpen.value=false;query.value=name.value.trim();await load();selected.value=patients.value.find(p=>p.id===String(created.id)) || null;ElMessage.success('已建立原生患者档案');
 } catch(e){ElMessage.error(String(e));} finally{busy.value=false;}
}
async function synchronize() {
 busy.value=true;
 try { const list=(await clinicRequest('/patients')).patients; let imported=0;
  for(const patient of list) { await hospitalRequest(`/import/${encodeURIComponent(patient.case_id)}`,{});imported++; }
  await load();ElMessage.success(`${imported} 份已发布病例已关联全院患者；未生成治疗或费用`);
 } catch(e){ElMessage.error(String(e));await load();} finally{busy.value=false;}
}
async function register(patient:any) {
 try { session.value=await openClinicSession();
  if(!session.value.actor.department_id){selected.value=patient;departmentDialogOpen.value=true;return;}
  doctors.value=(await hospitalRequest('/doctors')).doctors;
  doctorId.value=String(session.value.actor.practitioner_id || '');registrationPatient.value=patient;registrationRequest.value=crypto.randomUUID();registrationOpen.value=true;
 } catch(e){ElMessage.error(String(e));}
}
async function confirmRegistration() {
 if(!doctorId.value)return ElMessage.warning('请选择接诊医生');
 if(busy.value)return;
 try {
  busy.value=true;
  const result=await hospitalRequest('/register',{patient_id:registrationPatient.value.id,organization_id:session.value.department.id,doctor_id:doctorId.value,simulation:true,request_id:registrationRequest.value});
  registrationOpen.value=false;ElMessage.success('已进入所选医生的门诊待诊队列');
  if(doctorId.value===String(session.value.actor.practitioner_id)){
   doctorPatientStore.requestQueueFocus(String(result.encounter_id),registrationRequest.value);
   await router.push('/outpatient/doctor-station');
  }
  else ElMessage.info('请使用所选医生账号登录，并选择相同科室接诊');
 } catch(e){ElMessage.error(String(e));} finally{busy.value=false;}
}
onMounted(load);
onActivated(()=>{active=true;if(loadedInvalidation<invalidations)void load();});
onDeactivated(()=>{active=false;});
useEventListener(window,'allergy-history-changed',()=>{
 ++invalidations;if(active && !busy.value && !changeOpen.value && !registrationOpen.value && !createOpen.value)void load();
});
watch(()=>[changeOpen.value,registrationOpen.value,createOpen.value],()=>{
 if(active && !busy.value && !changeOpen.value && !registrationOpen.value && !createOpen.value && loadedInvalidation<invalidations)void load();
});
watch(()=>[route.path,route.query.patient_id,route.query.deleted,route.query.q],()=>{
 if(route.path==='/allergy/patients' && route.query.patient_id){
  showDeleted.value=route.query.deleted==='1';query.value=String(route.query.q||'');void load();
 }
});
watch(()=>authStore.getSelectedOrganization(),()=>{registrationOpen.value=false;session.value=null;selected.value=null;void load();});
</script>
<template>
 <section class="hospital-patients" v-loading="busy">
  <div class="actions"><ElInput v-model="query" clearable placeholder="患者姓名或全院病历号" @keyup.enter="load" /><ElButton @click="load">查找</ElButton>
   <ElButton v-if="!showDeleted && (session?.actor.doctor || session?.actor.is_admin)" type="primary" @click="beginCreate">新建患者</ElButton>
   <ElButton v-if="!showDeleted && session?.actor.can_review" @click="synchronize">同步已发布历史病例</ElButton>
   <ElButton v-if="session?.actor.doctor || session?.actor.is_admin" :type="showDeleted?'primary':'default'" @click="toggleTrash">{{showDeleted?'返回患者列表':'患者回收站'}}</ElButton>
   <ElTag type="info">{{session?.department.name || '当前科室'}}</ElTag></div>
  <ElAlert v-if="error" :title="error" type="error" :closable="false" />
  <ElAlert v-if="showDeleted" title="回收站只隐藏患者，不清除病历、检查、用药、收费或历史原件；恢复后仍使用原病历号。" type="info" :closable="false" />
  <div class="patients-layout"><aside>
   <div v-for="patient in patients" :key="patient.id" class="patient" :class="{active:selected?.id===patient.id}">
    <button :disabled="showDeleted" @click="selected=patient"><strong>{{patient.name}}</strong><span>{{patient.bus_no}}</span><small>{{showDeleted?'已移入回收站':patient.history_available?'有已审核历史':'原生患者档案'}}</small></button>
    <ElButton v-if="!showDeleted && (session?.department.class_enum==='CLINIC' || (session?.actor.is_admin && !session.actor.department_id)) && (session?.actor.doctor || session?.actor.is_admin)" size="small" @click="register(patient)">模拟挂号</ElButton>
    <ElButton v-if="!showDeleted" size="small" type="danger" plain @click="beginChange(patient,'delete')">删除患者</ElButton>
    <ElButton v-if="showDeleted" size="small" type="primary" @click="beginChange(patient,'restore')">恢复患者</ElButton>
   </div><ElEmpty v-if="!busy&&!patients.length" description="没有匹配患者" />
   <p class="muted">最多显示100名；同名患者请核对病历号，不自动合并。正式收费挂号使用挂号收费模块。</p>
  </aside><main><ElEmpty v-if="showDeleted" description="选择恢复患者后，可在患者列表继续查看原有资料" /><SharedHistory v-else :patient-id="selected?.id" /></main></div>
  <ElDialog v-model="changeOpen" :title="changeAction==='delete'?'删除患者（可恢复）':'恢复患者'" width="560px" :close-on-click-modal="false">
   <p>{{changePatient?.name}} · {{changePatient?.bus_no}}</p>
   <ElAlert v-if="changeAction==='delete'" title="只将患者移入回收站，不删除就诊、病历、检查、药品、收费和原件。存在未结束业务时不能删除。" type="warning" :closable="false" />
   <ElAlert v-if="changeError" :title="changeError" type="error" :closable="false" />
   <ActionBlockers v-if="changeAction==='delete'" :items="deletionBlockers" />
   <label>操作原因<ElInput v-model="changeReason" aria-label="患者删除或恢复原因" type="textarea" maxlength="500" placeholder="例如：清理已结束的验收患者" /></label>
   <label>输入病历号 {{changePatient?.bus_no}} 确认<ElInput v-model="confirmBusNo" aria-label="确认患者病历号" /></label>
   <p class="muted" role="status">{{changeHint}}</p>
   <template #footer><ElButton :disabled="busy" @click="changeOpen=false">取消</ElButton><ElButton v-if="changeAction==='delete'" :disabled="busy" @click="refreshChangePreview">重新核对删除条件</ElButton><ElButton :type="changeAction==='delete'?'danger':'primary'" :disabled="busy||(changeAction==='delete'&&!preview?.can_delete)||!changeReason.trim()||confirmBusNo!==changePatient?.bus_no" :loading="busy" @click="confirmChange">{{changeAction==='delete'?'移入回收站':'确认恢复'}}</ElButton></template>
  </ElDialog>
  <ElDialog v-model="registrationOpen" title="模拟门诊挂号" width="480px" :close-on-click-modal="false">
   <p>{{registrationPatient?.name}} · {{registrationPatient?.bus_no}} · {{session?.department.name}}</p>
   <label>接诊医生<ElSelect v-model="doctorId" placeholder="选择当前科室医生"><ElOption v-for="doctor in doctors" :key="doctor.id" :value="doctor.id" :label="`${doctor.name}（${doctor.user_name}）`" :disabled="!session?.actor.is_admin && doctor.id!==String(session?.actor.practitioner_id)" /></ElSelect></label>
   <p class="muted">本次挂号进入【{{session?.department.name}}】所选医生的队列。已有患者不会被替换；其他科室的在诊患者需切回原科室查看。免挂号费，不调用医保。</p>
   <template #footer><ElButton @click="registrationOpen=false">取消</ElButton><ElButton type="primary" :loading="busy" @click="confirmRegistration">创建模拟就诊</ElButton></template>
  </ElDialog>
  <ElDialog v-model="createOpen" title="新建全院患者档案" width="460px" :close-on-click-modal="false">
   <label>姓名（必填）<ElInput v-model="name" placeholder="患者姓名；测试请使用明确的模拟姓名" /></label>
   <label>性别<ElSelect v-model="gender" clearable placeholder="不确定可留空"><ElOption v-for="item in genders" :key="String(item.value)" :value="String(item.value)" :label="item.label" /></ElSelect></label>
   <label>出生日期<ElDatePicker v-model="birth" type="date" value-format="YYYY-MM-DD HH:mm:ss" placeholder="未确认可留空" /></label>
   <template #footer><ElButton @click="createOpen=false">取消</ElButton><ElButton type="primary" :loading="busy" @click="create">保存患者</ElButton></template>
  </ElDialog>
 </section>
 <DepartmentContextDialog v-model="departmentDialogOpen" :target-path="selected?.id ? `/allergy/patients?patient_id=${selected.id}` : '/allergy/patients'" />
</template>
<style scoped>
.hospital-patients{display:flex;flex:1;flex-direction:column;min-height:0;overflow:hidden}.hospital-patients .patients-layout{flex:1;min-height:0;overflow:hidden}.patients-layout>aside{min-height:0;overflow:auto}.patients-layout>main{min-height:0;overflow:hidden}
.actions{display:flex;gap:10px;align-items:center;flex-wrap:wrap;padding:14px;background: var(--el-bg-color);border:1px solid var(--el-border-color-light)}.actions .el-input{width:280px}.patients-layout{display:grid;grid-template-columns:240px minmax(0,1fr);gap:16px;margin-top:16px;min-height:65vh}.patient{border:1px solid var(--el-border-color-light);border-radius:8px;padding:12px;margin-bottom:10px;background:#fff}.patient.active{border:2px solid var(--el-color-primary)}.patient button:not(.el-button){border:0;background:none;text-align:left;display:flex;flex-direction:column;gap:6px;width:100%;cursor:pointer;margin-bottom:8px}.patient span,.patient small,.muted{font-size:12px;color:var(--el-text-color-secondary)}main{min-width:0;border:1px solid var(--el-border-color-light);background:#fff}label{display:block;margin:16px 0}label .el-input,label .el-select,label .el-date-editor{display:block;margin-top:8px;width:100%}@media(max-width:850px){.patients-layout{grid-template-columns:1fr}}
</style>
