export type TimelinePurpose = 'all' | 'tests' | 'medications' | 'treatment';
export interface Evidence {
  case_id?: string; version?: number; record_id?: string; document_id?: string; document_title?: string;
  page?: number; row?: number; field?: string; table?: string; id?: string; revision?: number;
}
export interface TimelineEvent {
  date_review?: {state:'known'|'needs_review'|'unknown_confirmed'|'not_applicable';reason:string};
  id: string; kind: string; kind_label: string; title: string;
  clinical_time: string | null; time_precision: string; time_original: string;
  origin: string; status: string; status_label: string; encounter_id?: string;
  facts: Record<string, any>; evidence: Evidence[]; warnings: string[];
  observations?: Array<{ name: string; value: unknown; unit: string | null; reference: unknown;
    reference_type: string; percent_predicted: unknown; z_score: unknown }>;
  also_recorded_as?: string[];
}
export interface TimelineGroup {
  date_review_state?:string;
  transfer_visit?: Record<string,unknown>;
  id: string; title: string; date: string | null; encounter_id?: string; origin: string;
  events: TimelineEvent[];
}
export interface TimelineResult {
  can_manage_encounters?:boolean;
  date_review?:Evidence & {pending_count?:number};
  schema_version: string; patient: { id: string; name: string; bus_no: string };
  groups: TimelineGroup[]; total_groups: number; total_events: number;
  counts: Record<string, number>; page: number; pages: number; page_size: number;
  scope: { as_of: string | null; before_encounter: string; original_pages_available: boolean };
  publication: { case_id: string; version: number } | null;
  withdrawn: boolean; notice: string; can_review: boolean; can_original: boolean;
}
export const timelineKinds: Record<string, string> = {
  visit: '就诊', note: '病历与病史', diagnosis: '诊断', medication: '用药', dispense: '发药',
  test: '检查报告', request: '检查申请', procedure: '治疗与执行', immunotherapy: '脱敏', other: '其他资料',
};
export function timelineDate(value?: string | null, markDay=true) {
  if (!value) return '日期未明确';
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value+(markDay?'（时分未记录）':'');
  return value.replace('T', ' ').replace(/\.\d+/, '').replace(/[+]08:00$/, '');
}
export function needsDateReview(item:Pick<TimelineEvent,'clinical_time'|'date_review'>) {
  return !item.clinical_time && (!item.date_review || item.date_review.state==='needs_review');
}
export function historyDateLabel(item:Pick<TimelineEvent,'clinical_time'|'date_review'>) {
  if(item.clinical_time)return timelineDate(item.clinical_time);
  if(item.date_review?.state==='not_applicable')return '日期不适用';
  if(item.date_review?.state==='unknown_confirmed')return '已核查，原件无明确日期';
  return '日期待核查';
}
export function originLabel(value: string) {
  return ({ historical: '历史导入', simulation: '模拟就诊', native: '系统记录' } as Record<string, string>)[value] || value;
}
