import type { EncounterDiagnosisRowDto } from '#/api/doctor-station/diagnosis.types';

export const verificationOptions = [
  { value: 1, label: '未确认' },
  { value: 2, label: '疑似' },
  { value: 3, label: '鉴别诊断' },
  { value: 4, label: '已确认' },
  { value: 5, label: '已反驳' },
  { value: 6, label: '录入错误' },
];

function sameRow(a: EncounterDiagnosisRowDto, b: EncounterDiagnosisRowDto) {
  return a.encounterDiagnosisId && b.encounterDiagnosisId
    ? a.encounterDiagnosisId === b.encounterDiagnosisId
    : Boolean(a.conditionDefinitionId && a.conditionDefinitionId === b.conditionDefinitionId);
}

export function withVerificationStatus(
  rows: EncounterDiagnosisRowDto[],
  target: EncounterDiagnosisRowDto,
  code: number,
) {
  if (!Number.isInteger(code) || code < 1 || code > 6) throw new Error('请选择原生1至6诊断验证态');
  if (!rows.some((row) => sameRow(row, target)))
    throw new Error('诊断列表已变化，请重新读取后选择');
  return rows.map((row) =>
    sameRow(row, target)
      ? {
          ...row,
          verificationStatusEnum: code,
          verificationStatusEnumText: verificationOptions.find((x) => x.value === code)!.label,
        }
      : { ...row },
  );
}

export function verificationReadbackMatches(
  rows: EncounterDiagnosisRowDto[],
  target: EncounterDiagnosisRowDto,
  code: number,
) {
  return rows.some((row) => sameRow(row, target) && row.verificationStatusEnum === code);
}
