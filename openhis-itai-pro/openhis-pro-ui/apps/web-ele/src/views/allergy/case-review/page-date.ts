/** Explicit physician-confirmed page dates; never infer a day from PDF order. */
export type DatedRecord = {
  record_id: string;
  kind: string;
  occurred_at_candidate?: string | null;
  data: Record<string, any>;
};
export type DateOverride = {
  action: 'corrected' | 'exclude';
  corrected_record?: Omit<DatedRecord, 'record_id'>;
};
export type DateOverrides = Record<string, DateOverride>;

// Only event-level fields. Birth dates, next appointments, signatures, history
// dates and dates inside table rows are deliberately not rewritten.
const EVENT_DATE_FIELDS = new Set([
  'date', 'datetime', 'occurred_at', 'visit_date', 'visit_datetime', 'visit_time',
  'test_date', 'test_time', '日期', '就诊日期', '就诊时间', '检查日期', '检查时间',
  'test_datetime','report_date','report_datetime','examination_date','检测日期','检测时间',
  '报告日期','报告时间','检验日期','检验时间',
]);
const CURRENT_RECORD_KINDS = new Set(['visit', 'test', 'diagnosis', 'medication', 'procedure', 'clinical_note']);
const ROW_DATE_FIELD = /^(?:date|datetime|occurred_at|visit_date|visit_datetime|test_date|注射日期|就诊日期|检查日期|日期)$/i;

function isCurrentRecord(record: DatedRecord): boolean {
  // A visit's history-taking record belongs to this visit; a standalone past
  // event or demographic page does not inherit today's event date by default.
  return CURRENT_RECORD_KINDS.has(record.kind) || (record.kind === 'history'
    && (Object.keys(record.data).some((key) => ['chief_complaint', 'present_illness', 'present_history', '主诉', '现病史'].includes(key))
      || ['height_cm','weight_kg','room_temperature_c','room_pressure_mmHg','predicted_values_reference'].filter(key=>key in record.data).length>=2));
}

export function datePart(value: unknown): string | null {
  if (typeof value !== 'string') return null;
  const normalized=value.trim().replaceAll('/','-').replace('年','-').replace('月','-').replace('日','');
  const match = /^(\d{4})-(\d{1,2})-(\d{1,2})(?:$|[T ])/u.exec(normalized);
  if (!match) return null;
  const year = Number(match[1]), month = Number(match[2]), day = Number(match[3]);
  const parsed = new Date(0);
  parsed.setUTCFullYear(year, month - 1, day);
  parsed.setUTCHours(0, 0, 0, 0);
  return parsed.getUTCFullYear() === year && parsed.getUTCMonth() === month - 1
    && parsed.getUTCDate() === day ? `${match[1]}-${match[2]!.padStart(2,'0')}-${match[3]!.padStart(2,'0')}` : null;
}

export function effectiveDateRecord(record: DatedRecord, overrides: DateOverrides): DatedRecord {
  const change = overrides[record.record_id];
  return change?.action === 'corrected' && change.corrected_record
    ? { ...record, ...change.corrected_record } : record;
}

function eventDays(record: DatedRecord): string[] {
  return [...new Set([record.occurred_at_candidate,
    ...Object.entries(record.data).filter(([key]) => EVENT_DATE_FIELDS.has(key)).map(([, value]) => value)]
    .map(datePart).filter((day): day is string => !!day))];
}

function hasRowDates(value: unknown): boolean {
  if (Array.isArray(value)) return value.some((row) => {
    if (!row || typeof row !== 'object') return false;
    return Object.entries(row).some(([key, child]) => ROW_DATE_FIELD.test(key)
      && child !== null && child !== undefined && String(child).trim()
      && !/^(?:原表空白|空白|未见填写|未填写|未记录|未提取|无|[—_-]+)$/u.test(String(child).trim()))
      || hasRowDates(row);
  });
  if (value && typeof value === 'object') return Object.values(value).some(hasRowDates);
  return false;
}

export function suggestedPageDate(records: DatedRecord[], overrides: DateOverrides): string {
  const safe = records.filter((record) => overrides[record.record_id]?.action !== 'exclude')
    .map((record) => effectiveDateRecord(record, overrides))
    .filter((record) => isCurrentRecord(record) && !hasRowDates(record.data));
  const visits = safe.filter((record) => record.kind === 'visit');
  const visitDays = [...new Set(visits.flatMap(eventDays))];
  if (visitDays.length === 1) return visitDays[0]!;
  const allDays = [...new Set(safe.flatMap(eventDays))];
  return allDays.length === 1 ? allDays[0]! : '';
}

export function replaceRecordDay(value: unknown, day: string, time = ''): string {
  if (time) return `${day}T${time}`;
  // Keep a known time (including its precision and offset); never add midnight.
  if (typeof value === 'string' && datePart(value)) return value.trim().replaceAll('/','-').replace('年','-').replace('月','-').replace('日','')
    .replace(/^\d{4}-\d{1,2}-\d{1,2}/,day);
  return day;
}

export function pageDateTargets(records: DatedRecord[], overrides: DateOverrides, day: string, time = '') {
  const previousDay = suggestedPageDate(records, overrides);
  return records.map((source) => {
    const record = effectiveDateRecord(source, overrides), days = eventDays(record);
    const rowDates = hasRowDates(record.data);
    const excluded = overrides[source.record_id]?.action === 'exclude';
    const blocked = excluded || rowDates;
    const baseDate = record.occurred_at_candidate || (days.length === 1 ? days[0] : null);
    const samePageDay = days.length <= 1 && (!days.length || days[0] === day || days[0] === previousDay);
    const suggested = !blocked && isCurrentRecord(record) && samePageDay;
    const reason = excluded ? '已排除' : rowDates ? '按表格各行日期保留'
      : days.length > 1 ? '记录内有不同日期，请单独核对'
        : !samePageDay ? '不同日期，未默认选中'
          : !isCurrentRecord(record) ? '历史 / 通用内容，按需选择' : '';
    return { record_id: record.record_id, kind: record.kind, current: record.occurred_at_candidate || '',
      next: datePart(day) ? replaceRecordDay(baseDate, day, time) : '', blocked, suggested, reason };
  });
}

export function applyPageDate(records: DatedRecord[], overrides: DateOverrides, day: string,
  time: string, selectedIds: string[]): { overrides: DateOverrides; changed: number } {
  if (datePart(day) !== day) throw new Error('请填写有效日期（YYYY-MM-DD）');
  if (time && !/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(time)) throw new Error('时间格式为 HH:mm；原件未写可留空');
  const targets = pageDateTargets(records, overrides, day, time);
  const targetById = new Map(targets.map((target) => [target.record_id, target]));
  const selected = new Set(selectedIds);
  if (!selected.size) throw new Error('请至少选择一条记录');
  for (const id of selected) {
    const target = targetById.get(id);
    if (!target || target.blocked) throw new Error('不能修改其他页面、已排除记录或逐行日期表格');
  }
  const result: DateOverrides = JSON.parse(JSON.stringify(overrides));
  let changed = 0;
  for (const source of records) {
    if (!selected.has(source.record_id)) continue;
    const record = effectiveDateRecord(source, overrides);
    const data = JSON.parse(JSON.stringify(record.data));
    const days = eventDays(record);
    const oldDay = datePart(record.occurred_at_candidate) || (days.length === 1 ? days[0] : null);
    for (const [key, value] of Object.entries(data)) {
      if (EVENT_DATE_FIELDS.has(key) && oldDay && datePart(value) === oldDay) {
        data[key] = replaceRecordDay(value, day, time);
      }
    }
    const corrected = { kind: record.kind,
      occurred_at_candidate: targetById.get(source.record_id)!.next, data };
    if (JSON.stringify(corrected) === JSON.stringify({ kind: record.kind,
      occurred_at_candidate: record.occurred_at_candidate, data: record.data })) continue;
    result[source.record_id] = { action: 'corrected', corrected_record: corrected };
    changed++;
  }
  return { overrides: result, changed };
}
