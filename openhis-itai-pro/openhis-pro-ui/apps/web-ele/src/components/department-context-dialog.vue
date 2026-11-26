<script setup lang="ts">
import { ref, watch } from 'vue';
import { useRouter } from 'vue-router';
import { ElAlert, ElButton, ElDialog, ElMessage, ElOption, ElSelect } from 'element-plus';
import { getAvailableOrganizationUnitsApi } from '#/api/core/auth';
import { unwrapApiList } from '#/utils/api/unwrap-api-list';
import { switchOrganizationUnitSession } from '#/utils/auth/switch-organization-unit-session';
import { confirmEmrDiscardUnsaved } from '#/emrEditor';
const open = defineModel<boolean>({ default: false });
const props = defineProps<{ targetPath: string }>();
const router = useRouter();
const options = ref<any[]>([]), selected = ref(''), busy = ref(false), error = ref('');
watch(open, async value => {
  if (!value) return;
  busy.value = true; error.value = ''; selected.value = '';
  try { options.value = unwrapApiList(await getAvailableOrganizationUnitsApi()); }
  catch (e) { error.value = String(e); }
  finally { busy.value = false; }
}, { immediate: true });
async function enter() {
  if (!selected.value || busy.value || !(await confirmEmrDiscardUnsaved())) return;
  busy.value = true;
  try {
    await switchOrganizationUnitSession(selected.value);
    // Reload only this tab so all native panels use the new server scope.
    window.location.assign(router.resolve(props.targetPath).href);
  } catch (e) { ElMessage.error(String(e)); busy.value = false; }
}
</script>
<template>
  <ElDialog v-model="open" title="选择业务科室" width="460px" :close-on-click-modal="false">
    <ElAlert title="当前为全院管理。接诊、护理和医技业务需明确工作科室；选择科室不会新增岗位权限。" type="info" :closable="false" />
    <ElAlert v-if="error" :title="error" type="error" :closable="false" />
    <ElSelect v-model="selected" aria-label="选择业务科室" placeholder="选择已有授权的业务科室" class="mt-4 w-full" :loading="busy">
      <ElOption v-for="item in options" :key="String(item.id)" :value="String(item.id)" :label="item.displayName || item.name || String(item.id)" />
    </ElSelect>
    <p v-if="!busy && !error && !options.length" class="mt-3">当前没有可进入的业务科室，请由管理员核对已有岗位配置。</p>
    <template #footer><ElButton :disabled="busy" @click="open=false">取消</ElButton><ElButton type="primary" :disabled="!selected || busy" :loading="busy" @click="enter">进入科室业务</ElButton></template>
  </ElDialog>
</template>
