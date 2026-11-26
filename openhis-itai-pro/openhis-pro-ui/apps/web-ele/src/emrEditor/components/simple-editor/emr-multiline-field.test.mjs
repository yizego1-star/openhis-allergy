import assert from 'node:assert/strict';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';

import vue from '@vitejs/plugin-vue';
import { chromium } from 'playwright';
import { createServer } from 'vite';

const fixturePath = '/__emr_multiline_field_test__';
const fixtureModule = fixturePath + '.ts';
const root = fileURLToPath(new URL('../../../../', import.meta.url));
const fixtureFile = join(root, fixtureModule.slice(1));
const followup = '下次复诊核对睡前症状记录。';
const label = '复诊安排与宣教';

test('multiline document field is visibly editable and keeps its value after reopening', { timeout: 45_000 }, async (t) => {
  const cacheDir = await mkdtemp(join(tmpdir(), 'openhis-emr-component-'));
  t.after(() => rm(cacheDir, { recursive: true, force: true }));
  const server = await createServer({
    cacheDir,
    configFile: false,
    root,
    css: { postcss: { plugins: [] } },
    optimizeDeps: { noDiscovery: true, include: ['vue', '@tiptap/starter-kit', '@tiptap/vue-3'] },
    server: { host: '127.0.0.1', port: 0, hmr: false, watch: null },
    plugins: [vue(), {
      name: 'emr-multiline-fixture',
      resolveId(id) {
        if (id === fixtureModule) return fixtureFile;
      },
      load(id) {
        if (id !== fixtureFile) return;
        return `
          import StarterKit from '@tiptap/starter-kit';
          import { Editor, EditorContent } from '@tiptap/vue-3';
          import { createApp, h } from 'vue';
          import { EmrDataElement } from '/src/emrEditor/components/simple-editor/extensions/emr-data-element.ts';
          const editor = new Editor({
            extensions: [StarterKit, EmrDataElement],
            content: { type: 'doc', content: [{
              type: 'paragraph', content: [
                { type: 'text', text: '${label}：' },
                { type: 'emrDataElement', attrs: {
                  slotId: 'allergy-revisit-4', labelSnapshot: '${label}',
                  placeholder: '填写复诊日期、观察指标及后续安排',
                  widgetOverride: 'multiline', editable: true,
                }},
              ],
            }] },
          });
          createApp({
            render: () => h('main', [
              h(EditorContent, { editor }),
              h('button', { onClick: () => {
                window.savedDocument = editor.getJSON();
                editor.commands.setContent(window.savedDocument);
              } }, '保存后重新打开'),
            ]),
          }).mount('#app');
        `;
      },
      configureServer(vite) {
        vite.middlewares.use((request, response, next) => {
          if (request.url !== fixturePath) return next();
          response.setHeader('Content-Type', 'text/html; charset=utf-8');
          response.end(`<!doctype html><div id="app"></div><script type="module" src="${fixtureModule}"></script>`);
        });
      },
    }],
  });
  let browser;
  try {
    await server.listen();
    browser = await chromium.launch({ channel: 'chrome', headless: true, timeout: 12_000 });
    const page = await browser.newPage();
    await page.goto(`http://127.0.0.1:${server.httpServer.address().port}${fixturePath}`);
    const field = page.getByRole('textbox', { name: label, exact: true });
    await field.waitFor({ timeout: 20_000 });
    const border = await field.evaluate((element) => getComputedStyle(element).borderTopWidth);
    assert.ok(Number.parseFloat(border) >= 1, 'the editable control has a visible border');

    await field.click();
    await page.keyboard.insertText(followup);
    await page.getByRole('button', { name: '保存后重新打开' }).click();
    assert.equal(await field.inputValue(), followup);
    const saved = await page.evaluate(() => window.savedDocument.content[0].content);
    assert.equal(saved.length, 2);
    assert.equal(saved[0].text, label + '：');
    assert.equal(saved[1].attrs.slotId, 'allergy-revisit-4');
    assert.equal(saved[1].attrs.value, followup);
  } finally {
    await browser?.close();
    await server.close();
  }
});
