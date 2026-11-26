import { hospitalRequest } from '#/views/allergy/department/api';
import type { ActionBlocker } from '#/components/action-blockers.types';

export interface ResultTarget {
  kind: string;
  id: string;
  label: string;
}
export interface RunAssociation {call_id: string; run_id: string; binding_id: string; model?: string; provider?: string; source: string}
export interface TaskSummary {
  id: string;
  name: string;
  kind: string;
  state: string;
  state_label: string;
  patient_name: string;
  patient_record?: string;
  patient_id?: string;
  encounter_id?: string;
  steps: number;
  done: number;
  uncertain: number;
  rejections?: number;
  calls: number;
  updated: number;
  created: number;
  report?: string;
  legacy: boolean;
  cash_spent?: string;
}
export interface LogEntry {
  observation?: RunAssociation | null;
  id: string;
  operation: string;
  label: string;
  state: string;
  state_label: string;
  created?: number;
  started?: number;
  ended?: number;
  submitted_at?: number;
  completed_at?: number;
  duration_ms?: number;
  reason?: string;
  request_id?: string;
  tool?: string;
  error_code?: string;
  actor: Record<string, any>;
  client?: { name?: string; version?: string };
  request: unknown;
  result: any;
  targets?: ResultTarget[];
}
export interface TaskDetail {
  run_associations?: RunAssociation[];
  state?: string;
  state_label?: string;
  blocking_call?: LogEntry | null;
  rejections?: number;
  archived?: boolean;
  partially_deleted?: boolean;
  recycle_id?: string;
  id: string;
  name: string;
  kind: string;
  mode: string;
  objective: string;
  created: number;
  patient: { id?: string; name?: string; record?: string };
  encounter_id?: string;
  department_id?: string;
  cash_spent?: string;
  scope: Record<string, any>;
  operations: LogEntry[];
  calls: LogEntry[];
  targets: ResultTarget[];
  calls_total: number;
  events: any[];
  report?: { outcome?: string; markdown?: string };
  uncertain: number;
  legacy: boolean;
  coverage: string;
}
export const base = '/agent-execution-logs';
export function listTasks(filters: Record<string, string | number>) {
  return hospitalRequest<{
    available: boolean;
    tasks: TaskSummary[];
    total: number;
    stats: Record<string, number>;
    coverage: string;
  }>(`${base}?${new URLSearchParams(Object.entries(filters).map(([k, v]) => [k, String(v)]))}`);
}
export const taskDetail = (id: string) =>
  hospitalRequest<TaskDetail>(`${base}/${encodeURIComponent(id)}`);
export const olderCalls = (id: string, offset: number) =>
  hospitalRequest<{ calls: LogEntry[]; total: number }>(
    `${base}/${encodeURIComponent(id)}/calls?offset=${offset}`,
  );
export const resultDetail = (id: string, target: ResultTarget) =>
  hospitalRequest<any>(
    `${base}/${encodeURIComponent(id)}/results/${encodeURIComponent(target.kind)}/${encodeURIComponent(target.id)}`,
  );
export const unboundCalls = (page: number, q = '') =>
  hospitalRequest<{ calls: LogEntry[]; total: number }>(
    `${base}/activity?page=${page}&page_size=30&q=${encodeURIComponent(q)}`,
  );

export interface ReversalPlan {
  task_id: string;
  operation_id?: string;
  allowed: boolean;
  conflicts: string[];
  blockers?: ActionBlocker[];
  dependencies: string[];
  tasks: { id: string; name: string; partial: boolean }[];
  steps: number;
  rows: number;
  rows_complete: boolean;
  steps_list: { id: string; task_id: string; label: string; state: string }[];
  changes: { table: string; label: string; action: string; count: number }[];
  records: { table: string; label: string; key: Record<string, string | number> }[];
  confirm_name: string;
  guard?: string;
  note: string;
}
export interface RecycleEntry {
  id: string;
  task_id: string;
  operation_id?: string;
  status: 'DELETED' | 'RESTORED';
  reason: string;
  actor_id: string;
  created_at: string;
  restored_at?: string;
  restored_by?: string;
  tasks: { id: string; name: string; partial: boolean }[];
  steps: number;
  rows: number;
}
export const deletePreview = (id: string, body: unknown) =>
  hospitalRequest<ReversalPlan>(`${base}/${encodeURIComponent(id)}/delete-preview`, body);
export const deleteExecution = (id: string, body: unknown) =>
  hospitalRequest<{ id: string; status: string }>(`${base}/${encodeURIComponent(id)}/delete`, body);
export const recycleEntries = () =>
  hospitalRequest<{ items: RecycleEntry[] }>(`${base}/recycle-bin`);
export const restorePreview = (id: string) =>
  hospitalRequest<ReversalPlan>(
    `${base}/recycle-bin/${encodeURIComponent(id)}/restore-preview`,
    {},
  );
export const restoreExecution = (id: string, body: unknown) =>
  hospitalRequest<{ id: string; status: string }>(
    `${base}/recycle-bin/${encodeURIComponent(id)}/restore`,
    body,
  );
