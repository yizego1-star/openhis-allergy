import { onMounted, onUnmounted, watch, type Ref } from 'vue';
import { announceClinicalHistoryChange } from '#/utils/clinical-history-invalidation';

/** External Agent writes do not pass through the browser's request interceptor. */
export function useAgentClinicalRevision(token: () => string | null | undefined, scope: Ref<string>) {
  let revision: string | undefined;
  let generation = 0;
  let busy = false;
  let timer: ReturnType<typeof setInterval> | undefined;
  let controller: AbortController | undefined;
  async function check() {
    const auth = token();
    if (!auth || busy || document.visibilityState !== 'visible') return;
    busy = true;
    const current = generation;
    controller = new AbortController();
    const timeout = setTimeout(() => controller?.abort(), 5000);
    try {
      const response = await fetch('/allergy-review-api/hospital/agent-revision', {
        headers: { Authorization: `Bearer ${auth}` }, cache: 'no-store', signal: controller.signal,
      });
      if (!response.ok) return;
      const data = await response.json();
      if (current !== generation || typeof data.revision !== 'string') return;
      if (revision !== undefined && revision !== data.revision) announceClinicalHistoryChange(window, true);
      revision = data.revision;
    } catch { /* An unavailable optional adapter signal must not interrupt clinical editing. */ }
    finally { clearTimeout(timeout); busy = false; }
  }
  function visible() { void check(); }
  watch(scope, () => { generation++; revision = undefined; controller?.abort(); void check(); });
  onMounted(() => { void check(); timer = setInterval(() => void check(), 10000); document.addEventListener('visibilitychange', visible); });
  onUnmounted(() => { generation++; controller?.abort(); clearInterval(timer); document.removeEventListener('visibilitychange', visible); });
}
