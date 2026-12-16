// Run with node --test tests/provider_settings.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

test('provider drafts stay separate and expire when Settings closes', async () => {
  const source = fs.readFileSync(require.resolve('../foo_ai/gui/static/app.js'), 'utf8');
  const local = {
    name: 'local', base_url: 'http://localhost', model: 'original', context_window: 100,
    chat_template_kwargs: { reasoning_effort: 'max', thinking: true },
  };
  const cloud = { name: 'cloud', base_url: 'https://example.org', model: 'remote', context_window: 200 };
  const ui = {
    URLSearchParams, settingsProviderState: null, settingsProviderRequest: 0,
    settingsProviderLoading: false, providerDrafts: new Map(),
    fillProviderOptions(select, name) { select.value = name; },
    setBusy() {}, toast: assert.fail,
    async fetchJson() {
      return { ok: true, provider: ui.settingsProvider.value === 'local' ? local : cloud };
    },
  };
  for (const field of ['Provider', 'BaseUrl', 'Model', 'Window', 'Key', 'KeyClear',
    'Reasoning', 'Effort', 'ThinkingParam', 'Layer']) {
    ui['settings' + field] = {};
  }
  // Exercise the page's handlers without starting the server or polling loop.
  vm.runInNewContext(source.slice(source.indexOf('function reasoningBlock('),
    source.indexOf('function notifyChanged(')), ui);
  async function select(name) {
    ui.settingsProvider.value = name;
    await ui.loadSettingsProvider(name);
  }
  ui.fillProviderFields(local);
  ui.settingsModel.value = 'edited';
  ui.settingsKey.value = 'draft-key';
  ui.settingsThinkingParam.checked = false;
  await select('cloud');
  assert.equal(ui.settingsKey.value, '');
  assert.equal(ui.settingsModel.value, 'remote');
  ui.settingsKeyClear.checked = true;
  await select('local');
  assert.equal(ui.settingsModel.value, 'edited');
  assert.equal(ui.settingsKey.value, 'draft-key');
  assert.equal(ui.settingsThinkingParam.checked, false);
  assert.equal(ui.settingsKeyClear.checked, false);
  await select('cloud');
  assert.equal(ui.settingsKeyClear.checked, true);
  ui.hideSettings();
  assert.equal(ui.providerDrafts.size, 0);
  await select('local');
  assert.equal(ui.settingsModel.value, 'original');
  assert.equal(ui.settingsKey.value, '');
});
