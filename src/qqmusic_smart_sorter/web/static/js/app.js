import { previewTopCount } from './api.js';
/** Main Studio frontend orchestrator (ES Module, zero-build). */

import {
  DISC_SVG,
  api,
  installEngine,
  chooseProvider,
  resetProviderChoice,
  closeModal,
  escapeHtml,
  showToast,
  state,
} from './api.js';
import {
  backfillMissingEmbeddings,
  backfillMissingVersions,
  debouncedLoadCache,
  deleteCachedSong,
  loadCacheLibrary,
  loadMoreCacheSongs,
  setCacheScope,
  setCacheVersionFilter,
  updateCacheIndicators,
} from './cache_view.js';
import {
  hidePointTip,
  initChartPanelState,
  isChartExpanded,
  renderCurveSvg,
  setChartMode,
  showPointTip,
  toggleChartPanel,
} from './charts.js';
import { startLifecycleHeartbeat } from './lifecycle.js';
import {
  cancelUndoPreview,
  confirmDismissRecover,
  confirmUndoSnapshot,
  configureModalCallbacks,
  dismissPostApplyBanner,
  executeApply,
  openApplyModal,
  openCompareModal,
  openProofModal,
  openSnapshotsModal,
  renderPendingWriteBanner,
  clearOperationNotices,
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
  configureQueueCallbacks,
  resetPatrol,
  exitNewSongsQueue,
  onPlaylistApplied,
  renderBatchNewQueueBar,
  renderQueueProgressRibbon,
  skipQueueNext,
  startNewSongsQueue,
} from './queue_bar.js';
import {
  onSettingsProviderChange,
  openSettingsModal,
  renderAiPill,
  saveSettings,
  setSettingsSavedHandler,
  testAiSettings,
} from './settings.js';
import {
  cancelPendingCustomOrder,
  configureTrackTableCallbacks,
  jumpToNextChangedTrack,
  jumpToNextNewTrack,
  jumpToTrackPosition,
  moveTrackByOffset,
  onRowDragEnd,
  onRowDragLeave,
  onRowDragOver,
  onRowDragStart,
  onRowDrop,
  onTrackRowKeydown,
  renderIncrementalPanel,
  renderTrackTable,
} from './track_table.js';

const _modalTriggerMap = new Map();
const _openModalStack = [];

function setupModalAccessibility() {
  const backdrops = Array.from(document.querySelectorAll('.modal-backdrop'));
  const wasOpen = new WeakMap();

  const handleStateChange = backdrop => {
    const open = window.getComputedStyle(backdrop).display !== 'none';
    const prev = Boolean(wasOpen.get(backdrop));
    if (open === prev) return;
    wasOpen.set(backdrop, open);

    if (open) {
      const active = document.activeElement;
      if (active && active !== document.body && !backdrop.contains(active)) {
        _modalTriggerMap.set(backdrop.id, active);
      }
      const idx = _openModalStack.indexOf(backdrop.id);
      if (idx >= 0) _openModalStack.splice(idx, 1);
      _openModalStack.push(backdrop.id);
      requestAnimationFrame(() => {
        const dialog = backdrop.querySelector('.modal');
        if (dialog && !backdrop.contains(document.activeElement)) {
          dialog.focus();
        }
      });
    } else {
      const idx = _openModalStack.indexOf(backdrop.id);
      if (idx >= 0) _openModalStack.splice(idx, 1);
      const trigger = _modalTriggerMap.get(backdrop.id);
      _modalTriggerMap.delete(backdrop.id);
      if (trigger && typeof trigger.focus === 'function' && document.contains(trigger)) {
        requestAnimationFrame(() => trigger.focus());
      }
    }
  };

  const observer = new MutationObserver(mutations => {
    for (const m of mutations) {
      if (m.target && m.target.classList && m.target.classList.contains('modal-backdrop')) {
        handleStateChange(m.target);
      }
    }
  });
  for (const el of backdrops) {
    wasOpen.set(el, window.getComputedStyle(el).display !== 'none');
    observer.observe(el, { attributes: true, attributeFilter: ['style'] });
  }

  document.addEventListener('keydown', evt => {
    if (evt.key !== 'Escape' || !_openModalStack.length) return;
    const topId = _openModalStack[_openModalStack.length - 1];
    evt.preventDefault();
    if (topId === 'authModal') {
      closeAuthModal();
    } else {
      closeModal(topId);
    }
  });
}

function onPlaylistListKeydown(evt) {
  const buttons = Array.from(document.querySelectorAll('#playlistList button.pl-item'));
  if (!buttons.length) return;
  const idx = buttons.indexOf(document.activeElement);
  if (idx < 0) return;
  if (evt.key === 'ArrowDown') {
    evt.preventDefault();
    buttons[(idx + 1) % buttons.length].focus();
  } else if (evt.key === 'ArrowUp') {
    evt.preventDefault();
    buttons[(idx - 1 + buttons.length) % buttons.length].focus();
  } else if (evt.key === 'Home') {
    evt.preventDefault();
    buttons[0].focus();
  } else if (evt.key === 'End') {
    evt.preventDefault();
    buttons[buttons.length - 1].focus();
  }
}

const PROVIDER_DISPLAY_NAMES = {
  gemini_ai_studio: 'Gemini 4 Neon（AI Studio）',
  gemini_vertex: 'Google Cloud Vertex AI',
  openai_compatible: 'OpenAI 兼容 / 本地模型',
  native_only: '无 Key 原生模式（规则估计）',
};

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
    state.status = { ...(state.status || {}), ...st };
    renderAuthPill(st.auth);
    renderAiPill(st);
    updateCacheIndicators(st.cache_stats);
  } catch (_) {
    // Silent recovery; next user action will retry seamlessly
  }
}

async function init() {
  initChartPanelState();
  setupModalAccessibility();
  const plListEl = document.getElementById('playlistList');
  if (plListEl) plListEl.addEventListener('keydown', onPlaylistListKeydown);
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

function clearMissingPreview(playlists) {
  if (state.currentDirid === null || !Array.isArray(playlists)
      || playlists.some(pl => pl.dirid === state.currentDirid)) return false;
  beginPreview();
  stopProgressPolling();
  state.currentDirid = null;
  state.preview = null;
  state.lockedPositions = {};
  state.newTopCount = 0;
  dismissPostApplyBanner();
  renderPendingWriteBanner(null);
  document.getElementById('editorView').style.display = 'none';
  document.getElementById('emptyState').style.display = 'block';
  return true;
}

function resetDirectoryState() {
  resetProviderChoice();
  resetPatrol();
  clearOperationNotices();
  clearMissingPreview([]);
}

function installDirectory({ playlists: items, engine }) {
  const prior = state.playlists;
  state.playlists = items || [];
  const directoryChanged = prior.some(old => !state.playlists.some(p =>
    old.dirid === p.dirid && old.tid === p.tid && old.catalog_version === p.catalog_version));
  const changed = installEngine(engine, directoryChanged) || directoryChanged;
  renderAiPill(state.status);
  const hint = engine.include_lyric ? '允许最多 140 字歌词' : '不发送歌词';
  const service = engine.service ? '兼容服务 ' + engine.service + ' · ' : '';
  document.getElementById('providerSelect').title = service + hint + ' · 最多 4 个关联歌单标题';
  if (changed) resetDirectoryState();
  return changed;
}

let catalogVersion = 0;
async function loadPlaylists({ forceCloud = false, refreshSettings = true } = {}) {
  const version = ++catalogVersion;
  try {
    const url = forceCloud ? '/api/playlists?force_cloud=true' : '/api/playlists';
    const data = await api(url);
    if (version !== catalogVersion) return;
    const changed = installDirectory(data);
    document.getElementById('tabPlCount').textContent = String(state.playlists.length);
    updateCacheIndicators(data.cache_stats);
    renderPlaylists();
    if (changed) {
      const status = await api('/api/status');
      if (version !== catalogVersion) return false;
      state.status.auth = status.auth;
      renderAuthPill(status.auth);
      showToast('账号、配置或目录已变化，请重新选择并检查云端变化。', true);
    }
    return !changed;
  } catch (err) {
    if (version !== catalogVersion) return false;
    resetDirectoryState();
    state.playlists = [];
    if (err.status === 409 && refreshSettings) {
      await api('/api/settings');
      if (version === catalogVersion) await loadPlaylists({ refreshSettings: false });
      showToast('配置已变化，请重新选择歌单。', true);
      return false;
    }
    if (err.status === 401) {
      document.getElementById('playlistList').innerHTML = `
        <div style="padding:18px;text-align:center;display:flex;flex-direction:column;gap:10px;align-items:center;">
          <div style="color:var(--muted);font-size:13px;line-height:1.6;">尚未登录 QQ 音乐，扫码后即可自动读取你的全部自建歌单。</div>
          <button class="btn sm soft-emerald" type="button" onclick="openAuthModal({ autoStartQr: true })">立即扫码登录</button>
        </div>`;
      return;
    }
    document.getElementById('playlistList').innerHTML =
      `<div style="padding:14px;color:var(--rose);font-size:12.5px;">${escapeHtml(err.message)}</div>`;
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
    const isActive = p.dirid === state.currentDirid && state.activeTab === 'playlists';
    const active = isActive ? ' active' : '';
    const diff = state.diffsByDirid[p.dirid];
    const badges = [];
    if (diff && diff.added_count > 0) {
      badges.push(`<span class="badge new-tag">+${diff.added_count} 新歌</span>`);
      if (diff.removed_count > 0) {
        badges.push(`<span class="badge diff">移除 ${diff.removed_count} 首</span>`);
      }
    } else if (diff && diff.removed_count > 0) {
      badges.push(`<span class="badge diff">移除 ${diff.removed_count} 首</span>`);
    } else if (diff && diff.order_drifted) {
      badges.push('<span class="badge diff">顺序已变</span>');
    } else if (p.tracked) {
      badges.push(`<span class="badge tracked">${p.songnum} 首</span>`);
    } else {
      badges.push(`<span class="badge">${p.songnum} 首</span>`);
    }
    const subTag = p.is_favorites
      ? `<div class="pl-tag-line fav-tag">♥ 红心收藏${p.tracked ? ' · 已智能整理' : ''}</div>`
      : (p.tracked ? '<div class="pl-tag-line">已智能整理</div>' : '');
    return `
      <button class="pl-item${active}" type="button" data-dirid="${p.dirid}"
              aria-current="${isActive ? 'true' : 'false'}"
              onclick="selectPlaylist(${p.dirid})">
        <div style="min-width:0;flex:1;">
          <div class="pl-title">${escapeHtml(p.title)}</div>
          ${subTag}
        </div>
        <div class="pl-badges">${badges.join('')}</div>
      </button>`;
  }).join('');
}

async function runDiffPatrol({ fromLogin = false } = {}) {
  const version = ++catalogVersion;
  const btn = document.getElementById('diffBtn');
  btn.disabled = true;
  btn.textContent = fromLogin ? '登录成功，正在同步新账号歌单...' : '正在检查云端变化...';
  try {
    const data = await api('/api/diff', {
      method: 'POST',
      body: JSON.stringify({ active_dirid: state.currentDirid }),
    });
    if (version !== catalogVersion) return;
    if (Array.isArray(data.playlists)) {
      if (installDirectory(data)) {
        document.getElementById('tabPlCount').textContent = String(state.playlists.length);
        const status = await api('/api/status');
        if (version !== catalogVersion) return;
        state.status.auth = status.auth;
        renderAuthPill(status.auth);
        renderPlaylists();
        showToast('账号或歌单已变化，请重新选择。', true);
        return;
      }
      document.getElementById('tabPlCount').textContent = String(state.playlists.length);
    }
    resetPatrol();
    const missing = clearMissingPreview(data.playlists);
    if (data.stale) {
      renderPlaylists();
      if (data.active_changed) await reloadCurrentPlaylist(false);
      showToast('巡检期间歌单已更新，已丢弃过期结果，请重新检查云端变化。', true);
      return;
    }
    state.diffsByDirid = {};
    let changedCount = 0;
    for (const d of (data.diffs || [])) {
      const item = state.playlists.find(p => p.dirid === d.dirid);
      if (!item) continue;
      state.diffsByDirid[d.dirid] = { ...d, tid: item.tid, catalog_version: item.catalog_version };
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
    if (missing) {
      showToast('本次目录未返回当前歌单，已暂停预览并保留历史，请重新检查云端变化。', true);
    } else if (fromLogin) {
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
    return true;
  } catch (err) {
    showToast(err.message, true);
    if (version !== catalogVersion) return;
    if (err.status === 401 || err.status === 409) {
      resetDirectoryState();
      state.playlists = [];
      renderPlaylists();
      if (err.status === 409) await loadPlaylists();
    }
    if (err.status === 401 && !fromLogin) {
      openAuthModal({ autoStartQr: true });
    }
  } finally {
    btn.disabled = false;
    btn.textContent = '检查云端变化';
  }
}

let _progressPollToken = 0;

function startProgressPolling(
  dirid,
  { immediate = false, initialMessage = '正在读取歌单曲目并查询本地缓存...' } = {},
) {
  const box = document.getElementById('progressBox');
  const txt = document.getElementById('progressText');
  const token = ++_progressPollToken;
  clearTimeout(state.progressShowTimer);
  clearTimeout(state.progressTimer);
  state.progressTimer = null;
  txt.textContent = initialMessage;

  const pollOnce = async () => {
    if (token !== _progressPollToken || dirid !== state.currentDirid) return;
    try {
      const p = await api(`/api/playlists/${dirid}/load_progress`);
      if (token !== _progressPollToken || dirid !== state.currentDirid) return;
      if (p.message) txt.textContent = p.message;
    } catch (_) {
      // Ignore transient progress errors
    } finally {
      if (token === _progressPollToken && dirid === state.currentDirid) {
        state.progressTimer = setTimeout(pollOnce, 600);
      }
    }
  };

  const showAndPoll = () => {
    if (token !== _progressPollToken) return;
    box.style.display = 'flex';
    pollOnce();
  };

  if (immediate) {
    showAndPoll();
  } else {
    state.progressShowTimer = setTimeout(showAndPoll, 180);
  }
}

function stopProgressPolling() {
  _progressPollToken += 1;
  clearTimeout(state.progressShowTimer);
  clearTimeout(state.progressTimer);
  state.progressTimer = null;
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
  if (state.currentDirid !== dirid) resetProviderChoice();
  state.currentDirid = dirid;
  state.preview = null;
  dismissPostApplyBanner();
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
  cancelPendingCustomOrder();
  document.getElementById('applyBtn').disabled = true;
  closeModal('recoverModal');
  closeModal('applyModal');
  return ++requestVersion;
}

function acceptPreview(data, version) {
  if (version !== requestVersion || data.dirid !== state.currentDirid) return false;
  if (data.has_baseline && !data.baseline_ambiguous) state.newTopCount = 0;
  state.preview = data;
  state.currentMode = data.mode;
  state.loopClosure = Boolean(data.loop_closure);
  state.lockedPositions = { ...data.locked_positions };
  if (data.mode === 'incremental_insert' && data.incremental_info) {
    state.incrementalOrderSource = data.incremental_info.order_source || 'current';
  }
  const button = document.getElementById('applyBtn');
  button.disabled = Boolean(data.read_only);
  if (data.read_only) {
    button.textContent = '仅可查看本地历史';
  } else if (data.pending) {
    button.textContent = '只读核验上次操作';
  } else if (Number(data.moved_count || 0) === 0) {
    button.textContent = '校准本地记录';
  } else {
    button.textContent = '确认新顺序';
  }
  renderEditor();
  return true;
}

async function reloadCurrentPlaylist(forceCloud = false) {
  if (state.currentDirid === null) return;
  const version = beginPreview();
  const dirid = state.currentDirid;
  const loadErr = document.getElementById('loadErrorBox');
  if (loadErr) {
    loadErr.style.display = 'none';
    loadErr.innerHTML = '';
  }
  document.getElementById('emptyState').style.display = 'none';
  startProgressPolling(dirid, {
    immediate: forceCloud,
    initialMessage: forceCloud ? '正在从 QQ 音乐云端拉取最新曲目...' : '正在读取歌单曲目并查询本地缓存...',
  });
  try {
    const data = await api(`/api/playlists/${dirid}/load`, {
      method: 'POST',
      body: JSON.stringify({ force_cloud: Boolean(forceCloud) }),
    });
    if (!acceptPreview(data, version)) return false;
    stopProgressPolling();
    if (data.degraded_native_count > 0) {
      showToast(`提示：有 ${data.degraded_native_count} 首曲目原生信号抓取受限，未写入永久缓存，下次加载会自动重试。`);
    }
    api('/api/status').then(st => updateCacheIndicators(st.cache_stats)).catch(() => {});
    return true;
  } catch (err) {
    if (version !== requestVersion) return;
    stopProgressPolling();
    if (err.status === 409 || err.status === 401) {
      resetDirectoryState();
      const refresh = requestVersion;
      showToast(err.message, true);
      await api('/api/settings');
      const status = await api('/api/status');
      if (refresh !== requestVersion) return;
      state.status = status;
      renderAuthPill(status.auth);
      renderAiPill(status);
      document.getElementById('providerSelect').value = status.default_provider;
      await loadPlaylists();
      return;
    }
    if (err.status === 502 && err.message.includes('本地历史')) {
      state.preview = null;
      document.getElementById('editorView').style.display = 'none';
    }
    if (loadErr) {
      loadErr.style.display = 'flex';
      loadErr.innerHTML = `
        <div style="min-width:0;flex:1;"><strong>歌单加载未完成：</strong>${escapeHtml(err.message)}</div>
        <div class="banner-actions">
          <button class="btn sm soft-emerald" type="button" onclick="reloadCurrentPlaylist(${Boolean(forceCloud)})">重试加载</button>
          ${err.status === 401 ? '<button class="btn sm" type="button" onclick="openAuthModal({ autoStartQr: true })">重新扫码登录</button>' : ''}
        </div>
      `;
    }
    if (state.preview) {
      document.getElementById('applyBtn').disabled = Boolean(state.preview?.read_only);
    }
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

// "采用" from the 6-mode comparison: keep exactly the basis the table was scored with
// (same loop setting, seed and locks) instead of re-applying the mode's own default.
async function adoptComparedMode(mode, loopClosure, shuffleSeed) {
  state.currentMode = mode;
  state.loopClosure = Boolean(loopClosure);
  if (Number.isFinite(Number(shuffleSeed))) state.shuffleSeed = Number(shuffleSeed);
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
        new_top_count: previewTopCount(),
        incremental_order_source: state.incrementalOrderSource,
        shuffle_seed: state.currentMode === 'smart_shuffle' ? state.shuffleSeed : null,
        loop_closure: state.loopClosure,
      }),
    });
    acceptPreview(data, version);
  } catch (err) {
    if (version !== requestVersion) return;
    if (state.preview) document.getElementById('applyBtn').disabled = err.status === 409 || Boolean(state.preview.read_only);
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

  renderPendingWriteBanner(p);
  renderMosaic(p.mosaic_covers);
  document.getElementById('plHeading').textContent = p.title;
  document.getElementById('plMetaBadge').textContent = `共 ${p.count} 首`;

  const dirBadge = document.getElementById('writeDirectionBadge');
  if (dirBadge) {
    dirBadge.title = p.cached_at ? `本地缓存时间 ${p.cached_at}` : '';
    if (p.read_only) {
      dirBadge.textContent = '归属不明 · 本地只读';
    } else if (p.pending) {
      dirBadge.className = 'badge direction-pending';
      dirBadge.textContent = '待核验 · 已暂停写入';
    } else if (Number(p.moved_count || 0) === 0) {
      dirBadge.className = 'badge direction-synced';
      dirBadge.textContent = p.load_source === 'cloud' ? '与本次云端读取顺序相同' : '与缓存顺序相同 · 云端未核验';
    } else {
      dirBadge.className = 'badge direction-read';
      dirBadge.textContent = '只读预览 · 未改云端';
    }
  }

  const isDemo = Boolean(state.status && state.status.demo_mode);
  const isNative = Boolean(p.is_native_engine) || String(p.provider_key || '').startsWith('native_only');
  const selectedProvider = document.getElementById('providerSelect').value;
  const defaultProvider = (state.status && state.status.default_provider) || selectedProvider;
  const actualEngineDesc = isNative
    ? '无 Key 原生模式（官方标签 + 规则估计）'
    : p.provider_key;
  const defaultDiffHint = selectedProvider !== defaultProvider
    ? ` · 默认引擎仍为 ${PROVIDER_DISPLAY_NAMES[defaultProvider] || defaultProvider}`
    : '';
  const sourceLabel = isDemo
    ? '离线体验沙盒（示例）'
    : (p.load_source === 'cloud'
      ? '已只读同步云端最新曲序'
      : '本地缓存秒开（手机改歌后点左侧「检查云端变化」）');
  document.getElementById('providerNote').textContent =
    `本单实际引擎：${actualEngineDesc}${defaultDiffHint} · ${sourceLabel}`;

  const genreHeader = document.getElementById('colGenreHeader');
  const vibeHeader = document.getElementById('colVibeHeader');
  if (genreHeader) genreHeader.textContent = isNative ? '官方流派 / 标签' : 'AI 细分曲风';
  if (vibeHeader) vibeHeader.textContent = isNative ? '规则听感摘要（原生估计）' : 'AI 乐评听感';

  const diffBadge = document.getElementById('diffBannerBadge');
  if (p.added_since_baseline > 0) {
    diffBadge.style.display = 'inline-block';
    diffBadge.textContent = `新增 +${p.added_since_baseline} 首新歌`;
  } else if (p.removed_since_baseline > 0) {
    diffBadge.style.display = 'inline-block';
    diffBadge.textContent = `已移除 ${p.removed_since_baseline} 首`;
  } else {
    diffBadge.style.display = 'none';
  }

  renderQueueProgressRibbon();

  const modes = (state.status && state.status.modes) || [];
  document.getElementById('modeBar').innerHTML = modes.map(m => `
    <button class="mode-pill${m.id === state.currentMode ? ' active' : ''}" type="button"
            aria-pressed="${m.id === state.currentMode ? 'true' : 'false'}"
            onclick="switchMode('${m.id}')">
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
    const profileDesc = isNative
      ? `原生规则画像已记住 ${p.ai_cache_hits}/${p.count} 首（无外部 AI 调用）`
      : `AI 乐评画像已记住 ${p.ai_cache_hits}/${p.count} 首`;
    cacheNoteEl.title = `本地缓存详情：QQ 音乐曲目信息已记住 ${p.native_cache_hits}/${p.count} 首，${profileDesc}。`;
    if (isNative) {
      cacheNoteEl.textContent = newlyFetched === 0
        ? '⚡ 原生规则已缓存 · 0 费用秒开'
        : `✨ 本次新生成 ${newlyFetched} 首原生规则画像（0 费用）`;
    } else {
      cacheNoteEl.textContent = newlyFetched === 0
        ? '⚡ 本地已全部记忆 · 本次 0 费用秒开'
        : `✨ 本次新分析 ${newlyFetched} 首（已永久存入本地，下次秒开）`;
    }
  }

  if (isChartExpanded()) renderCurveSvg(p);
  renderTrackTable(p);
}

// Wire cross-module callbacks
configureQueueCallbacks({
  selectPlaylist,
});

configureTrackTableCallbacks({
  beginPreview,
  acceptPreview,
  isCurrentVersion: version => version === requestVersion,
});

configureModalCallbacks({
  refreshPreview,
  loadPlaylists,
  reloadCurrentPlaylist,
  onPlaylistApplied,
});

setSettingsSavedHandler(async (_updated, providerChanged) => {
  const prior = state.playlists.find(pl => pl.dirid === state.currentDirid);
  await loadPlaylists();
  const selected = state.playlists.find(pl => pl.dirid === state.currentDirid);
  if (prior && prior.tid !== selected?.tid) {
    clearMissingPreview([]);
    return;
  }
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
  closeModal('recoverModal');
  closeModal('applyModal');
  closeModal('snapshotsModal');
  resetDirectoryState();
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
  changePlaylistProvider(provider) { chooseProvider(provider); return reloadCurrentPlaylist(false); },
  reloadCurrentPlaylist,
  switchMode,
  setIncrementalOrderSource,
  setNewTopCount,
  unlockConflictingLocks,
  toggleLoopClosure,
  toggleChartPanel,
  setChartMode,
  showPointTip,
  hidePointTip,
  reshuffle,
  refreshPreview,
  toggleLock,
  changeLockedSlot,
  clearAllLocks,
  jumpToTrackPosition,
  jumpToNextNewTrack,
  jumpToNextChangedTrack,
  moveTrackByOffset,
  onTrackRowKeydown,
  onRowDragStart,
  onRowDragOver,
  onRowDragLeave,
  onRowDrop,
  onRowDragEnd,
  openProofModal,
  openCompareModal,
  adoptComparedMode,
  openApplyModal,
  executeApply,
  confirmDismissRecover,
  dismissPostApplyBanner,
  openSnapshotsModal,
  undoSnapshot,
  confirmUndoSnapshot,
  cancelUndoPreview,
  debouncedLoadCache,
  setCacheVersionFilter,
  setCacheScope,
  loadCacheLibrary,
  loadMoreCacheSongs,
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
