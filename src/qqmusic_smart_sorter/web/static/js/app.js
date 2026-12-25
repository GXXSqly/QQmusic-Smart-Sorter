/** Main Studio frontend orchestrator (ES Module, zero-build). */

import {
  DISC_SVG,
  api,
  closeModal,
  coverThumbHtml,
  escapeHtml,
  showToast,
  state,
  versionPillHtml,
} from './api.js';
import {
  backfillMissingEmbeddings,
  backfillMissingVersions,
  debouncedLoadCache,
  deleteCachedSong,
  loadCacheLibrary,
  setCacheScope,
  setCacheVersionFilter,
  updateCacheIndicators,
} from './cache_view.js';
import { hidePointTip, renderCurveSvg, setChartMode, showPointTip } from './charts.js';
import { startLifecycleHeartbeat } from './lifecycle.js';
import {
  cancelUndoPreview,
  confirmDismissRecover,
  confirmUndoSnapshot,
  configureModalCallbacks,
  executeApply,
  openApplyModal,
  openCompareModal,
  openProofModal,
  openSnapshotsModal,
  undoSnapshot,
} from './modals.js';
import {
  closeAuthModal,
  logoutAccount,
  openAuthModal,
  renderAuthPill,
  setAuthChangedHandler,
  startQrLogin,
} from './qr_auth.js';
import {
  onSettingsProviderChange,
  openSettingsModal,
  renderAiPill,
  saveSettings,
  setSettingsSavedHandler,
  testAiSettings,
} from './settings.js';

function renderMosaic(covers) {
  const box = document.getElementById('mosaicBox');
  if (!covers || !covers.length) {
    box.className = 'mosaic-box single';
    box.innerHTML = `<div style="width:100%;height:100%;display:flex;align-items:center;justify-content:center;color:var(--muted-2);">${DISC_SVG}</div>`;
    return;
  }
  if (covers.length < 4) {
    box.className = 'mosaic-box single';
    box.innerHTML = `<img src="${escapeHtml(covers[0])}" referrerpolicy="no-referrer" alt=""/>`;
    return;
  }
  box.className = 'mosaic-box';
  box.innerHTML = covers.slice(0, 4).map(u => `<img src="${escapeHtml(u)}" referrerpolicy="no-referrer" alt=""/>`).join('');
}

function switchWorkspaceTab(tab) {
  state.activeTab = tab;
  document.getElementById('tabPlaylists').classList.toggle('active', tab === 'playlists');
  document.getElementById('tabCache').classList.toggle('active', tab === 'cache');

  if (tab === 'cache') {
    document.getElementById('emptyState').style.display = 'none';
    document.getElementById('editorView').style.display = 'none';
    document.getElementById('cacheView').style.display = 'flex';
    loadCacheLibrary();
  } else {
    document.getElementById('cacheView').style.display = 'none';
    if (state.preview) {
      document.getElementById('emptyState').style.display = 'none';
      document.getElementById('editorView').style.display = 'flex';
    } else {
      document.getElementById('emptyState').style.display = 'block';
      document.getElementById('editorView').style.display = 'none';
    }
  }
}

async function handleSystemWake() {
  try {
    const st = await api('/api/status');
    state.status = st;
    renderAuthPill(st.auth);
    renderAiPill(st);
    updateCacheIndicators(st.cache_stats);
  } catch (_) {
    // Silent recovery; next user action will retry seamlessly
  }
}

async function init() {
  startLifecycleHeartbeat({ onWake: handleSystemWake });
  try {
    state.status = await api('/api/status');
    document.getElementById('versionTag').textContent = 'v' + state.status.version;
    const demoBanner = document.getElementById('demoSandboxBanner');
    if (demoBanner) {
      demoBanner.style.display = state.status.demo_mode ? 'flex' : 'none';
    }
    renderAuthPill(state.status.auth);
    renderAiPill(state.status);
    updateCacheIndicators(state.status.cache_stats);
    document.getElementById('providerSelect').value = state.status.default_provider;
    await loadPlaylists();
    if (state.status.demo_mode) {
      const targetDirid = state.status.demo_default_dirid
        || (state.playlists[0] ? state.playlists[0].dirid : null);
      if (targetDirid !== null) {
        await selectPlaylist(targetDirid);
      }
    }
  } catch (err) {
    showToast(err.message, true);
  }
}

let catalogVersion = 0;
async function loadPlaylists({ forceCloud = false } = {}) {
  const version = ++catalogVersion;
  try {
    const url = forceCloud ? '/api/playlists?force_cloud=true' : '/api/playlists';
    const data = await api(url);
    if (version !== catalogVersion) return;
    state.playlists = data.playlists || [];
    document.getElementById('tabPlCount').textContent = String(state.playlists.length);
    updateCacheIndicators(data.cache_stats);
    renderPlaylists();
  } catch (err) {
    if (err.status === 401) {
      document.getElementById('playlistList').innerHTML = `
        <div style="padding:18px;text-align:center;display:flex;flex-direction:column;gap:10px;align-items:center;">
          <div style="color:var(--muted);font-size:13px;line-height:1.6;">尚未登录 QQ 音乐，扫码后即可自动读取你的全部自建歌单。</div>
          <button class="btn sm soft-emerald" onclick="openAuthModal({ autoStartQr: true })">立即扫码登录</button>
        </div>`;
      return;
    }
    document.getElementById('playlistList').innerHTML =
      `<div style="padding:14px;color:var(--rose);font-size:12.5px;">${escapeHtml(err.message)}</div>`;
  }
}

function getPendingNewSongPlaylists() {
  const byDirid = new Map(state.playlists.map(p => [p.dirid, p]));
  const pending = [];
  for (const [rawDirid, diff] of Object.entries(state.diffsByDirid || {})) {
    const dirid = Number(rawDirid);
    if (!diff || !(diff.added_count > 0)) continue;
    const pl = byDirid.get(dirid);
    pending.push({
      dirid,
      title: (pl && pl.title) || diff.title || '未命名歌单',
      added_count: diff.added_count,
    });
  }
  return pending;
}

function renderBatchNewQueueBar() {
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

function renderQueueProgressRibbon() {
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
  ribbon.style.display = 'flex';
  ribbon.innerHTML = `
    <div class="queue-ribbon-text">
      <span class="badge new-tag">新歌连处理 ${pos}/${total}</span>
      <span>正在预览「<strong>${escapeHtml(curItem.title)}</strong>」，新增 ${curItem.added_count} 首，当前模式为 ${escapeHtml(state.preview.mode_label)}。确认同步后将自动跳往下一个待处理歌单。</span>
    </div>
    <div style="display:flex;gap:8px;flex-shrink:0;">
      ${hasMore ? '<button class="btn sm" type="button" onclick="skipQueueNext()">跳过 → 下一个</button>' : ''}
      <button class="btn sm" type="button" onclick="exitNewSongsQueue()">退出队列</button>
    </div>
  `;
}

async function startNewSongsQueue(firstDirid = null) {
  const pending = getPendingNewSongPlaylists();
  if (!pending.length) {
    showToast('当前没有待归位的新歌歌单。');
    return;
  }
  const ids = pending.map(p => p.dirid);
  if (firstDirid !== null && ids.includes(firstDirid)) {
    state.newSongsQueue = [firstDirid, ...ids.filter(id => id !== firstDirid)];
  } else {
    state.newSongsQueue = ids;
  }
  await selectPlaylist(state.newSongsQueue[0]);
}

async function skipQueueNext() {
  if (state.newSongsQueue.length <= 1) {
    exitNewSongsQueue();
    return;
  }
  const idx = state.newSongsQueue.indexOf(state.currentDirid);
  const nextIdx = idx >= 0 ? (idx + 1) % state.newSongsQueue.length : 0;
  await selectPlaylist(state.newSongsQueue[nextIdx]);
}

function exitNewSongsQueue() {
  state.newSongsQueue = [];
  renderQueueProgressRibbon();
}

async function onPlaylistApplied(dirid, title) {
  const wasQueued = state.newSongsQueue.includes(dirid);
  state.newSongsQueue = state.newSongsQueue.filter(id => id !== dirid);
  renderBatchNewQueueBar();
  renderQueueProgressRibbon();
  if (!wasQueued) return;

  const pendingMap = new Map(getPendingNewSongPlaylists().map(p => [p.dirid, p]));
  state.newSongsQueue = state.newSongsQueue.filter(id => pendingMap.has(id));
  if (state.newSongsQueue.length > 0) {
    const nextId = state.newSongsQueue[0];
    const nextItem = pendingMap.get(nextId);
    showToast(`「${title}」已同步！正在为你打开下一个新歌歌单「${nextItem ? nextItem.title : ''}」...`);
    await selectPlaylist(nextId);
  } else {
    showToast('🎉 队列中所有新歌歌单已全部插空归位并同步完成！');
  }
}

function renderPlaylists() {
  renderBatchNewQueueBar();
  const q = (document.getElementById('plSearch').value || '').trim().toLowerCase();
  const list = document.getElementById('playlistList');
  const filtered = state.playlists.filter(p => !q || p.title.toLowerCase().includes(q));
  if (!filtered.length) {
    const emptyMsg = !q && !state.playlists.length ? '当前账号暂无自建歌单' : '未匹配到歌单';
    list.innerHTML = `<div style="padding:16px;color:var(--muted);font-size:12.5px;">${emptyMsg}</div>`;
    return;
  }
  list.innerHTML = filtered.map(p => {
    const active = p.dirid === state.currentDirid && state.activeTab === 'playlists' ? ' active' : '';
    const diff = state.diffsByDirid[p.dirid];
    let badgeHtml = `<span class="badge">${p.songnum} 首</span>`;
    if (diff && diff.added_count > 0) {
      badgeHtml = `<span class="badge diff">+${diff.added_count} 新歌</span>`;
    } else if (p.tracked) {
      badgeHtml = `<span class="badge tracked">${p.songnum} 首</span>`;
    }
    const subTag = p.is_favorites
      ? `<div class="pl-tag-line fav-tag">♥ 红心收藏${p.tracked ? ' · 已智能整理' : ''}</div>`
      : (p.tracked ? '<div class="pl-tag-line">已智能整理</div>' : '');
    return `
      <div class="pl-item${active}" onclick="selectPlaylist(${p.dirid})">
        <div style="min-width:0;">
          <div class="pl-title">${escapeHtml(p.title)}</div>
          ${subTag}
        </div>
        ${badgeHtml}
      </div>`;
  }).join('');
}

async function runDiffPatrol({ fromLogin = false } = {}) {
  const version = ++catalogVersion;
  const btn = document.getElementById('diffBtn');
  btn.disabled = true;
  btn.textContent = fromLogin ? '登录成功，正在同步新账号歌单...' : '正在同步云端并检查新歌...';
  try {
    const data = await api('/api/diff', {
      method: 'POST',
      body: JSON.stringify({ active_dirid: state.currentDirid }),
    });
    if (version !== catalogVersion) return;
    if (Array.isArray(data.playlists)) {
      state.playlists = data.playlists;
      document.getElementById('tabPlCount').textContent = String(state.playlists.length);
    }
    state.diffsByDirid = {};
    let changedCount = 0;
    for (const d of (data.diffs || [])) {
      state.diffsByDirid[d.dirid] = d;
      if (d.added_count > 0 || d.removed_count > 0 || d.order_drifted) changedCount++;
    }
    renderPlaylists();

    const curDiff = state.currentDirid !== null ? state.diffsByDirid[state.currentDirid] : null;
    const shouldReloadActive = Boolean(data.active_changed) || Boolean(
      curDiff && (curDiff.added_count > 0 || curDiff.removed_count > 0 || curDiff.order_drifted)
    );
    if (shouldReloadActive && state.currentDirid !== null) {
      await reloadCurrentPlaylist(false);
    }

    const skipHint = (data.skipped_count || 0) > 0
      ? `（指纹跳过 ${data.skipped_count} 个未改动歌单）`
      : '';
    if (fromLogin) {
      const diffNote = changedCount > 0 ? `，其中 ${changedCount} 个已整理歌单有新变动` : '';
      showToast(`登录成功！已自动同步最新云端歌单（共 ${state.playlists.length} 个${diffNote}）`);
    } else if (data.active_changed && changedCount === 0) {
      showToast(`已同步最新云端改动并刷新当前歌单${skipHint}！`);
    } else if (!(data.diffs || []).length) {
      showToast(`已同步全部 ${state.playlists.length} 个歌单目录${skipHint}；整理同步任意歌单后会自动开启新歌巡检！`);
    } else if (changedCount === 0) {
      showToast(`云端已同步${skipHint}，${data.diffs.length} 个已整理歌单均无新增或删歌！`);
    } else {
      showToast(`已同步云端${skipHint}，发现 ${changedCount} 个歌单有变动，已在左侧标出！`);
    }
    api('/api/status').then(st => updateCacheIndicators(st.cache_stats)).catch(() => {});
  } catch (err) {
    showToast(err.message, true);
    if (err.status === 401 && !fromLogin) {
      openAuthModal({ autoStartQr: true });
    }
  } finally {
    btn.disabled = false;
    btn.textContent = '同步云端 & 检查新歌';
  }
}

function startProgressPolling(
  dirid,
  { immediate = false, initialMessage = '正在读取歌单曲目并查询本地缓存...' } = {},
) {
  const box = document.getElementById('progressBox');
  const txt = document.getElementById('progressText');
  clearTimeout(state.progressShowTimer);
  clearInterval(state.progressTimer);
  txt.textContent = initialMessage;

  const showAndPoll = () => {
    box.style.display = 'flex';
    state.progressTimer = setInterval(async () => {
      try {
        const p = await api(`/api/playlists/${dirid}/load_progress`);
        if (p.message) txt.textContent = p.message;
      } catch (_) {}
    }, 600);
  };

  if (immediate) {
    showAndPoll();
  } else {
    state.progressShowTimer = setTimeout(showAndPoll, 180);
  }
}

function stopProgressPolling() {
  clearTimeout(state.progressShowTimer);
  clearInterval(state.progressTimer);
  document.getElementById('progressBox').style.display = 'none';
}

async function selectPlaylist(dirid) {
  const plMeta = state.playlists.find(p => p.dirid === dirid);
  if (plMeta && plMeta.songnum > 80 && !plMeta.loaded_in_session && !plMeta.tracked) {
    const ok = confirm(
      `歌单「${plMeta.title}」共有 ${plMeta.songnum} 首曲目。首次加载需要限速拉取原生信息并分析未缓存曲目，耗时可能较长；确定要现在加载吗？`,
    );
    if (!ok) return;
  }
  state.currentDirid = dirid;
  state.preview = null;
  document.getElementById('editorView').style.display = 'none';
  state.lockedPositions = {};
  state.incrementalOrderSource = 'current';
  state.newTopCount = 0;
  switchWorkspaceTab('playlists');
  renderPlaylists();
  await reloadCurrentPlaylist(false);
}

let requestVersion = 0;
function beginPreview() {
  document.getElementById('applyBtn').disabled = true;
  closeModal('applyModal');
  return ++requestVersion;
}

function acceptPreview(data, version) {
  if (version !== requestVersion || data.dirid !== state.currentDirid) return false;
  state.preview = data;
  state.currentMode = data.mode;
  state.loopClosure = Boolean(data.loop_closure);
  state.lockedPositions = { ...data.locked_positions };
  if (data.mode === 'incremental_insert' && data.incremental_info) {
    state.incrementalOrderSource = data.incremental_info.order_source || 'current';
  }
  const button = document.getElementById('applyBtn');
  button.disabled = false;
  button.textContent = data.pending ? '只读核验上次操作' : '应用新顺序到 QQ 音乐';
  renderEditor();
  return true;
}

async function reloadCurrentPlaylist(forceCloud = false) {
  if (state.currentDirid === null) return;
  const version = beginPreview();
  const dirid = state.currentDirid;
  const provider = document.getElementById('providerSelect').value;
  document.getElementById('emptyState').style.display = 'none';
  startProgressPolling(dirid, {
    immediate: forceCloud,
    initialMessage: forceCloud ? '正在从 QQ 音乐云端拉取最新曲目...' : '正在读取歌单曲目并查询本地缓存...',
  });
  try {
    const data = await api(`/api/playlists/${dirid}/load`, {
      method: 'POST',
      body: JSON.stringify({ provider, force_cloud: Boolean(forceCloud) }),
    });
    if (!acceptPreview(data, version)) return;
    stopProgressPolling();
    if (data.degraded_native_count > 0) {
      showToast(`提示：有 ${data.degraded_native_count} 首曲目原生信号抓取受限，未写入永久缓存，下次加载会自动重试。`);
    }
    api('/api/status').then(st => updateCacheIndicators(st.cache_stats)).catch(() => {});
  } catch (err) {
    if (version !== requestVersion) return;
    stopProgressPolling();
    showToast(err.message, true);
    if (err.status === 401) {
      openAuthModal({ autoStartQr: true });
    }
  }
}

async function switchMode(mode) {
  state.currentMode = mode;
  if (mode === 'incremental_insert') {
    state.incrementalOrderSource = 'current';
  }
  // Reset loopClosure to the mode's natural default (ON for loop-friendly modes, OFF for linear curves)
  const modeMeta = ((state.status && state.status.modes) || []).find(m => m.id === mode);
  state.loopClosure = modeMeta ? Boolean(modeMeta.default_loop_closure) : null;
  await refreshPreview();
}

async function setIncrementalOrderSource(source) {
  state.incrementalOrderSource = source === 'history' ? 'history' : 'current';
  await refreshPreview();
}

async function setNewTopCount(rawVal) {
  const maxVal = state.preview ? state.preview.count : 0;
  const parsed = Math.max(0, Math.min(maxVal, Number.parseInt(String(rawVal || '0'), 10) || 0));
  state.newTopCount = parsed;
  await refreshPreview();
}

async function unlockConflictingLocks() {
  const conflicts = (state.preview && state.preview.incremental_info && state.preview.incremental_info.lock_conflict_indices) || [];
  for (const idx of conflicts) {
    delete state.lockedPositions[idx];
  }
  await refreshPreview();
}

async function toggleLoopClosure() {
  const cur = state.preview ? Boolean(state.preview.loop_closure) : Boolean(state.loopClosure);
  state.loopClosure = !cur;
  await refreshPreview();
}

async function reshuffle() {
  state.shuffleSeed = Math.floor(Math.random() * 100000);
  await refreshPreview();
}

async function refreshPreview() {
  if (state.currentDirid === null) return;
  const version = beginPreview();
  try {
    const data = await api(`/api/playlists/${state.currentDirid}/preview`, {
      method: 'POST',
      body: JSON.stringify({
        mode: state.currentMode,
        locked_positions: state.lockedPositions,
        new_top_count: state.currentMode === 'incremental_insert' ? state.newTopCount : 0,
        incremental_order_source: state.incrementalOrderSource,
        shuffle_seed: state.currentMode === 'smart_shuffle' ? state.shuffleSeed : null,
        loop_closure: state.loopClosure,
      }),
    });
    acceptPreview(data, version);
  } catch (err) {
    if (version !== requestVersion) return;
    showToast(err.message, true);
  }
}

function toggleLock(origIndex, currentNewPos0) {
  if (Object.prototype.hasOwnProperty.call(state.lockedPositions, origIndex)) {
    delete state.lockedPositions[origIndex];
  } else {
    state.lockedPositions[origIndex] = currentNewPos0;
  }
  refreshPreview();
}

function changeLockedSlot(origIndex, newSlot0) {
  const prevSlot = state.lockedPositions[origIndex];
  for (const [k, v] of Object.entries(state.lockedPositions)) {
    if (Number(k) !== origIndex && v === newSlot0) {
      state.lockedPositions[Number(k)] = prevSlot;
      break;
    }
  }
  state.lockedPositions[origIndex] = newSlot0;
  refreshPreview();
}

function clearAllLocks() {
  state.lockedPositions = {};
  refreshPreview();
}

function renderEditor() {
  const p = state.preview;
  if (!p || state.activeTab !== 'playlists') return;
  document.getElementById('emptyState').style.display = 'none';
  document.getElementById('editorView').style.display = 'flex';

  renderMosaic(p.mosaic_covers);
  document.getElementById('plHeading').textContent = p.title;
  document.getElementById('plMetaBadge').textContent = `共 ${p.count} 首`;
  const isDemo = Boolean(state.status && state.status.demo_mode);
  const sourceLabel = isDemo
    ? '离线体验沙盒 · 真实四路融合与确定性排序引擎'
    : (p.load_source === 'cloud'
      ? '已同步 QQ 音乐云端最新曲序'
      : '本地缓存秒开（手机端改动后点左侧「同步云端 & 检查新歌」）');
  document.getElementById('providerNote').textContent = `特征引擎：${p.provider_key} · ${sourceLabel}`;

  const diffBadge = document.getElementById('diffBannerBadge');
  if (p.added_since_baseline > 0) {
    diffBadge.style.display = 'inline-block';
    diffBadge.textContent = `发现 +${p.added_since_baseline} 首新歌（已推荐增量精准插空）`;
  } else {
    diffBadge.style.display = 'none';
  }

  renderQueueProgressRibbon();

  const modes = (state.status && state.status.modes) || [];
  document.getElementById('modeBar').innerHTML = modes.map(m => `
    <button class="mode-pill${m.id === state.currentMode ? ' active' : ''}" onclick="switchMode('${m.id}')">
      ${escapeHtml(m.label)}
    </button>
  `).join('');

  renderIncrementalPanel(p);

  document.getElementById('reshuffleBtn').style.display = state.currentMode === 'smart_shuffle' ? 'inline-flex' : 'none';
  document.getElementById('customOrderBadge').style.display = p.is_custom_order ? 'inline-block' : 'none';
  document.getElementById('resetCustomBtn').style.display = p.is_custom_order ? 'inline-flex' : 'none';

  const lockCount = Object.keys(state.lockedPositions).length;
  document.getElementById('clearLocksBtn').style.display = lockCount > 0 ? 'inline-flex' : 'none';
  document.getElementById('kpiLocks').textContent = String(lockCount);

  const loopBtn = document.getElementById('loopClosureToggle');
  if (loopBtn) {
    const isOn = Boolean(p.loop_closure);
    loopBtn.classList.toggle('active', isOn);
    loopBtn.setAttribute('aria-pressed', isOn ? 'true' : 'false');
    loopBtn.innerHTML = isOn
      ? '🔁 列表循环首尾衔接：已开启'
      : '🔁 列表循环首尾衔接：未开启';
    loopBtn.title = isOn
      ? '当前已把「最后一首 → 第 1 首」纳入闭环顺滑优化，单歌单循环听感不断档（点击可切换关闭）'
      : '当前为首尾开路模式；若你习惯单歌单循环收听，点击即可把「尾曲 → 首曲」一并平滑衔接';
  }

  const delta = p.score_after - p.score_before;
  const pct = p.score_before > 1e-6 ? (delta / p.score_before * 100) : 0;
  document.getElementById('kpiScore').textContent = `${p.score_before.toFixed(3)} → ${p.score_after.toFixed(3)}`;
  const deltaEl = document.getElementById('kpiDelta');
  deltaEl.textContent = `${pct >= 0 ? '+' : ''}${pct.toFixed(1)}%`;
  deltaEl.className = 'kpi-delta-pill ' + (delta >= 0 ? 'pos' : 'neg');
  const loopNote = (p.count >= 3 && p.loop_seam_before !== null && p.loop_seam_after !== null)
    ? ` · 🔁 尾→首循环：<strong>${p.loop_seam_before.toFixed(3)} → ${p.loop_seam_after.toFixed(3)}</strong>`
    : '';
  document.getElementById('kpiSeamFoot').innerHTML =
    `最弱接缝（听感底线）：<strong>${p.min_seam_before.toFixed(3)} → ${p.min_seam_after.toFixed(3)}</strong>${loopNote}`;

  const verByCode = {};
  const labelByCode = {};
  for (const t of p.tracks) {
    const code = t.version_type || 'original';
    verByCode[code] = (verByCode[code] || 0) + 1;
    labelByCode[code] = t.version_label || '原唱';
  }
  const origCount = verByCode.original || 0;
  const origPct = p.count > 0 ? Math.round((origCount / p.count) * 100) : 0;
  document.getElementById('kpiCache').textContent = `原唱 ${origCount} / ${p.count} 首`;
  const ratioEl = document.getElementById('kpiOrigRatio');
  if (ratioEl) {
    ratioEl.style.display = 'inline-flex';
    ratioEl.textContent = origCount === p.count ? '100% 纯原唱' : `占比 ${origPct}%`;
  }

  const nonOrigOrder = [
    'live_original', 'live_collab', 'live', 'live_cover',
    'cover', 'remix', 'acoustic', 'instrumental',
  ];
  const nonOrigParts = nonOrigOrder
    .filter(code => (verByCode[code] || 0) > 0)
    .map(code => `${labelByCode[code]} ${verByCode[code]} 首`);
  document.getElementById('kpiVersions').textContent = nonOrigParts.length
    ? `另含：${nonOrigParts.join(' · ')}`
    : '全部为正式原唱录音室版本，无翻唱或现场混入';

  const cacheNoteEl = document.getElementById('kpiCacheNote');
  if (cacheNoteEl) {
    const newlyFetched = Math.max(p.count - p.native_cache_hits, p.count - p.ai_cache_hits);
    cacheNoteEl.title = `本地缓存详情：QQ 音乐曲目信息已记住 ${p.native_cache_hits}/${p.count} 首，AI 乐评画像已记住 ${p.ai_cache_hits}/${p.count} 首。`;
    cacheNoteEl.textContent = newlyFetched === 0
      ? '⚡ 本地已全部记忆 · 本次 0 费用秒开'
      : `✨ 本次新分析 ${newlyFetched} 首（已永久存入本地，下次秒开）`;
  }

  renderCurveSvg(p);
  renderTrackTable(p);
}

function renderIncrementalPanel(p) {
  const panel = document.getElementById('incrementalPanel');
  if (!panel) return;
  if (state.currentMode !== 'incremental_insert') {
    panel.style.display = 'none';
    panel.innerHTML = '';
    return;
  }
  const info = p.incremental_info || {};
  const parts = [];

  if (info.baseline_ambiguous) {
    parts.push(`
      <div class="inc-conflict-box">
        <span>⚠ 旧基线仅记录了歌曲 ID，当前歌单存在同 ID 异类型曲目（已保留旧基线）。可先指定顶部新歌数，或切回全单排序重建精确基线。</span>
        <button class="btn sm soft-emerald" type="button" onclick="switchMode('smooth_flow')">用丝滑渐变流重建基线</button>
      </div>`);
  }

  if (!p.has_baseline || info.baseline_ambiguous) {
    parts.push(`
      <div class="inc-row">
        <span>该歌单尚未建立精确增量基线：可指定顶部新歌数立即插空，或先做一次全单整理建立基线。</span>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <label style="display:inline-flex;align-items:center;gap:6px;font-weight:700;">
            顶部新歌数
            <input type="number" min="0" max="${p.count}" value="${state.newTopCount}"
                   class="ctrl" style="width:72px;padding:4px 8px;"
                   onchange="setNewTopCount(this.value)" />
          </label>
          <button class="btn sm soft-emerald" type="button" onclick="switchMode('smooth_flow')">按丝滑渐变流首次整理</button>
        </div>
      </div>`);
  } else {
    parts.push(`
      <div class="inc-row">
        <span>
          <strong>增量差异：</strong>新增 <strong>+${info.added_count || 0}</strong> 首 ·
          移除 <strong>-${info.removed_count || 0}</strong> 首 ·
          本次位置变动 <strong>${info.moved_count || 0}</strong> 首
        </span>
        <span style="color:var(--muted);">当前老歌顺序依据：<strong>${info.order_source === 'history' ? '上次整理顺序' : '云端当前顺序（保留手机手调）'}</strong></span>
      </div>`);
  }

  if (info.has_old_order_conflict) {
    const curActive = info.order_source !== 'history' ? ' active' : '';
    const histActive = info.order_source === 'history' ? ' active' : '';
    parts.push(`
      <div class="inc-conflict-box">
        <span>检测到云端老歌顺序与上次电脑整理记录不一致（例如在手机上手动调过歌）。已预选保留当前顺序，也可切换回历史顺序：</span>
        <div class="segmented">
          <button class="seg-btn${curActive}" type="button" onclick="setIncrementalOrderSource('current')">保留云端当前顺序（推荐）</button>
          <button class="seg-btn${histActive}" type="button" onclick="setIncrementalOrderSource('history')">沿用上次整理顺序</button>
        </div>
      </div>`);
  }

  if (Array.isArray(info.lock_conflict_indices) && info.lock_conflict_indices.length > 0) {
    parts.push(`
      <div class="inc-conflict-box">
        <span>⚠ 有 ${info.lock_conflict_indices.length} 个手动锁位与老歌原有相对顺序冲突（当前按锁位优先排布）。</span>
        <button class="btn sm danger" type="button" onclick="unlockConflictingLocks()">解除冲突锁位</button>
      </div>`);
  }

  if (Array.isArray(info.inserted_details) && info.inserted_details.length > 0) {
    const chips = info.inserted_details.map(d => {
      const nb = [d.prev_title ? `前接《${d.prev_title}》` : '开场首曲', d.next_title ? `后接《${d.next_title}》` : '收尾末曲'].join(' · ');
      return `<span class="inc-neighbor-chip"><strong>《${escapeHtml(d.title)}》</strong> → #${d.new_pos}（${escapeHtml(nb)}）</span>`;
    }).join('');
    parts.push(`<div class="inc-neighbors">${chips}</div>`);
  }

  panel.style.display = 'flex';
  panel.innerHTML = parts.join('');
}

function renderTrackTable(p) {
  const hasBlocks = p.tracks.some(t => t.block_label !== null);
  document.getElementById('blockColHeader').style.display = hasBlocks ? '' : 'none';
  const tbody = document.getElementById('trackTbody');
  const n = p.count;

  tbody.innerHTML = p.tracks.map((t, idx) => {
    const slotOpts = t.is_locked
      ? `<select class="slot-select" title="指定锁定到第几位" onchange="changeLockedSlot(${t.orig_index}, Number(this.value))">
           ${Array.from({ length: n }, (_, s) => `<option value="${s}" ${s === idx ? 'selected' : ''}>#${s + 1}</option>`).join('')}
         </select>`
      : '';
    const newBadge = t.is_inserted ? '<span class="badge new-tag" style="margin-right:6px;">新歌</span>' : '';
    let seamHtml;
    if (t.seam_to_next !== null) {
      seamHtml = `<span class="seam-chip${t.seam_to_next < 0.25 ? ' low' : ''}">${t.seam_to_next.toFixed(3)}</span>`;
    } else if (n >= 3 && p.loop_seam_after !== null && p.loop_seam_after !== undefined) {
      const firstTitle = p.tracks[0] ? p.tracks[0].title : '第 1 首';
      const cls = p.loop_closure
        ? (p.loop_seam_after < 0.25 ? 'seam-chip loop-chip low' : 'seam-chip loop-chip')
        : 'seam-chip loop-muted';
      const tip = `列表循环尾→首衔接：播完本曲自动回到第 1 首《${firstTitle}》的顺滑度`;
      seamHtml = `<span class="${cls}" title="${escapeHtml(tip)}">🔁 ${p.loop_seam_after.toFixed(3)}</span>`;
    } else {
      seamHtml = '<span style="color:var(--muted-2);">—</span>';
    }
    const albumText = t.album ? ` · 《${escapeHtml(t.album)}》` : '';

    const rowCls = ['track-row', t.is_locked ? 'locked-row' : (t.is_inserted ? 'inserted-row' : '')].filter(Boolean).join(' ');
    return `
      <tr class="${rowCls}" draggable="true"
          ondragstart="onRowDragStart(event, ${idx})"
          ondragover="onRowDragOver(event, ${idx})"
          ondragleave="onRowDragLeave(event)"
          ondrop="onRowDrop(event, ${idx})"
          ondragend="onRowDragEnd(event)">
        <td>
          <div class="rank-cell">
            <span class="drag-grip" title="按住上下拖动调整歌曲位次">⋮⋮</span>
            <div>
              <div class="rank-new">#${t.new_pos}</div>
              <div class="rank-old">原 #${t.orig_pos}</div>
            </div>
          </div>
        </td>
        <td>
          <button class="lock-btn${t.is_locked ? ' locked' : ''}" onclick="toggleLock(${t.orig_index}, ${idx})">
            ${t.is_locked ? '🔒 已锁' : '🔓 锁定'}
          </button>
          ${slotOpts}
        </td>
        ${hasBlocks ? `<td><span class="badge tracked">区块 ${t.block_label}</span></td>` : ''}
        <td>
          <div class="song-cell">
            ${coverThumbHtml(t.cover_url)}
            <div style="min-width:0;">
              <div class="song-title">${newBadge}${escapeHtml(t.title)}${versionPillHtml(t.version_type, t.version_label)}</div>
              <div class="song-meta">${escapeHtml(t.singers.join(' / '))}${albumText}</div>
            </div>
          </div>
        </td>
        <td>
          <div class="genre-main">${escapeHtml(t.primary_genre)}</div>
          <div class="genre-sub">${escapeHtml(t.sub_genre)}</div>
        </td>
        <td>
          <div class="meter-pair">
            <div class="meter-row">
              <span style="min-width:40px;white-space:nowrap;">能 ${t.energy.toFixed(1)}</span>
              <div class="meter-bar"><div class="meter-fill-e" style="width:${Math.round(t.energy * 10)}%"></div></div>
            </div>
            <div class="meter-row">
              <span style="min-width:40px;white-space:nowrap;">情 ${t.valence.toFixed(1)}</span>
              <div class="meter-bar"><div class="meter-fill-v" style="width:${Math.round(t.valence * 10)}%"></div></div>
            </div>
          </div>
        </td>
        <td style="font-weight:600;color:var(--muted);">${t.bpm || '—'}</td>
        <td>${seamHtml}</td>
        <td><div class="vibe-text">${escapeHtml(t.vibe_summary)}</div></td>
      </tr>`;
  }).join('');
}

/* Drag-and-Drop Manual Reordering */
function clearAllDragIndicators() {
  document.querySelectorAll('#trackTbody tr.track-row').forEach(tr => {
    tr.classList.remove('dragging', 'drag-over-top', 'drag-over-bottom');
  });
}

function onRowDragStart(evt, idx) {
  if (evt.target && evt.target.closest('button, select, option')) {
    evt.preventDefault();
    return;
  }
  state.dragFromIdx = idx;
  evt.dataTransfer.effectAllowed = 'move';
  evt.dataTransfer.setData('text/plain', String(idx));
  evt.currentTarget.classList.add('dragging');
}

function onRowDragOver(evt, idx) {
  if (state.dragFromIdx === null || state.dragFromIdx === idx) return;
  evt.preventDefault();
  evt.dataTransfer.dropEffect = 'move';
  const tr = evt.currentTarget;
  const rect = tr.getBoundingClientRect();
  const isBottom = (evt.clientY - rect.top) > rect.height / 2;
  tr.classList.toggle('drag-over-top', !isBottom);
  tr.classList.toggle('drag-over-bottom', isBottom);
}

function onRowDragLeave(evt) {
  evt.currentTarget.classList.remove('drag-over-top', 'drag-over-bottom');
}

async function onRowDrop(evt, targetIdx) {
  evt.preventDefault();
  const fromIdx = state.dragFromIdx;
  const tr = evt.currentTarget;
  const rect = tr.getBoundingClientRect();
  const insertAfter = (evt.clientY - rect.top) > rect.height / 2;
  clearAllDragIndicators();
  state.dragFromIdx = null;

  if (fromIdx === null || !state.preview || fromIdx === targetIdx) return;

  const order = [...state.preview.ordered_indices];
  const [moved] = order.splice(fromIdx, 1);
  let dest = insertAfter ? targetIdx + 1 : targetIdx;
  if (fromIdx < dest) dest -= 1;
  dest = Math.max(0, Math.min(order.length, dest));
  if (dest === fromIdx) return;
  order.splice(dest, 0, moved);

  const syncedLocks = {};
  for (const lockedOrig of Object.keys(state.lockedPositions)) {
    const oi = Number(lockedOrig);
    const newSlot = order.indexOf(oi);
    if (newSlot >= 0) syncedLocks[oi] = newSlot;
  }
  state.lockedPositions = syncedLocks;

  const version = beginPreview();
  try {
    const data = await api(`/api/playlists/${state.currentDirid}/evaluate_custom`, {
      method: 'POST',
      body: JSON.stringify({
        ordered_indices: order,
        base_mode: state.currentMode,
        locked_positions: state.lockedPositions,
        loop_closure: state.loopClosure,
      }),
    });
    acceptPreview(data, version);
  } catch (err) {
    if (version !== requestVersion) return;
    showToast(err.message, true);
  }
}

function onRowDragEnd() {
  state.dragFromIdx = null;
  clearAllDragIndicators();
}

// Wire cross-module callbacks
configureModalCallbacks({
  refreshPreview,
  loadPlaylists,
  reloadCurrentPlaylist,
  onPlaylistApplied,
});

setSettingsSavedHandler(async (_updated, providerChanged) => {
  if (state.currentDirid !== null && state.activeTab === 'playlists') {
    await reloadCurrentPlaylist(false);
  } else if (state.activeTab === 'cache' || providerChanged) {
    if (state.activeTab === 'cache') {
      await loadCacheLibrary();
    }
  }
});

setAuthChangedHandler(async (loggedIn, auth) => {
  ++requestVersion;
  ++catalogVersion;
  stopProgressPolling();
  closeModal('applyModal');
  closeModal('snapshotsModal');
  state.playlists = [];
  renderPlaylists();
  if (!loggedIn) {
    state.currentDirid = null;
    state.preview = null;
    state.diffsByDirid = {};
    state.newSongsQueue = [];
    state.lockedPositions = {};
    renderBatchNewQueueBar();
    renderQueueProgressRibbon();
    if (state.activeTab === 'playlists') {
      document.getElementById('editorView').style.display = 'none';
      document.getElementById('emptyState').style.display = 'block';
    }
    return;
  }

  if (auth && auth.account_changed) {
    state.currentDirid = null;
    state.preview = null;
    state.diffsByDirid = {};
    state.newSongsQueue = [];
    state.lockedPositions = {};
    renderBatchNewQueueBar();
    renderQueueProgressRibbon();
    switchWorkspaceTab('playlists');
    document.getElementById('playlistList').innerHTML =
      '<div style="padding:18px;color:var(--muted);font-size:13px;">已切换账号，正在自动同步新账号的云端歌单...</div>';
  }
  await runDiffPatrol({ fromLogin: true });
});

// Expose interactive handlers for inline HTML attributes
Object.assign(window, {
  closeModal,
  switchWorkspaceTab,
  renderPlaylists,
  runDiffPatrol,
  selectPlaylist,
  reloadCurrentPlaylist,
  switchMode,
  setIncrementalOrderSource,
  setNewTopCount,
  unlockConflictingLocks,
  toggleLoopClosure,
  setChartMode,
  showPointTip,
  hidePointTip,
  reshuffle,
  refreshPreview,
  toggleLock,
  changeLockedSlot,
  clearAllLocks,
  onRowDragStart,
  onRowDragOver,
  onRowDragLeave,
  onRowDrop,
  onRowDragEnd,
  openProofModal,
  openCompareModal,
  openApplyModal,
  executeApply,
  confirmDismissRecover,
  openSnapshotsModal,
  undoSnapshot,
  confirmUndoSnapshot,
  cancelUndoPreview,
  debouncedLoadCache,
  setCacheVersionFilter,
  setCacheScope,
  loadCacheLibrary,
  deleteCachedSong,
  backfillMissingVersions,
  backfillMissingEmbeddings,
  openAuthModal,
  closeAuthModal,
  startQrLogin,
  logoutAccount,
  openSettingsModal,
  onSettingsProviderChange,
  testAiSettings,
  saveSettings,
  startNewSongsQueue,
  skipQueueNext,
  exitNewSongsQueue,
});

init();
