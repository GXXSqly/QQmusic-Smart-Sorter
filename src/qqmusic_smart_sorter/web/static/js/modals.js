/** Writeback Confirmation, Conflict Recovery, and Snapshots / Undo modals. */

import { api, closeModal, escapeHtml, showToast, state } from './api.js';
import { openCompareModal, openProofModal } from './proof_modal.js';
import { queueTicket } from './queue_bar.js';
import { openAuthModal } from './qr_auth.js';

export { openCompareModal, openProofModal };

let _callbacks = {
  refreshPreview: async () => {},
  loadPlaylists: async () => {},
  reloadCurrentPlaylist: async () => {},
  onPlaylistApplied: async () => {},
};

export function configureModalCallbacks(cbs) {
  _callbacks = { ..._callbacks, ...cbs };
}

let confirmedPreview;
let pendingUndoPreview = null;
const _pendingDetailByDirid = {};

export function clearOperationNotices() {
  for (const id of Object.keys(_pendingDetailByDirid)) delete _pendingDetailByDirid[id];
  dismissPostApplyBanner();
  renderPendingWriteBanner(null);
  closeModal('recoverModal');
}

const FALLBACK_MODE_LABELS = {
  smooth_flow: '丝滑渐变流',
  energy_up: '渐入佳境',
  energy_down: '由动入静',
  mood_arc: '情绪弧线',
  style_blocks: '曲风区块化',
  smart_shuffle: '智能防腻洗牌',
  incremental_insert: '增量精准插空',
  undo_snapshot: '历史快照还原',
};

function modeLabelById(modeId) {
  const modes = (state.status && state.status.modes) || [];
  const hit = modes.find(m => m.id === modeId);
  return (hit && hit.label) || FALLBACK_MODE_LABELS[modeId] || modeId || '未知模式';
}

function setInlineError(id, msg) {
  const el = document.getElementById(id);
  if (!el) return;
  if (msg) {
    el.style.display = 'block';
    el.textContent = msg;
  } else {
    el.style.display = 'none';
    el.textContent = '';
  }
}

export function renderPendingWriteBanner(p, detailMsg = '') {
  const banner = document.getElementById('pendingWriteBanner');
  if (!banner) return;
  if (!p || !p.pending) {
    if (p) delete _pendingDetailByDirid[p.dirid];
    banner.style.display = 'none';
    banner.innerHTML = '';
    return;
  }
  if (detailMsg) _pendingDetailByDirid[p.dirid] = detailMsg;
  const note = _pendingDetailByDirid[p.dirid]
    || '上次云端写回结果尚未核对完成，本歌单已暂停新写入，并保留你的锁位与预览状态。请先只读核验云端顺序，切勿盲目重试。';
  banner.style.display = 'flex';
  banner.innerHTML = `
    <div style="min-width:0;flex:1;">
      <strong>⚠ 待核验 · 已暂停本歌单写入：</strong>${escapeHtml(note)}
    </div>
    <div class="banner-actions">
      <button class="btn sm danger" type="button" onclick="openApplyModal()">只读核验云端状态</button>
      <button class="btn sm" type="button" onclick="openSnapshotsModal()">查看历史快照</button>
    </div>
  `;
}

export function showPostApplyBanner({ message, snapshotId = '', isUndo = false }) {
  const banner = document.getElementById('postApplyBanner');
  if (!banner) return;
  const snapPart = snapshotId ? ` · 已自动落盘写前快照 <code>${escapeHtml(snapshotId)}</code>` : '';
  banner.style.display = 'flex';
  banner.innerHTML = `
    <div style="min-width:0;flex:1;">
      <strong>${isUndo ? '↩ 还原已完成：' : '✓ 写入已核验完成：'}</strong>${escapeHtml(message)}${snapPart}
    </div>
    <div class="banner-actions">
      <button class="btn sm soft-emerald" type="button" onclick="openSnapshotsModal()">历史快照 / 还原</button>
      <button class="btn sm" type="button" onclick="dismissPostApplyBanner()">知道了</button>
    </div>
  `;
}

export function dismissPostApplyBanner() {
  const banner = document.getElementById('postApplyBanner');
  if (!banner) return;
  banner.style.display = 'none';
  banner.innerHTML = '';
}

function conflictKindLabel(kind) {
  if (kind === 'still_source') return '云端仍是原始顺序（未生效或发送前中断）';
  if (kind === 'third_order') return '云端处于第三种顺序（既非原序也非目标）';
  if (kind === 'cloud_drifted_after_verify') return '云端曾核验一致，但之后在外部再次变动';
  if (kind === 'readback_failed') return '调整请求已发出，但回读结果不完整（待核验）';
  return '云端顺序与待核验目标不一致';
}

function buildApplyScopeLead(p) {
  const cs = p.change_summary || {};
  const inc = p.incremental_info || {};
  const movedCount = Number(p.moved_count || 0);
  const lockCount = Object.keys(p.locked_positions || {}).length;
  const insertedDetails = Array.isArray(inc.inserted_details) ? inc.inserted_details : [];

  if (movedCount === 0) {
    return {
      warn: false,
      text: '与读取顺序相同（0 首变动）。确认时将重新核对云端，一致后校准本地记录。',
    };
  }
  if (p.mode === 'incremental_insert' && insertedDetails.length > 0) {
    const posText = insertedDetails.slice(0, 5).map(d => `#${d.new_pos}`).join('、')
      + (insertedDetails.length > 5 ? ' 等' : '');
    const oldCount = Number(cs.old_tracks_count ?? Math.max(0, p.count - insertedDetails.length));
    if (cs.old_order_preserved_vs_current) {
      return {
        warn: false,
        text: `新增 ${insertedDetails.length} 首，拟分别放入第 ${posText} 位；其余 ${oldCount} 首老歌相对顺序保持不变。`,
      };
    }
    const srcText = inc.order_source === 'history' ? '上次整理顺序' : '锁位优先规则';
    return {
      warn: true,
      text: `新增 ${insertedDetails.length} 首（拟放第 ${posText} 位），并按「${srcText}」调整老歌顺序（共 ${movedCount} 首位置变动，含 ${lockCount} 首锁定）。`,
    };
  }
  return {
    warn: true,
    text: `本次将按「${p.mode_label}」重排整张歌单（共 ${p.count} 首，${movedCount} 首位置变动），老歌原有相对顺序会改变。`,
  };
}

function buildApplyMovesHtml(p) {
  const cs = p.change_summary || {};
  const moves = Array.isArray(cs.sample_moves) ? cs.sample_moves : [];
  if (!moves.length) return '';
  const items = moves.slice(0, 4).map(m => {
    const tag = m.is_new ? '<span class="badge new-tag" style="margin-right:5px;padding:1px 6px;font-size:10.5px;">新歌</span>' : '';
    const lockTag = m.is_locked ? ' 🔒' : '';
    const nbParts = [];
    if (m.prev_title) nbParts.push(`前接《${escapeHtml(m.prev_title)}》`);
    if (m.next_title) nbParts.push(`后接《${escapeHtml(m.next_title)}》`);
    const nb = nbParts.length ? `（${nbParts.join(' · ')}）` : '';
    return `<div>• ${tag}<strong>《${escapeHtml(m.title)}》</strong>${lockTag}：原 #${m.orig_pos} → <strong>#${m.new_pos}</strong>${nb}</div>`;
  }).join('');
  const extra = Number(p.moved_count || 0) > moves.length
    ? `<div style="color:var(--muted);font-size:11.5px;margin-top:3px;">……另含其余变动曲目，均与当前预览表逐首一致。</div>`
    : '';
  return `<div class="apply-moves-list">${items}${extra}</div>`;
}

function currentRecovery(ctx) {
  return ctx && state.recovery === ctx && state.preview === ctx.preview
    && state.currentDirid === ctx.dirid && ctx.preview.operation_id === ctx.previewId
    && state.status?.auth?.musicid === ctx.account;
}

function showRecovery(ctx, result) {
  ctx.operation_id = result.operation_id;
  ctx.conflict_token = result.conflict_token;
  const diff = result.cloud_diff || {};
  const positions = (diff.changed_positions || []).map(item => {
    const titles = [item.previous, item.title || '此位置已无曲目', item.next]
      .filter(Boolean).map(escapeHtml).join(' → ');
    return `<div>第 ${Number(item.position)} 位及邻曲 · ${titles}</div>`;
  }).join('');
  const snap = result.snapshot_id ? `<p>已保留写前快照 <code>${escapeHtml(result.snapshot_id)}</code></p>` : '';
  setInlineError('recoverInlineError', '');
  document.getElementById('recoverSummary').innerHTML = `
    <strong>「${escapeHtml(diff.playlist_title || ctx.preview.title)}」 · ${escapeHtml(conflictKindLabel(result.conflict_kind))}</strong>
    <p>${escapeHtml(result.message)}</p>
    <p>云端共 ${Number(diff.live_count)} 首，较目标新增 ${Number(diff.added_count)} 首、移除 ${Number(diff.removed_count)} 首。</p>
    <div style="max-height:28vh;overflow:auto">${positions}</div>${snap}
    <p>解除暂停后可重新预览。此次操作不会重试或修改云端。</p>`;
  document.getElementById('recoverModal').style.display = 'flex';
}

export async function openApplyModal() {
  const p = state.preview;
  if (!p || p.dirid !== state.currentDirid || document.getElementById('applyBtn').disabled) return;
  if (p.pending) {
    const applyBtn = document.getElementById('applyBtn');
    const ctx = { preview: p, dirid: p.dirid, previewId: p.operation_id, account: state.status?.auth?.musicid };
    state.recovery = ctx;
    const prevBtnText = applyBtn.textContent;
    applyBtn.disabled = true;
    applyBtn.textContent = '正在只读核验云端...';
    try {
      const result = await api(`/api/playlists/${p.dirid}/recover`, {
        method: 'POST', body: JSON.stringify({ preview_id: ctx.previewId }),
      });
      if (!currentRecovery(ctx)) return;
      if (result.ok) {
        delete _pendingDetailByDirid[p.dirid];
        showToast(result.message, false);
        showPostApplyBanner({ message: result.message, snapshotId: result.snapshot_id || '' });
        if (state.preview === p) await _callbacks.reloadCurrentPlaylist(false);
        return;
      }
      renderPendingWriteBanner(p, result.message);
      if (result.can_dismiss) {
        showRecovery(ctx, result);
        return;
      }
      showToast(result.message, true);
    } catch (err) {
      if (!currentRecovery(ctx)) return;
      renderPendingWriteBanner(p, `只读核验失败：${err.message}`);
      showToast(err.message, true);
    } finally {
      if (currentRecovery(ctx)) {
        applyBtn.disabled = false;
        applyBtn.textContent = prevBtnText;
      }
    }
    return;
  }
  confirmedPreview = p;
  setInlineError('applyInlineError', '');
  const scope = buildApplyScopeLead(p);
  const movesHtml = buildApplyMovesHtml(p);
  const lockCount = Object.keys(p.locked_positions || {}).length;
  const isDemo = Boolean(state.status && state.status.demo_mode);
  const favNote = p.is_favorites
    ? '<br/>• ♥ 当前目标为系统红心歌单「我喜欢」，写回同样享受全量校验 + 自动快照保护。'
    : '';
  const demoNote = isDemo
    ? '<div class="demo-modal-note">✨ <strong>体验沙盒演练提示：</strong>确认后仅在本地临时隔离沙盒演练写回与快照生成，绝不触碰真实 QQ 音乐账号；随后可在「历史快照 / 还原」体验还原预览。</div>'
    : '';
  document.getElementById('applySummary').innerHTML = `
    <div class="apply-scope-lead${scope.warn ? ' warn-scope' : ''}">${escapeHtml(scope.text)}</div>
    <div>歌单：<strong>「${escapeHtml(p.title)}」</strong>（共 ${p.count} 首 · ${escapeHtml(p.mode_label)} · 锁定 ${lockCount} 首）</div>
    <div>• 顺滑度参考：<strong>${p.score_before.toFixed(3)} → ${p.score_after.toFixed(3)}</strong>（最弱接缝 <strong>${p.min_seam_before.toFixed(3)} → ${p.min_seam_after.toFixed(3)}</strong>）</div>
    ${movesHtml}
    • ① 写前实时重拉云端，断言曲目总数、ID、类型与出现次数 100% 匹配；<br/>
    • ② 写前自动在 <code>snapshots/</code> 落盘完整原序 JSON 快照（快照仅恢复仍存在曲目的顺序，无法找回已删除的歌曲）；<br/>
    • ③ 写后自动回读逐首校验，若遇断网/超时将暂停本单写入并支持只读核验恢复。${favNote}${demoNote}
  `;
  const confirmBtn = document.getElementById('confirmApplyBtn');
  confirmBtn.textContent = Number(p.moved_count || 0) === 0
    ? '确认校准本地记录（0 次云端改写）'
    : '确认写入云端（自动备份快照）';
  document.getElementById('applyModal').style.display = 'flex';
}

export async function executeApply() {
  const p = state.preview;
  if (!p || confirmedPreview !== p || p.dirid !== state.currentDirid) return;
  const btn = document.getElementById('confirmApplyBtn');
  const cancelBtn = document.getElementById('cancelApplyBtn');
  const closeBtn = document.getElementById('closeApplyModalBtn');
  if (btn.disabled) return;
  setInlineError('applyInlineError', '');
  btn.disabled = true;
  if (cancelBtn) cancelBtn.disabled = true;
  if (closeBtn) closeBtn.disabled = true;
  btn.textContent = '正在校验云端并备份快照...';
  try {
    const ticket = queueTicket(p.dirid);
    const res = await api(`/api/playlists/${p.dirid}/apply`, {
      method: 'POST',
      body: JSON.stringify({
        mode: p.mode,
        ordered_indices: p.ordered_indices,
        score_before: p.score_before,
        score_after: p.score_after,
        operation_id: p.operation_id,
      }),
    });
    closeModal('applyModal');
    showToast(res.message + (res.snapshot_id ? `（快照：${res.snapshot_id}）` : ''), !res.ok);
    if (state.preview !== p || p.dirid !== state.currentDirid) return;
    if (res.replay) {
      await _callbacks.reloadCurrentPlaylist(false);
      return;
    }
    if (!res.ok) {
      p.pending = true;
      document.getElementById('applyBtn').textContent = '只读核验上次操作';
      renderPendingWriteBanner(p, res.message);
      return;
    }
    delete _pendingDetailByDirid[p.dirid];
    renderPendingWriteBanner(null);
    showPostApplyBanner({ message: res.message, snapshotId: res.snapshot_id || '' });
    state.lockedPositions = {};
    state.newTopCount = 0;
    delete state.diffsByDirid[p.dirid];
    const refreshed = await _callbacks.reloadCurrentPlaylist(false);
    if (refreshed === false || state.currentDirid !== p.dirid) return;
    const current = state.preview;
    const catalogReady = await _callbacks.loadPlaylists();
    if (!res.details_stale && refreshed && catalogReady && current === state.preview && typeof _callbacks.onPlaylistApplied === 'function') {
      await _callbacks.onPlaylistApplied(p.dirid, p.title, ticket);
    }
  } catch (err) {
    setInlineError('applyInlineError', `写入未完成：${err.message}`);
    showToast(err.message, true);
    if (err.status === 401) {
      closeModal('applyModal');
      openAuthModal({ autoStartQr: true });
    }
  } finally {
    btn.disabled = false;
    if (cancelBtn) cancelBtn.disabled = false;
    if (closeBtn) closeBtn.disabled = false;
    btn.textContent = '确认写入云端（自动备份快照）';
  }
}

export async function confirmDismissRecover() {
  const ctx = state.recovery;
  if (!currentRecovery(ctx) || !ctx.conflict_token || !ctx.operation_id) {
    closeModal('recoverModal');
    return;
  }
  const btn = document.getElementById('confirmDismissRecoverBtn');
  if (btn.disabled) return;
  setInlineError('recoverInlineError', '');
  btn.disabled = true;
  btn.textContent = '正在解除暂停...';
  try {
    const res = await api(`/api/playlists/${ctx.dirid}/recover`, {
      method: 'POST',
      body: JSON.stringify({
        acknowledge_conflict: true,
        preview_id: ctx.previewId,
        operation_id: ctx.operation_id,
        conflict_token: ctx.conflict_token || '',
      }),
    });
    if (!currentRecovery(ctx)) return;
    if (!res.ok) {
      if (res.conflict_changed && res.can_dismiss) {
        // Cloud changed after the user looked: keep paused and show the NEW difference.
        showRecovery(ctx, res);
      }
      setInlineError('recoverInlineError', res.message || '未能解除暂停，请稍后重试。');
      showToast(res.message, true);
      return;
    }
    delete _pendingDetailByDirid[ctx.dirid];
    closeModal('recoverModal');
    showToast(res.message, false);
    if (state.currentDirid === ctx.dirid) {
      await _callbacks.reloadCurrentPlaylist(true);
    }
  } catch (err) {
    if (!currentRecovery(ctx)) return;
    setInlineError('recoverInlineError', `解除暂停失败：${err.message}`);
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = '确认解除暂停并重新加载（不自动重试）';
  }
}

let undoRequestSeq = 0;
let snapshotsListSeq = 0;

export async function openSnapshotsModal() {
  pendingUndoPreview = null;
  undoRequestSeq += 1; // drop any in-flight preview from a previous open
  const listSeq = ++snapshotsListSeq;
  const modal = document.getElementById('snapshotsModal');
  modal.style.display = 'flex';
  const body = document.getElementById('snapshotsBody');
  body.innerHTML = '<div style="padding:14px;color:var(--muted);">正在读取本地快照...</div>';
  try {
    const data = await api('/api/snapshots');
    if (listSeq !== snapshotsListSeq || modal.style.display === 'none') return;
    const snaps = data.snapshots || [];
    const damagedBanner = data.damaged_count
      ? `<div class="inline-error-box" style="margin-bottom:12px;">⚠ 检测到 ${data.damaged_count} 份历史快照文件损坏或版本不兼容，已自动跳过，其余可读快照如下。</div>`
      : '';
    if (!snaps.length) {
      body.innerHTML = `${damagedBanner}<div style="padding:20px;text-align:center;">暂无历史快照记录（写入任意歌单顺序前都会自动保存一份快照）。</div>`;
      return;
    }
    body.innerHTML = `
      ${damagedBanner}
      <div id="undoPreviewContainer"></div>
      <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px;flex-wrap:wrap;">
        <label style="display:inline-flex;align-items:center;gap:7px;font-size:12.5px;color:var(--ink-2);cursor:pointer;">
          <input type="checkbox" id="undoAllowDiffCheck" />
          <span>允许差异还原（若快照后增删过歌，新增曲目置顶并还原其余老歌顺序；已删除的歌曲无法找回）</span>
        </label>
      </div>
      <div style="overflow-x:auto;">
        <table class="tracks">
          <thead><tr><th>快照 ID</th><th>歌单</th><th>模式</th><th>顺滑度</th><th>时间</th><th>操作</th></tr></thead>
          <tbody>
            ${snaps.map(s => `
              <tr>
                <td style="font-family:monospace;font-size:11.5px;color:var(--blue);">${escapeHtml(s.snapshot_id)}</td>
                <td><strong>${escapeHtml(s.playlist_title)}</strong> <span class="genre-sub">(${s.track_count}首)</span></td>
                <td>${escapeHtml(modeLabelById(s.mode))}</td>
                <td>${s.score_before.toFixed(3)} → ${s.score_after.toFixed(3)}</td>
                <td style="font-size:11.5px;color:var(--muted);">${escapeHtml(s.created_at)}</td>
                <td>${s.read_only
                  ? `<span class="badge" title="${escapeHtml(s.read_only_reason || '归属不明 · 仅只读查看')}">归属不明 · 仅只读</span>`
                  : `<button class="btn sm danger" type="button" onclick="undoSnapshot('${escapeHtml(s.snapshot_id)}')">预览并还原</button>`}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>`;
  } catch (err) {
    if (listSeq !== snapshotsListSeq || modal.style.display === 'none') return;
    body.innerHTML = `
      <div class="inline-error-box">读取历史快照失败：${escapeHtml(err.message)}</div>
      <button class="btn sm soft-emerald" type="button" onclick="openSnapshotsModal()">重试读取</button>`;
  }
}

export async function undoSnapshot(snapshotId) {
  const allowDiffEl = document.getElementById('undoAllowDiffCheck');
  const allowDiff = Boolean(allowDiffEl && allowDiffEl.checked);
  const box = document.getElementById('undoPreviewContainer');
  const seq = ++undoRequestSeq;
  pendingUndoPreview = null;
  if (box) {
    box.innerHTML = '<div class="undo-preview-box">正在实时拉取云端曲序并生成还原差异预览...</div>';
  }
  try {
    const base = '/api/snapshots/' + encodeURIComponent(snapshotId);
    const preview = await api(base + '/preview', {
      method: 'POST', body: JSON.stringify({ allow_diff: allowDiff }),
    });
    // A newer preview, a re-open or a close happened meanwhile: never show/confirm a stale one.
    if (seq !== undoRequestSeq || document.getElementById('snapshotsModal').style.display === 'none') return;
    pendingUndoPreview = { snapshotId, allowDiff, operation_id: preview.operation_id };
    const listTitles = (items) => items.map(t => `《${escapeHtml(t.title)}》`).join('、');
    const addedHtml = (preview.added_tracks && preview.added_tracks.length)
      ? `<br/>• <strong>新增曲目（将置顶，共 ${preview.added_count} 首）：</strong>${listTitles(preview.added_tracks)}`
      : '';
    const removedHtml = (preview.removed_tracks && preview.removed_tracks.length)
      ? `<br/>• <strong>已移除曲目（共 ${preview.removed_count} 首，无法找回）：</strong>${listTitles(preview.removed_tracks)}`
      : '';
    const titles = preview.titles || [];
    const totalCount = Number(preview.total || titles.length);
    const head = escapeHtml(titles.slice(0, 10).join(' → '));
    const fullList = titles.length > 10
      ? ` …<details style="margin-top:4px;"><summary>展开全部 ${titles.length} 首还原后顺序</summary><ol style="margin:6px 0 0 18px;">${titles.map(t => `<li>${escapeHtml(t)}</li>`).join('')}</ol></details>`
      : '';
    if (box) {
      box.innerHTML = `
        <div class="undo-preview-box">
          <strong>还原前差异预览 · 「${escapeHtml(preview.playlist_title || '未命名歌单')}」（共 ${totalCount} 首 · 快照 ${escapeHtml(snapshotId)}）</strong><br/>
          • ${escapeHtml(preview.message)}${addedHtml}${removedHtml}<br/>
          • <strong>边界说明：</strong>还原操作前也会先自动保存一份当前顺序的新快照；快照仅能恢复仍存在曲目的顺序，无法找回已删除歌曲。<br/>
          • <strong>还原后顺序预览：</strong>${head}${fullList}
          <div id="undoInlineError" class="inline-error-box" style="display:none;margin-top:10px;margin-bottom:0;" role="alert"></div>
          <div class="undo-preview-actions">
            <button class="btn sm" type="button" onclick="cancelUndoPreview()">取消</button>
            <button class="btn sm danger" type="button" id="confirmUndoBtn" onclick="confirmUndoSnapshot()">确认还原并备份当前顺序</button>
          </div>
        </div>`;
      box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  } catch (err) {
    if (seq !== undoRequestSeq || document.getElementById('snapshotsModal').style.display === 'none') return;
    if (box) {
      box.innerHTML = `<div class="inline-error-box">无法预览还原：${escapeHtml(err.message)}</div>`;
    }
    showToast(err.message, true);
    if (err.status === 401) {
      closeModal('snapshotsModal');
      openAuthModal({ autoStartQr: true });
    }
  }
}

export function cancelUndoPreview() {
  pendingUndoPreview = null;
  undoRequestSeq += 1;
  const box = document.getElementById('undoPreviewContainer');
  if (box) box.innerHTML = '';
}

export async function confirmUndoSnapshot() {
  if (!pendingUndoPreview) return;
  const { snapshotId, allowDiff, operation_id } = pendingUndoPreview;
  const previous = state.preview;
  const btn = document.getElementById('confirmUndoBtn');
  if (btn && btn.disabled) return;
  setInlineError('undoInlineError', '');
  if (btn) {
    btn.disabled = true;
    btn.textContent = '正在备份并还原...';
  }
  try {
    const base = '/api/snapshots/' + encodeURIComponent(snapshotId);
    const res = await api(base + '/undo', {
      method: 'POST',
      body: JSON.stringify({ allow_diff: allowDiff, operation_id }),
    });
    pendingUndoPreview = null;
    showToast(res.message, !res.ok);
    if (!res.ok) {
      if (state.preview === previous && previous?.dirid === res.dirid) {
        state.preview.operation_id = operation_id;
        state.preview.pending = true;
        document.getElementById('applyBtn').textContent = '只读核验上次操作';
        renderPendingWriteBanner(state.preview, res.message);
      }
      cancelUndoPreview();
      return;
    }
    closeModal('snapshotsModal');
    showPostApplyBanner({ message: res.message, snapshotId: res.snapshot_id || '', isUndo: true });
    if (state.currentDirid !== null) await _callbacks.reloadCurrentPlaylist(false);
  } catch (err) {
    setInlineError('undoInlineError', `还原未完成：${err.message}`);
    showToast(err.message, true);
    if (err.status === 401) {
      closeModal('snapshotsModal');
      openAuthModal({ autoStartQr: true });
    }
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = '确认还原并备份当前顺序';
    }
  }
}
