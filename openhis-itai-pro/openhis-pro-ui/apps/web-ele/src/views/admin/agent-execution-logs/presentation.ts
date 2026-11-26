export const taskStatusOptions = [
  { label: '结果待核对', value: 'needs_review' },
  { label: '执行受阻', value: 'blocked' },
  { label: '已执行，待业务核对', value: 'executed' },
  { label: '已执行部分步骤', value: 'partial' },
  { label: '已完诊，待完整核对', value: 'finished' },
  { label: '已完成并回查', value: 'completed' },
  { label: '尚未执行', value: 'ready' },
  { label: '待范围授权', value: 'pending' },
  { label: '已撤权', value: 'revoked' },
];

export function logTone(state: string): 'success' | 'danger' | 'warning' | 'info' {
  if (['DONE', 'RECONCILED_DONE', 'SUCCESS', 'completed'].includes(state)) return 'success';
  if (['UNKNOWN', 'IN_FLIGHT', 'RUNNING', 'INTERRUPTED', 'needs_review', 'finished', 'executed'].includes(state)) return 'warning';
  if (['REJECTED', 'FAILED', 'revoked', 'blocked'].includes(state)) return 'danger';
  return 'info';
}

export function reversalReadiness(
  plan: { allowed: boolean; guard?: string; confirm_name: string; conflicts: string[] } | null,
  action: 'delete' | 'restore', confirmation: string, reason: string, busy: boolean,
): { canSubmit: boolean; hint: string } {
  if (busy) return { canSubmit: false, hint: '正在核验或执行，请等待结果。' };
  if (!plan) return { canSubmit: false, hint: '尚未取得核验结果，请重新核验。' };
  if (!plan.allowed) return { canSubmit: false, hint: `有 ${plan.conflicts.length} 项阻塞，请按上方原因逐项处理；当前没有执行变更。` };
  if (!plan.guard) return { canSubmit: false, hint: '缺少有效预览，请重新核验。' };
  if (action === 'delete' && reason.trim().length < 2) return { canSubmit: false, hint: '请填写至少两个字的撤销原因。' };
  if (confirmation !== plan.confirm_name) return { canSubmit: false, hint: '请输入与上方完全一致的任务名称。' };
  return { canSubmit: true, hint: '填写条件已满足；点击确认后，系统仍会核对预览及当前业务状态。' };
}
