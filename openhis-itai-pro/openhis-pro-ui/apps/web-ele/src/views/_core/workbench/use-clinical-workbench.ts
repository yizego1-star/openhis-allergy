import { computed, onMounted, ref, watch } from 'vue';
import { useAuthStore } from '#/store';
import { openClinicSession } from '#/views/allergy/department/api';
import { clinicalWorkbenchItems, type ClinicalWorkbenchActor } from './workbench-clinical-model';

export function useClinicalWorkbench() {
  const auth = useAuthStore();
  const actor = ref<ClinicalWorkbenchActor | null>(null);
  let generation = 0;
  async function load() {
    const request = ++generation;
    actor.value = null;
    try {
      const session = await openClinicSession();
      if (generation === request) actor.value = session.actor;
    } catch { /* Non-clinical roles retain their own native workbench. */ }
  }
  onMounted(load);
  watch(() => auth.getSelectedOrganization(), load);
  return { clinicalItems: computed(() => clinicalWorkbenchItems(actor.value)) };
}
