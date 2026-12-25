/** Writeback Confirmation, Conflict Recovery, and Snapshots / Undo modals. */

import { api, closeModal, escapeHtml, showToast, state } from './api.js';
import { openCompareModal, openProofModal } from './proof_modal.js';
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
let pendingRecoverContext = null;
let pendingUndoPreview = null;

function conflictKindLabel(kind) {
  if (kind === 'still_source') return '云端仍是原始顺序（未生效或发送前中断）';
  if (kind === 'third_order') return '云端处于第三种顺序（既非原序也非目标）';
  if (kind === 'cloud_drifted_after_verify') return '云端曾核验一致，但之后在外部再次变动';
  return '云端顺序与待核验目标不一致';
}

export async function openApplyModal() {
  const p = state.preview;
  if (!p || p.dirid !== state.currentDirid || document.getElementById('applyBtn').disabled) return;
  if (p.pending) {
    try {
      const result = await api(`/api/playlists/${p.dirid}/recover`, { method: 'POST', body: '{}' });
      if (result.ok) {
        showToast(result.message, false);
        if (state.preview === p) await _callbacks.reloadCurrentPlaylist(false);
        return;
      }
      if (result.can_dismiss) {
        pendingRecoverContext = { dirid: p.dirid, operation_id: result.operation_id };
        const diff = result.cloud_diff || {};
        const snapLine = result.snapshot_id
          ? `<br/>• 已保留写前快照：<code>${escapeHtml(result.snapshot_id)}</code>（解除暂停后可在「历史快照 / 还原」中预览还原）`
          : '';
        document.getElementById('recoverSummary').innerHTML = `
          <strong>冲突类型：</strong>${escapeHtml(conflictKindLabel(result.conflict_kind))}<br/>
          • ${escapeHtml(result.message)}<br/>
          • 当前云端共 <strong>${diff.live_count ?? '-'}</strong> 首（较确认目标新增 ${diff.added_count ?? 0} 首、移除 ${diff.removed_count ?? 0} 首、位移 ${diff.moved_positions ?? 0} 处）${snapLine}<br/>
          • <strong>安全保证：</strong>解除暂停<strong>绝不会</strong>自动重试或修改云端，仅恢复本歌单的只读刷新与重新预览。
        `;
        document.getElementById('recoverModal').style.display = 'flex';
        return;
      }
      showToast(result.message, true);
    } catch (err) { showToast(err.message, true); }
    return;
  }
  confirmedPreview = p;
  const isDemo = Boolean(state.status && state.status.demo_mode);
  const favNote = p.is_favorites
    ? '<br/>• ♥ 当前目标为系统红心歌单「我喜欢」，写回同样享受全量校验 + 自动快照保护，放心操作。'
    : '';
  const demoNote = isDemo
    ? '<div class="demo-modal-note">✨ <strong>体验沙盒演练提示：</strong>点击下方确认后，将在临时隔离沙盒中真实演练 4 道安全锁写回并生成历史快照，绝不触碰任何真实 QQ 音乐账号；你可紧接着点右上角「历史快照 / 还原」亲自体验一键无损还原。</div>'
    : '';
  document.getElementById('applySummary').innerHTML = `
    即将把歌单 <strong>「${escapeHtml(p.title)}」</strong>（共 ${p.count} 首）按 <strong>${escapeHtml(p.mode_label)}</strong> 原地同步到 QQ 音乐云端：<br/>
    • 顺滑度变化：<strong>${p.score_before.toFixed(3)} → ${p.score_after.toFixed(3)}</strong>（最弱接缝 <strong>${p.min_seam_before.toFixed(3)} → ${p.min_seam_after.toFixed(3)}</strong>）<br/>
    • 已锁定 ${Object.keys(p.locked_positions).length} 首，使用这次预览的曲序。<br/>
    • ① 写回前强制实时重拉云端，断言曲目总数与多重集 100% 严格一致；<br/>
    • ② 写回前自动在 <code>snapshots/</code> 落盘完整原顺序 JSON 快照；<br/>
    • ③ 写回后延迟回读云端逐首校验，随时可在右上角「历史快照 / 还原」一键无损恢复。${favNote}${demoNote}
  `;
  document.getElementById('applyModal').style.display = 'flex';
}

export async function executeApply() {
  const p = state.preview;
  if (!p || confirmedPreview !== p || p.dirid !== state.currentDirid) return;
  const btn = document.getElementById('confirmApplyBtn');
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = '正在备份并同步...';
  try {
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
      return;
    }
    state.lockedPositions = {};
    delete state.diffsByDirid[p.dirid];
    await _callbacks.refreshPreview();
    await _callbacks.loadPlaylists();
    if (res.ok && typeof _callbacks.onPlaylistApplied === 'function') {
      await _callbacks.onPlaylistApplied(p.dirid, p.title);
    }
  } catch (err) {
    showToast(err.message, true);
    if (err.status === 401) {
      closeModal('applyModal');
      openAuthModal({ autoStartQr: true });
    }
  } finally {
    btn.disabled = false;
    btn.textContent = '确认同步（自动备份快照）';
  }
}

export async function confirmDismissRecover() {
  if (!pendingRecoverContext) return;
  const ctx = pendingRecoverContext;
  const btn = document.getElementById('confirmDismissRecoverBtn');
  if (btn.disabled) return;
  btn.disabled = true;
  try {
    const res = await api(`/api/playlists/${ctx.dirid}/recover`, {
      method: 'POST',
      body: JSON.stringify({ acknowledge_conflict: true, operation_id: ctx.operation_id }),
    });
    closeModal('recoverModal');
    pendingRecoverContext = null;
    showToast(res.message, !res.ok);
    if (res.ok && state.currentDirid === ctx.dirid) {
      await _callbacks.reloadCurrentPlaylist(true);
    }
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
  }
}

export async function openSnapshotsModal() {
  pendingUndoPreview = null;
  document.getElementById('snapshotsModal').style.display = 'flex';
  const body = document.getElementById('snapshotsBody');
  body.innerHTML = '正在读取本地快照...';
  try {
    const data = await api('/api/snapshots');
    const snaps = data.snapshots || [];
    if (data.damaged_count) showToast('部分历史快照损坏，已跳过。', true);
    if (!snaps.length) {
      body.innerHTML = '<div style="padding:20px;text-align:center;">暂无历史快照记录（同步任意歌单后会自动保存）。</div>';
      return;
    }
    body.innerHTML = `
      <div id="undoPreviewContainer"></div>
      <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px;flex-wrap:wrap;">
        <label style="display:inline-flex;align-items:center;gap:7px;font-size:12.5px;color:var(--ink-2);cursor:pointer;">
          <input type="checkbox" id="undoAllowDiffCheck" />
          <span>允许差异还原（若快照后增删过歌，新增曲目置顶并还原其余老歌顺序；已删除的歌曲无法找回）</span>
        </label>
      </div>
      <table class="tracks">
        <thead><tr><th>快照 ID</th><th>歌单</th><th>模式</th><th>顺滑度</th><th>时间</th><th>操作</th></tr></thead>
        <tbody>
          ${snaps.map(s => `
            <tr>
              <td style="font-family:monospace;font-size:11.5px;color:var(--blue);">${escapeHtml(s.snapshot_id)}</td>
              <td><strong>${escapeHtml(s.playlist_title)}</strong> <span class="genre-sub">(${s.track_count}首)</span></td>
              <td>${escapeHtml(s.mode)}</td>
              <td>${s.score_before.toFixed(3)} → ${s.score_after.toFixed(3)}</td>
              <td style="font-size:11.5px;color:var(--muted);">${escapeHtml(s.created_at)}</td>
              <td>${s.read_only
                ? `<span class="badge" title="${escapeHtml(s.read_only_reason || '归属不明 · 仅只读查看')}">归属不明 · 仅只读</span>`
                : `<button class="btn sm danger" onclick="undoSnapshot('${escapeHtml(s.snapshot_id)}')">预览并还原</button>`}</td>
            </tr>
          `).join('')}
        </tbody>
      </table>`;
  } catch (err) {
    body.innerHTML = `<div style="color:var(--rose);">${escapeHtml(err.message)}</div>`;
  }
}

export async function undoSnapshot(snapshotId) {
  const allowDiffEl = document.getElementById('undoAllowDiffCheck');
  const allowDiff = Boolean(allowDiffEl && allowDiffEl.checked);
  try {
    const base = '/api/snapshots/' + encodeURIComponent(snapshotId);
    const preview = await api(base + '/preview', {
      method: 'POST', body: JSON.stringify({ allow_diff: allowDiff }),
    });
    pendingUndoPreview = { snapshotId, allowDiff, operation_id: preview.operation_id };
    const box = document.getElementById('undoPreviewContainer');
    const addedHtml = (preview.added_tracks && preview.added_tracks.length)
      ? `<br/>• <strong>新增曲目（将置顶，共 ${preview.added_count} 首）：</strong>${preview.added_tracks.slice(0, 6).map(t => `《${escapeHtml(t.title)}》`).join('、')}`
      : '';
    const removedHtml = (preview.removed_tracks && preview.removed_tracks.length)
      ? `<br/>• <strong>已移除曲目（共 ${preview.removed_count} 首，无法找回）：</strong>${preview.removed_tracks.slice(0, 6).map(t => `《${escapeHtml(t.title)}》`).join('、')}`
      : '';
    if (box) {
      box.innerHTML = `
        <div class="undo-preview-box">
          <strong>还原前差异预览（快照 ${escapeHtml(snapshotId)}）</strong><br/>
          • ${escapeHtml(preview.message)}${addedHtml}${removedHtml}<br/>
          • <strong>还原后顺序预览：</strong>${escapeHtml((preview.titles || []).slice(0, 10).join(' → '))}${(preview.titles || []).length > 10 ? ' …' : ''}
          <div class="undo-preview-actions">
            <button class="btn sm" type="button" onclick="cancelUndoPreview()">取消</button>
            <button class="btn sm danger" type="button" id="confirmUndoBtn" onclick="confirmUndoSnapshot()">确认还原并备份当前顺序</button>
          </div>
        </div>`;
      box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  } catch (err) {
    showToast(err.message, true);
    if (err.status === 401) {
      closeModal('snapshotsModal');
      openAuthModal({ autoStartQr: true });
    }
  }
}

export function cancelUndoPreview() {
  pendingUndoPreview = null;
  const box = document.getElementById('undoPreviewContainer');
  if (box) box.innerHTML = '';
}

export async function confirmUndoSnapshot() {
  if (!pendingUndoPreview) return;
  const { snapshotId, allowDiff, operation_id } = pendingUndoPreview;
  const btn = document.getElementById('confirmUndoBtn');
  if (btn && btn.disabled) return;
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
      if (state.preview?.dirid === res.dirid) {
        state.preview.pending = true;
        document.getElementById('applyBtn').textContent = '只读核验上次操作';
      }
      cancelUndoPreview();
      return;
    }
    closeModal('snapshotsModal');
    if (state.currentDirid !== null) await _callbacks.reloadCurrentPlaylist(false);
  } catch (err) {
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
