// Run the real browser modules with entirely local stubs for DOM and requests.
import assert from 'node:assert/strict';

globalThis.window = {};
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, { style: {}, disabled: false });
  return elements.get(id);
}
globalThis.document = { getElementById: element };
const { state, closeModal, previewTopCount } = await import('../src/qqmusic_smart_sorter/web/static/js/api.js');
const { openApplyModal, confirmDismissRecover, executeApply, configureModalCallbacks } = await import('../src/qqmusic_smart_sorter/web/static/js/modals.js');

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

// First-time top count expires before the automatic refresh, including subsequent patrols.
select(1);
state.currentMode = 'incremental_insert';
state.newTopCount = 1;
Object.assign(state.preview, {
  pending: false, has_baseline: false, score_before: 0, score_after: 0,
  min_seam_before: 0, min_seam_after: 0, ordered_indices: [0, 1],
});
assert.equal(previewTopCount(), 1);
const counts = [];
configureModalCallbacks({
  reloadCurrentPlaylist: async () => { counts.push(previewTopCount()); state.preview.has_baseline = true; },
  loadPlaylists: async () => { counts.push(previewTopCount()); },
});
await openApplyModal();
const apply = executeApply();
resolve({ ok: true, message: 'test' });
await apply;
clearTimeout(element('toast')._t);
assert.deepEqual(counts, [0, 0]);
state.newTopCount = 2;
assert.equal(previewTopCount(), 0);
state.preview.baseline_ambiguous = true;
assert.equal(previewTopCount(), 2);

// A canceled undo preserves the ordinary preview. A pending undo adopts its operation ID.
const { undoSnapshot, confirmUndoSnapshot, cancelUndoPreview } = await import('../src/qqmusic_smart_sorter/web/static/js/modals.js');
select(1);
state.preview.pending = false;
element('undoPreviewContainer').scrollIntoView = () => {};
element('snapshotsModal').style.display = 'flex';
for (const cancel of [true, false]) {
  const prepare = undoSnapshot('sample');
  resolve({operation_id: 'undo-op', playlist_title: 'sample', titles: []});
  await prepare;
  if (cancel) {
    cancelUndoPreview();
    assert.equal(state.preview.operation_id, 'preview');
  } else {
    const submit = confirmUndoSnapshot();
    resolve({ok: false, status: 'pending', dirid: 1, message: 'pending'});
    await submit;
    clearTimeout(element('toast')._t);
    const verify = openApplyModal();
    assert.equal(requests.at(-1).body.preview_id, 'undo-op');
    resolve(conflict);
    await verify;
    closeModal('recoverModal');
  }
}
