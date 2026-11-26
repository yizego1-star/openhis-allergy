/** Read-only text preview of native EMR nodes, including data-element values. */
export function nativeDocumentText(value: unknown): string {
  if (typeof value === 'string') {
    try { return nativeDocumentText(JSON.parse(value)); } catch { return value; }
  }
  if (Array.isArray(value)) return value.map(nativeDocumentText).join('\n');
  if (!value || typeof value !== 'object') return '';
  const node = value as Record<string, any>;
  if (typeof node.text === 'string') return node.text;
  if (node.attrs && node.attrs.value != null) {
    const raw = String(node.attrs.value);
    let options: any[] = [];
    try { options = JSON.parse(node.attrs.optionsJson || '[]'); } catch { /* Raw value is retained. */ }
    return Array.isArray(options) ? String(options.find(option => String(option.value) === raw)?.label ?? raw) : raw;
  }
  return node.content ? nativeDocumentText(node.content) : '';
}
