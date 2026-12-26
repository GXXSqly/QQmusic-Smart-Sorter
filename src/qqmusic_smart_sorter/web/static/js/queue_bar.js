/** Multi-playlist batch new-song queue bar and progress ribbon controller. */

import { escapeHtml, showToast, state } from './api.js';

let queueSession = null;

export function resetPatrol() {
  queueSession = null;
  state.newSongsQueue = [];
  state.diffsByDirid = {};
  renderBatchNewQueueBar();
  renderQueueProgressRibbon();
}

function queueCurrent() {
  return queueSession && queueSession.every(item => state.playlists.some(p =>
    p.dirid === item.dirid && p.tid === item.tid && p.catalog_version === item.catalog_version));
}

export function queueTicket(dirid) {
  return queueCurrent() && state.newSongsQueue.includes(dirid) ? queueSession : null;
}

let _callbacks = {
  selectPlaylist: async () => {},
};

export function configureQueueCallbacks(cbs) {
  _callbacks = { ..._callbacks, ...cbs };
}

export function getPendingNewSongPlaylists() {
  const byDirid = new Map(state.playlists.map(p => [p.dirid, p]));
  const pending = [];
  for (const [rawDirid, diff] of Object.entries(state.diffsByDirid || {})) {
    const dirid = Number(rawDirid);
    if (!diff || !(diff.added_count > 0)) continue;
    const pl = byDirid.get(dirid);
    if (!pl || !diff.catalog_version || diff.catalog_version !== pl.catalog_version || diff.tid !== pl.tid) continue;
    pending.push({
      tid: pl.tid,
      catalog_version: pl.catalog_version,
      dirid,
      title: (pl && pl.title) || diff.title || '未命名歌单',
      added_count: diff.added_count,
    });
  }
  return pending;
}

export function renderBatchNewQueueBar() {
  const bar = document.getElementById('batchNewQueueBar');
  if (!bar) return;
  const pending = getPendingNewSongPlaylists();
  if (!pending.length) {
    bar.style.display = 'none';
    bar.innerHTML = '';
    return;
  }
  const totalNew = pending.reduce((acc, item) => acc + item.added_count, 0);
  const chipsHtml = pending.map(item => `
    <button class="queue-chip" type="button" onclick="startNewSongsQueue(${item.dirid})">
      ${escapeHtml(item.title)} <span>+${item.added_count}</span>
    </button>
  `).join('');

  bar.style.display = 'flex';
  bar.innerHTML = `
    <div class="queue-bar-head">
      <span>发现 <strong>${pending.length} 个</strong>歌单共 <strong>+${totalNew} 首</strong>新歌待插空</span>
      <button class="btn sm soft-gold" type="button" onclick="startNewSongsQueue()">
        ${pending.length > 1 ? `连续处理 (${pending.length})` : '立即处理'}
      </button>
    </div>
    <div class="queue-chip-list">${chipsHtml}</div>
  `;
}

export function renderQueueProgressRibbon() {
  const ribbon = document.getElementById('queueProgressRibbon');
  if (!ribbon) return;
  const pendingMap = new Map(getPendingNewSongPlaylists().map(p => [p.dirid, p]));
  state.newSongsQueue = state.newSongsQueue.filter(id => pendingMap.has(id));
  if (!state.newSongsQueue.length || !state.preview || !state.newSongsQueue.includes(state.currentDirid)) {
    ribbon.style.display = 'none';
    ribbon.innerHTML = '';
    return;
  }
  const pos = state.newSongsQueue.indexOf(state.currentDirid) + 1;
  const total = state.newSongsQueue.length;
  const curItem = pendingMap.get(state.currentDirid);
  const hasMore = total > 1;
  const isIncremental = state.preview.mode === 'incremental_insert';
  const isPending = Boolean(state.preview.pending);

  let statusMsg = '';
  let switchBackBtn = '';
  if (isPending) {
    statusMsg = `「<strong>${escapeHtml(curItem.title)}</strong>」上次写回待核验，请先核验云端状态后再继续下一单。`;
  } else if (isIncremental) {
    const cs = state.preview.change_summary || {};
    const oldHint = cs.old_order_preserved_vs_current
      ? '老歌相对顺序保持不变'
      : '已按所选规则/锁位调整顺序';
    statusMsg = `正在预览「<strong>${escapeHtml(curItem.title)}</strong>」（+${curItem.added_count} 首新歌 · 增量精准插空，${oldHint}）。确认写入后自动跳往下一单。`;
  } else {
    statusMsg = `正在预览「<strong>${escapeHtml(curItem.title)}</strong>」（+${curItem.added_count} 首新歌）· <strong>注意：</strong>当前已切换为「${escapeHtml(state.preview.mode_label)}」，将重排整张歌单（老歌顺序会改变）。`;
    switchBackBtn = '<button class="btn sm soft-terracotta" type="button" onclick="switchMode(\'incremental_insert\')">切回新歌插空</button>';
  }

  ribbon.style.display = 'flex';
  ribbon.innerHTML = `
    <div class="queue-ribbon-text">
      <span class="badge new-tag">新歌连处理 ${pos}/${total}</span>
      <span>${statusMsg}</span>
    </div>
    <div style="display:flex;gap:8px;flex-shrink:0;flex-wrap:wrap;">
      ${switchBackBtn}
      <button class="btn sm soft-terracotta" type="button" onclick="jumpToNextNewTrack()">定位新歌</button>
      ${hasMore ? '<button class="btn sm" type="button" onclick="skipQueueNext()">跳过 → 下一个</button>' : ''}
      <button class="btn sm" type="button" onclick="exitNewSongsQueue()">退出队列</button>
    </div>
  `;
}

export async function startNewSongsQueue(firstDirid = null) {
  const pending = getPendingNewSongPlaylists();
  if (!pending.length) {
    showToast('当前没有待归位的新歌歌单。');
    return;
  }
  queueSession = pending;
  const ids = pending.map(p => p.dirid);
  if (firstDirid !== null && ids.includes(firstDirid)) {
    state.newSongsQueue = [firstDirid, ...ids.filter(id => id !== firstDirid)];
  } else {
    state.newSongsQueue = ids;
  }
  await _callbacks.selectPlaylist(state.newSongsQueue[0]);
}

export async function skipQueueNext() {
  if (!queueCurrent() || state.newSongsQueue.length <= 1) {
    exitNewSongsQueue();
    return;
  }
  const idx = state.newSongsQueue.indexOf(state.currentDirid);
  const nextIdx = idx >= 0 ? (idx + 1) % state.newSongsQueue.length : 0;
  await _callbacks.selectPlaylist(state.newSongsQueue[nextIdx]);
}

export function exitNewSongsQueue() {
  queueSession = null;
  state.newSongsQueue = [];
  renderQueueProgressRibbon();
}

export async function onPlaylistApplied(dirid, title, ticket) {
  if (!ticket || queueSession !== ticket || !queueCurrent() || state.currentDirid !== dirid
      || state.preview?.dirid !== dirid || state.preview.pending) return;
  state.newSongsQueue = state.newSongsQueue.filter(id => id !== dirid);
  renderBatchNewQueueBar();
  renderQueueProgressRibbon();


  const pendingMap = new Map(getPendingNewSongPlaylists().map(p => [p.dirid, p]));
  state.newSongsQueue = state.newSongsQueue.filter(id => pendingMap.has(id));
  if (state.newSongsQueue.length > 0) {
    const nextId = state.newSongsQueue[0];
    const nextItem = pendingMap.get(nextId);
    showToast(`「${title}」已同步！正在为你打开下一个新歌歌单「${nextItem ? nextItem.title : ''}」...`);
    await _callbacks.selectPlaylist(nextId);
  } else {
    showToast('🎉 队列中所有新歌歌单已全部插空归位并同步完成！');
  }
}
