<script setup lang="ts">
import { onActivated, onDeactivated, onBeforeUnmount, ref } from 'vue';
import { onBeforeRouteLeave } from 'vue-router';
import { isForceLogoutSession, registerEmrUnsavedGuard } from '#/emrEditor';

import AdviceWorkspace from './components/advice-workspace.vue';
import WorkflowStatus from '#/views/allergy/workflow/WorkflowStatus.vue';

defineOptions({ name: 'Advice' });

const props = withDefaults(
  defineProps<{
    encounterId?: string;
    patientId?: string;
  }>(),
  { encounterId: '', patientId: '' },
);

const workspaceRef = ref<InstanceType<typeof AdviceWorkspace> | null>(null);
let active=false;
let releaseUnsavedGuard=()=>{};
const guard=async()=>!active || isForceLogoutSession() || (await workspaceRef.value?.confirmDiscardUnsavedIfNeeded() ?? true);
onActivated(()=>{active=true;releaseUnsavedGuard=registerEmrUnsavedGuard(guard);});
onDeactivated(()=>{active=false;releaseUnsavedGuard();});
onBeforeUnmount(()=>releaseUnsavedGuard());
onBeforeRouteLeave(guard);

defineExpose({
  confirmDiscardUnsavedIfNeeded: guard,
  loadAdviceInit: () => workspaceRef.value?.loadAdviceInit(),
  reload: () => workspaceRef.value?.reload(),
});
</script>

<template>
  <div class="flex h-full min-h-0 flex-col">
    <WorkflowStatus :encounter-id="props.encounterId" />
    <AdviceWorkspace ref="workspaceRef" class="min-h-0 flex-1" v-bind="props" />
  </div>
</template>
