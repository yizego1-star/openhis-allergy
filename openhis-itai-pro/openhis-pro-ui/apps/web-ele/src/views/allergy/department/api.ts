import { useAccessStore } from '@vben/stores';
import { requireLoginScopeReady } from '#/utils/auth/require-login-scope-ready';
import { notifyClinicalHistoryMutation } from '#/utils/clinical-history-invalidation';

export const CLINIC_API = '/allergy-review-api/clinic';
export function allergyHeaders() {
  return { Authorization: `Bearer ${useAccessStore().accessToken || ''}` };
}
async function scopedRequest<T = any>(base: string, path: string, body?: unknown): Promise<T> {
  const response = await fetch(`${base}${path}`, {
    method: body === undefined ? 'GET' : 'POST',
    headers: { ...allergyHeaders(), 'Content-Type': 'application/json' },
    cache: 'no-store',
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `请求失败：${response.status}`);
  notifyClinicalHistoryMutation(`${base}${path}`,body===undefined?'GET':'POST',result.success!==false);
  return result as T;
}
export function clinicRequest<T = any>(path: string, body?: unknown): Promise<T> {
  return scopedRequest<T>(CLINIC_API, path, body);
}
export async function openClinicSession() {
  await requireLoginScopeReady();
  return clinicRequest('/session', {});
}
export async function hospitalRequest<T = any>(path: string, body?: unknown): Promise<T> {
  return scopedRequest<T>('/allergy-review-api/hospital', path, body);
}
