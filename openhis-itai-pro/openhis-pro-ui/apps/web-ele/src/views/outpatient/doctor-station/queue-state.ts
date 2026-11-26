export type QueueStatusFilter = 'all' | 'completed' | 'in-progress' | 'waiting';
export const WAITING_STATUS_CODES = new Set(['PLANNED', 'REGISTERED', 'TRIAGED']);
export const IN_PROGRESS_STATUS_CODES = new Set(['IN_PROGRESS', 'ON_HOLD']);
export const COMPLETED_STATUS_CODES = new Set(['COMPLETED', 'DISCHARGED']);

export function normalizeQueueStatusEnum(value: unknown): string {
  return value == null ? '' : String(value).trim().toUpperCase();
}

export function matchDoctorQueueStatusFilter(value: unknown, filter: QueueStatusFilter): boolean {
  const code = normalizeQueueStatusEnum(value);
  if (filter === 'waiting') return WAITING_STATUS_CODES.has(code);
  if (filter === 'in-progress') return IN_PROGRESS_STATUS_CODES.has(code);
  if (filter === 'completed') return COMPLETED_STATUS_CODES.has(code);
  return true;
}

export function filterWaitingPatientsByStatus<T extends { statusEnum?: unknown }>(rows: T[], filter: QueueStatusFilter): T[] {
  return rows.filter((row) => matchDoctorQueueStatusFilter(row.statusEnum, filter));
}

/** Selection is independent of the sidebar status filter. Never truncate the queue to one patient. */
export function resolveQueueSelection<T extends { encounterId: string }>(rows: T[], selectedId: string, focusId = ''): T | null {
  return rows.find((row) => row.encounterId === focusId)
    ?? rows.find((row) => row.encounterId === selectedId)
    ?? rows[0] ?? null;
}

/** Reject late responses after route, department, doctor, date or search changes. */
export function createQueueRequestGate() {
  let generation = 0;
  return {
    begin: () => ++generation,
    invalidate: () => { generation++; },
    isCurrent: (request: number) => request === generation,
  };
}
