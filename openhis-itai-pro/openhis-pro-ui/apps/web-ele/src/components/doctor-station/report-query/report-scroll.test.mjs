import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const source = readFileSync(new URL('./index.vue', import.meta.url), 'utf8');
const template = source.split('<template>')[1].split('<style')[0];

test('report content owns a bounded inner scroll region despite the station overflow-hidden frame', () => {
  assert.match(template, /class="doctor-report-query[^"\n]*flex[^"\n]*h-full[^"\n]*min-h-0[^"\n]*overflow-hidden/);
  assert.match(template, /class="doctor-report-scroll[^"\n]*min-h-0[^"\n]*min-w-0[^"\n]*flex-1[^"\n]*overflow-auto"/);
});

test('empty state, simulation report and external reports all live inside the same scroll region', () => {
  const scrollStart = template.indexOf('class="doctor-report-scroll');
  assert.ok(scrollStart >= 0);
  for (const content of ['<ElEmpty', '<SimulationResultsPanel', '外部 LIS/PACS 报告', '<ElTable v-loading']) {
    assert.ok(template.indexOf(content) > scrollStart, `${content} must be inside the scroll region`);
  }
  assert.match(template, /<\/ElTable>\s*<\/template>\s*<\/div>\s*<\/div>/);
});

test('the report region is keyboard-scrollable and reserves room for a draggable scrollbar', () => {
  assert.match(template, /role="region"/);
  assert.match(template, /aria-label="检查报告内容"/);
  assert.match(template, /tabindex="0"/);
  assert.match(source, /\.doctor-report-scroll\s*\{[^}]*scrollbar-gutter:\s*stable;/);
});
