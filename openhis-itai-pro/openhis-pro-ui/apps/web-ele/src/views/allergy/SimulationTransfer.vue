<script setup lang="ts">
import { ref } from 'vue';
import { ElButton, ElDialog, ElInput, ElMessage, ElOption, ElSelect } from 'element-plus';
import { hospitalRequest } from './department/api';
const props=defineProps<{patientId:string;visit:any}>();
const emit=defineEmits<{changed:[]}>();
const open=ref(false),busy=ref(false),doctors=ref<any[]>([]),doctorId=ref(''),reason=ref('');
async function begin(){
 try{doctors.value=(await hospitalRequest('/doctors')).doctors;doctorId.value='';reason.value='';open.value=true;}
 catch(e){ElMessage.error(String(e));}
}
async function transfer(){
 if(!doctorId.value || !reason.value.trim())return ElMessage.warning('请选择接收医生并填写转交原因');
 busy.value=true;
 try{await hospitalRequest('/reassign',{patient_id:props.patientId,encounter_id:props.visit.encounter_id,
  doctor_id:doctorId.value,expected_version:props.visit.version,reason:reason.value.trim()});
  open.value=false;ElMessage.success('已转交模拟就诊，请接收医生刷新相同科室、就诊日期的队列');emit('changed');
 }catch(e){ElMessage.error(String(e));}finally{busy.value=false;}
}
</script>
<template>
 <ElButton size="small" @click="begin">转交模拟就诊</ElButton>
 <ElDialog v-model="open" title="转交当前模拟门诊" width="500px" :close-on-click-modal="false" append-to-body>
  <p>{{visit.department_name}} · {{visit.bus_no}} · 当前医生：{{visit.doctor_name || '未指定'}}</p>
  <label>接收医生<ElSelect v-model="doctorId" placeholder="选择同科室医生"><ElOption v-for="doctor in doctors" :key="doctor.id" :value="doctor.id" :label="`${doctor.name}（${doctor.user_name}）`" :disabled="doctor.id===visit.doctor_id" /></ElSelect></label>
  <label>转交原因<ElInput v-model="reason" type="textarea" :rows="3" maxlength="500" /></label>
  <p>保留同一次就诊、已有病历、诊断、医嘱及原作者。转交后接收医生可继续在诊操作。</p>
  <template #footer><ElButton @click="open=false">取消</ElButton><ElButton type="primary" :loading="busy" @click="transfer">确认转交</ElButton></template>
 </ElDialog>
</template>
<style scoped>label{display:flex;flex-direction:column;gap:8px;margin:16px 0}p{line-height:1.7;color:var(--el-text-color-regular)}</style>
