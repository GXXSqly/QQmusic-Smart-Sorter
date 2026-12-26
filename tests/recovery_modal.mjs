// Run the real browser modules with entirely local stubs for DOM and requests.
import assert from 'node:assert/strict';

globalThis.window = {};
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, { style: {}, disabled: false });
  return elements.get(id);
}
globalThis.document = { getElementById: element };
const { state, closeModal } = await import('../src/qqmusic_smart_sorter/web/static/js/api.js');
const { openApplyModal, confirmDismissRecover } = await import('../src/qqmusic_smart_sorter/web/static/js/modals.js');

let resolve;
const requests = [];
globalThis.fetch = (url, opts) => {
  requests.push({ url, body: JSON.parse(opts.body) });
  return new Promise(done => { resolve = data => done({ ok: true, json: async () => data }); });
};
const conflict = {
  ok: false, can_dismiss: true, operation_id: 'op', conflict_token: 'token',
  cloud_diff: {
    playlist_title: '<A>', live_count: 3, added_count: 0, removed_count: 0,
    changed_positions: [{ position: 2, title: 'middle', previous: 'first', next: 'last' }],
  },
};
function select(dirid) {
  state.preview = { dirid, pending: true, operation_id: 'preview' };
  state.currentDirid = dirid;
  element('applyBtn').disabled = false;
}
state.status = { auth: { musicid: 1 } };
for (const invalidate of [
  () => select(2),
  () => select(1),
  () => { state.status.auth.musicid++; },
  () => closeModal('recoverModal'),
]) {
  select(1);
  const pending = openApplyModal();
  invalidate();
  resolve(conflict);
  await pending;
  assert.notEqual(element('recoverModal').style.display, 'flex');
  await confirmDismissRecover();
  assert.equal(state.recovery, null);
}
assert.equal(requests.length, 4);
select(1);
const check = openApplyModal();
resolve(conflict);
await check;
assert.equal(element('recoverModal').style.display, 'flex');
assert.match(element('recoverSummary').innerHTML, /&lt;A&gt;.*first → middle → last/s);
assert.equal(requests.at(-1).body.preview_id, 'preview');
closeModal('recoverModal');
await confirmDismissRecover();
assert.equal(requests.length, 5);
