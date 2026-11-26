// Fixed visual schema of the Allergovit source form, not inferred OCR headers.
export const ALLERGOVIT_COLUMNS = [
  '注射序号', '注射周期', '注射日期', '抗组胺用药',
  '上次红晕cm', '上次瘙痒部位', '上次风团cm', '上次肿胀cm', '上次硬结cm', '上次其他', '上次全身反应',
  '近3天症状', 'PEF注射前', '未调整瓶号', '未调整容量ml', '调整后瓶号', '调整后容量ml', '医生签名',
  '注射左', '注射右', '开始时间', '结束时间', '护士签名', 'PEF注射后',
  '注射后红晕cm', '注射后瘙痒部位', '注射后风团cm', '注射后肿胀cm', '注射后其他', '注射后全身反应',
  '下次注射日期', '备注',
];

export function isAllergovit(kind: string, data: Record<string, any>, _quote = '') {
  const title = String(data.table_title || data.form_title || '');
  return kind === 'immunotherapy' && /阿罗格.*(?:免疫)?治疗单|allergovit.*(?:form|sheet)/i.test(title)
    && allergovitRows(data).some(row => Object.entries(row).some(([key, value]) => key !== '注射序号' && value !== '' && value !== null && value !== undefined));
}

export function allergovitRows(data: Record<string, any>): Record<string, any>[] {
  // Only the audited fixed-width CSV contract is safe to map automatically.
  // Flat OCR fragments and incomplete legacy row schemas have no reliable columns.
  const columns = data.table_columns;
  if (!Array.isArray(columns) || columns.length !== 32
      || !ALLERGOVIT_COLUMNS.every((key) => columns.includes(key)) || !Array.isArray(data.rows)) return [];
  return data.rows.map((row: any) => ({ ...row }));
}

export function allergovitDraft(data: Record<string, any>) {
  const rows = allergovitRows(data);
  const draft = JSON.parse(JSON.stringify(data));
  // Never replace legacy values with a blank canonical form.
  if (!rows.length) return draft;
  draft.table_columns = [...ALLERGOVIT_COLUMNS];
  draft.rows = rows;
  // Preserve auxiliary/legacy fields too. Rendering uses stable field keys and
  // editable display labels, so changing a header cannot erase existing values.
  return draft;
}

export function updateAllergovitCell(data: Record<string, any>, index: number, key: string, value: string) {
  if (!Number.isInteger(index) || index < 0 || !ALLERGOVIT_COLUMNS.includes(key)) throw new Error('Invalid form cell');
  const next = JSON.parse(JSON.stringify(data));
  const rows = allergovitRows(next);
  while (rows.length <= index) rows.push({ 注射序号: String(rows.length + 1) });
  rows[index]![key] = value || '原表空白';
  next.rows = rows;
  return next;
}
