// Drive the actual page and queue handlers. Python replays B's requests against
// the non-demo routes, so a stale choice would hit the simulated SDK.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const {engine, target} = JSON.parse(readFileSync(0, 'utf8'));
const first = {dirid: 53, tid: 100, catalog_version: 'first', title: 'A'};
const playlists = [first, target];
const settings = {ai_provider: engine.default_provider, config_version: 'unchanged'};
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    style: {}, classList: {toggle() {}}, addEventListener() {}, setAttribute() {},
  });
  return elements.get(id);
}
globalThis.document = {getElementById: element, querySelectorAll: () => [], addEventListener() {}};
globalThis.window = {location: {}, addEventListener() {}};
globalThis.WebSocket = class { addEventListener() {} };
globalThis.MutationObserver = class {};

const loads = [];
let saved = false;
globalThis.fetch = async (url, opts) => {
  const response = data => ({ok: true, json: async () => data});
  if (url === '/api/status') return response(engine);
  if (url === '/api/playlists') return response({playlists, engine});
  if (url === '/api/auth/logout' || url === '/api/auth/qr/start') return response({});
  if (url === '/api/settings') {
    if (opts.method !== 'PUT') return response(settings);
    saved = true;
    return response({settings});
  }
  const dirid = Number(url.split('/')[3]);
  const body = JSON.parse(opts.body);
  loads.push({dirid, body});
  return response({
    dirid, provider_key: body.provider || engine.default_provider, mode: 'smooth_flow',
    tracks: [], count: 0, score_before: 0, score_after: 0, min_seam_before: 0, min_seam_after: 0,
  });
};

const {state, api} = await import('../src/qqmusic_smart_sorter/web/static/js/api.js');
const queue = await import('../src/qqmusic_smart_sorter/web/static/js/queue_bar.js');
await import('../src/qqmusic_smart_sorter/web/static/js/app.js');
await new Promise(resolve => setImmediate(resolve));
const selector = element('providerSelect');
const external = 'openai_compatible';
async function choose() {
  selector.value = external;
  assert.equal(await window.changePlaylistProvider(external), true, element('toast').textContent);
  assert.equal(loads.at(-1).body.provider, external);
}

const results = {};
function capture(name) {
  const {dirid, body} = loads.at(-1);
  assert.equal(dirid, target.dirid);
  results[name] = {body, selector: selector.value, note: element('providerNote').textContent};
}
for (const path of ['manual', 'skip', 'next']) {
  state.diffsByDirid = Object.fromEntries(playlists.map(p => [p.dirid, {...p, added_count: 1}]));
  await queue.startNewSongsQueue(first.dirid);
  await choose();
  assert.equal(await window.reloadCurrentPlaylist(), true);
  assert.equal(loads.at(-1).body.provider, external);
  if (path === 'manual') await window.selectPlaylist(target.dirid);
  if (path === 'skip') await queue.skipQueueNext();
  if (path === 'next') await queue.onPlaylistApplied(first.dirid, first.title, queue.queueTicket(first.dirid));
  capture(path);
  queue.exitNewSongsQueue();
}
await choose();
await window.openSettingsModal();
const beforeSave = loads.length;
await window.saveSettings();
assert.ok(saved && loads.length > beforeSave);
capture('sameSettings');
await choose();
capture('explicit');

// A reused folder or refreshed catalog must also fail closed in the HTTP helper.
const stale = [];
for (const change of [{tid: 999}, {catalog_version: 'replacement'}]) {
  state.playlists = [target];
  await choose();
  state.playlists = [{...target, ...change}];
  await api('/api/playlists/' + target.dirid + '/load', {method: 'POST', body: '{}'});
  stale.push(loads.at(-1).body);
}
state.playlists = playlists;
await choose();
globalThis.confirm = () => true;
await window.logoutAccount();
assert.equal(state.currentDirid, null);
assert.equal(state.providerChoice, null);
assert.equal(selector.value, engine.default_provider);
clearTimeout(element('toast')._t);
console.log(JSON.stringify({results, stale}));
