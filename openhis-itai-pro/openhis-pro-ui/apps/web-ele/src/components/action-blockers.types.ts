export interface ActionBlocker {
  code: string;
  title: string;
  reason: string;
  next_step: string;
  detail: string;
}

export function blockerItems(items?: ActionBlocker[], messages: string[] = []): ActionBlocker[] {
  return items ?? messages.map((detail) => ({
    code: 'REVIEW_REQUIRED', title: '需要核对后再执行', reason: detail,
    next_step: '先按原始原因处理，再重新预览；不会自动删除或恢复记录。', detail,
  }));
}
