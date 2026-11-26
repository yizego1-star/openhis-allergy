import { hospitalRequest } from '#/views/allergy/department/api';
export interface RunBinding {
  binding_id: string;
  model: string;
  provider: string;
  model_id: string;
  source: string;
  identity_verified: boolean;
  participant: string;
  task_file_sha256: string;
  prompt_sha256: string;
  host_session_id: string;
}
export interface RunEvent {
  sequence: number;
  at: number;
  event: string;
  details: Record<string, unknown>;
}
export interface RunSnapshot extends RunEvent {
  details: {
    phase: string;
    complete: boolean;
    missing: string[];
    capture_started: number;
    capture_ended: number;
    scope: Record<string, unknown>;
    business?: Record<string, unknown>;
    environment: Record<string, unknown>;
    catalog_sha256?: string;
    pg_repeatable_read: boolean;
  };
}
export interface RunMetrics {
  call_categories: Record<string, number>;
  operation_states: Record<string, number>;
  call_count: number;
  call_states: Record<string, number>;
  tool_service_seconds: number;
  run_wall_seconds: number | null;
  model_reasoning_seconds: null;
  recovery_candidates: number;
  confirmed_recoveries: null;
  dui_event_count: number;
  identity_switches_observed: Record<string, { switches: number; calls_without_field: number }>;
}
export interface RunSummary {
  run_id: string;
  channel: 'mcp' | 'dui';
  purpose: string;
  task_ref: string;
  created: number;
  state: string;
  models: string[];
  metrics: RunMetrics;
  completeness: { has_start_snapshot: boolean; has_end_snapshot: boolean; closed: boolean };
}
export interface RunDetail extends Omit<RunSummary, 'models'> {
  bindings: Record<string, RunBinding>;
  events: RunEvent[];
  snapshots: RunSnapshot[];
  declaration: { input_protocol: string };
  scenarios: string[];
  connection_events: RunEvent[];
  calls_total: number;
  calls: {
    id: string;
    tool: string;
    operation: string;
    state: string;
    started: number;
    ended?: number;
    binding_id: string;
    generation: string;
    actor: Record<string, string>;
  }[];
}
const base = '/agent-execution-logs/runs';
export const listRuns = (model = '', channel = '') =>
  hospitalRequest<{
    installed: boolean;
    runs: RunSummary[];
    message?: string;
    limit?: number;
  }>(`${base}?${new URLSearchParams({ model, channel })}`);
export const runDetail = (id: string) =>
  hospitalRequest<RunDetail>(`${base}/${encodeURIComponent(id)}`);
export const createRun = (body: Record<string, string>) => hospitalRequest<RunDetail>(base, body);
export const changeRun = (id: string, action: string, body: Record<string, unknown> = {}) =>
  hospitalRequest<RunDetail>(`${base}/${encodeURIComponent(id)}/${action}`, body);
