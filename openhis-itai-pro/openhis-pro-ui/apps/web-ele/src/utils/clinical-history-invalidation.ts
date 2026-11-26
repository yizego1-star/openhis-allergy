export const CLINICAL_HISTORY_CHANGED='allergy-history-changed';
export const CLINICAL_HISTORY_SIGNAL='openhis:clinical-history-revision';
export const CLINICAL_ENCOUNTERS_CHANGED='allergy-encounters-changed';

/** Notify only successful clinical writes, never list/get POSTs or session setup. */
export function isClinicalHistoryMutation(url:string,method='GET'):boolean {
  if(!['POST','PUT','PATCH','DELETE'].includes(method.toUpperCase()))return false;
  let path:string;
  try { path=new URL(url,'http://local.invalid').pathname; } catch { return false; }
  if(path.startsWith('/allergy-review-api/hospital/agent-execution-logs/'))return /\/(?:delete|restore)$/.test(path);
  if(/^\/allergy-review-api\/(?:hospital|clinic)\//.test(path)){
    return !/\/(?:session|history|activities|patients|deleted-patients|doctors)$/.test(path);
  }
  if(/^\/allergy-review-api\/cases\/[^/]+\/(?:publish|withdraw|restore-publication|correct-record\/[^/]+|record-date\/[^/]+)$/.test(path))return true;
  return /\/(?:document|doctorStation\w*Manage)\/(?:create|save|update|delete|sign|withdraw|cancel|start|complete|stop|supplement|void)/i.test(path);
}

/** Same-window notification plus a cross-tab signal containing no patient data. */
export function announceClinicalHistoryChange(target:EventTarget|undefined=typeof window==='undefined'?undefined:window,encountersChanged=false) {
  target?.dispatchEvent(new Event(CLINICAL_HISTORY_CHANGED));
  if(encountersChanged)target?.dispatchEvent(new Event(CLINICAL_ENCOUNTERS_CHANGED));
  try { (target as Window|undefined)?.localStorage?.setItem(CLINICAL_HISTORY_SIGNAL,`${encountersChanged?'encounter:':''}${Date.now()}-${Math.random()}`); }
  catch { /* Storage can be disabled; same-window updates still work. */ }
}

export function relayClinicalHistoryChange(event:Pick<StorageEvent,'key'|'newValue'>,
  target:EventTarget|undefined=typeof window==='undefined'?undefined:window) {
  if(event.key===CLINICAL_HISTORY_SIGNAL && event.newValue){
    target?.dispatchEvent(new Event(CLINICAL_HISTORY_CHANGED));
    if(event.newValue.startsWith('encounter:'))target?.dispatchEvent(new Event(CLINICAL_ENCOUNTERS_CHANGED));
  }
}

export function notifyClinicalHistoryMutation(url:string,method:string,success:boolean,
  target:EventTarget|undefined=typeof window==='undefined'?undefined:window) {
  if(success && isClinicalHistoryMutation(url,method))announceClinicalHistoryChange(target,/\/archive-encounter(?:\?|$)/.test(url)||/\/agent-execution-logs\/[^?]+\/(?:delete|restore)(?:\?|$)/.test(url));
}
