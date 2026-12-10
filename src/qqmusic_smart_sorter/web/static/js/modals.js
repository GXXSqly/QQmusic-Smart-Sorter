/** Modals: Health Check, Compare 6 Modes, Apply Confirmation, and Snapshots / Undo. */

import { api, closeModal, coverThumbHtml, escapeHtml, showToast, state, versionPillHtml } from './api.js';
import { openAuthModal } from './qr_auth.js';

let _callbacks = {
  refreshPreview: async () => {},
  loadPlaylists: async () => {},
  reloadCurrentPlaylist: async () => {},
  onPlaylistApplied: async () => {},
};

export function configureModalCallbacks(cbs) {
  _callbacks = { ..._callbacks, ...cbs };
}

export async function openHealthModal() {
  if (state.currentDirid === null) return;
  document.getElementById('healthModal').style.display = 'flex';
  const body = document.getElementById('healthBody');
  body.innerHTML = '<div style="color:var(--muted);padding:14px;">正在体检当前歌单...</div>';
  try {
    const h = await api(`/api/playlists/${state.currentDirid}/health`);
    const gradeWarn = h.health_grade !== '非常健康' ? ' warn' : '';

    const exactHtml = h.exact_duplicates.length
      ? h.exact_duplicates.map(d => `
          <div class="health-item">
            <div class="song-cell">
              ${coverThumbHtml(d.cover_url)}
              <div>
                <div class="song-title">${escapeHtml(d.title)}</div>
                <div class="song-meta">${escapeHtml(d.singers.join(' / '))}</div>
              </div>
            </div>
            <span class="badge new-tag">重复出现在第 ${d.positions.map(p => '#' + p).join('、')} 位</span>
          </div>`).join('')
      : '<div class="health-empty">✓ 未发现完全相同的重复歌曲。</div>';

    const titleDupHtml = h.title_duplicates.length
      ? h.title_duplicates.map(g => `
          <div class="health-item" style="flex-direction:column;align-items:stretch;gap:8px;">
            <div style="font-size:12.5px;font-weight:700;color:#78230b;">疑似同一首歌收录了 ${g.entries.length} 个版本：</div>
            ${g.entries.map(e => `
              <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding-left:6px;">
                <div class="song-cell">
                  ${coverThumbHtml(e.cover_url)}
                  <div>
                    <div class="song-title">#${e.pos} ${escapeHtml(e.title)}${versionPillHtml(e.version_type, e.version_label)}</div>
                    <div class="song-meta">${escapeHtml(e.singers.join(' / '))}${e.album ? ' · 《' + escapeHtml(e.album) + '》' : ''}</div>
                  </div>
                </div>
              </div>`).join('')}
          </div>`).join('')
      : '<div class="health-empty">✓ 未发现同名不同版本重复收录。</div>';

    const nonOrigHtml = h.non_original_tracks.length
      ? h.non_original_tracks.map(t => `
          <div class="health-item">
            <div class="song-cell">
              ${coverThumbHtml(t.cover_url)}
              <div>
                <div class="song-title">#${t.pos} ${escapeHtml(t.title)}${versionPillHtml(t.version_type, t.version_label)}</div>
                <div class="song-meta">${escapeHtml(t.singers.join(' / '))}${t.album ? ' · 《' + escapeHtml(t.album) + '》' : ''}</div>
              </div>
            </div>
          </div>`).join('')
      : '<div class="health-empty">✓ 全部曲目均为干净的「★ 原唱」版本！</div>';

    const outlierHtml = h.outlier_tracks.length
      ? h.outlier_tracks.map(t => `
          <div class="health-item">
            <div class="song-cell" style="flex:1;min-width:220px;">
              ${coverThumbHtml(t.cover_url)}
              <div>
                <div class="song-title">#${t.pos} ${escapeHtml(t.title)}</div>
                <div class="song-meta">${escapeHtml(t.singers.join(' / '))} · ${escapeHtml(t.sub_genre || t.primary_genre)}</div>
                <div style="font-size:12px;color:#78230b;margin-top:4px;">${escapeHtml(t.reason)}</div>
              </div>
            </div>
            <span class="seam-chip low" title="与歌单内最相近 3 首歌的平均融合契合度">契合度 ${t.compatibility.toFixed(3)}</span>
          </div>`).join('')
      : '<div class="health-empty">✓ 歌单整体风格统一，没有明显突兀跳戏的离群歌曲。</div>';

    body.innerHTML = `
      <div class="health-summary">
        <div class="health-head-row">
          <div>
            <div class="health-grade${gradeWarn}">歌单「${escapeHtml(h.title)}」· ${escapeHtml(h.health_grade)}</div>
            <div style="font-size:12.5px;color:var(--muted);margin-top:4px;">${escapeHtml(h.summary_text)}</div>
          </div>
          <span class="badge tracked">原唱占比 ${h.original_count}/${h.total_tracks}</span>
        </div>
        <div class="health-stats">
          <div class="health-stat">
            <div class="health-stat-num${h.exact_duplicates.length ? ' alert' : ''}">${h.exact_duplicates.length}</div>
            <div class="health-stat-label">完全重复</div>
          </div>
          <div class="health-stat">
            <div class="health-stat-num${h.title_duplicates.length ? ' alert' : ''}">${h.title_duplicates.length}</div>
            <div class="health-stat-label">同名多版本</div>
          </div>
          <div class="health-stat">
            <div class="health-stat-num">${h.non_original_count}</div>
            <div class="health-stat-label">非原唱版本</div>
          </div>
          <div class="health-stat">
            <div class="health-stat-num${h.outlier_tracks.length ? ' alert' : ''}">${h.outlier_tracks.length}</div>
            <div class="health-stat-label">风格离群曲目</div>
          </div>
        </div>
      </div>

      <div class="health-section">
        <div class="health-section-title">1. 完全重复曲目检查</div>
        <div class="health-list">${exactHtml}</div>
      </div>
      <div class="health-section">
        <div class="health-section-title">2. 同名不同版本核对（如原版 + 翻唱 / Live）</div>
        <div class="health-list">${titleDupHtml}</div>
      </div>
      <div class="health-section">
        <div class="health-section-title">3. 非原唱版本清点（翻唱 / Live / Remix / 伴奏）</div>
        <div class="health-list">${nonOrigHtml}</div>
      </div>
      <div class="health-section">
        <div class="health-section-title">4. 最易跳戏的风格离群曲目（契合度偏低）</div>
        <div class="health-list">${outlierHtml}</div>
      </div>`;
  } catch (err) {
    body.innerHTML = `<div style="color:var(--rose);">${escapeHtml(err.message)}</div>`;
  }
}

export async function openCompareModal() {
  if (state.currentDirid === null) return;
  document.getElementById('compareModal').style.display = 'flex';
  document.getElementById('compareBody').innerHTML = '<div style="color:var(--muted);padding:14px;">正在毫秒级计算 6 种模式...</div>';
  try {
    const data = await api(`/api/playlists/${state.currentDirid}/compare`, {
      method: 'POST',
      body: JSON.stringify({ locked_positions: state.lockedPositions, shuffle_seed: state.shuffleSeed }),
    });
    document.getElementById('compareBody').innerHTML = `
      <table class="tracks">
        <thead>
          <tr><th>模式</th><th>顺滑度 (排前→排后)</th><th>最弱接缝</th><th>尾→首循环</th><th>曲序骨架（首 / 中 / 尾）</th><th></th></tr>
        </thead>
        <tbody>
          ${data.comparisons.map(c => `
            <tr>
              <td><div style="font-weight:700;color:var(--ink);">${escapeHtml(c.label)}</div><div class="genre-sub">${c.mode}${c.block_count ? ` · ${c.block_count} 个区块` : ''}${c.loop_closure ? ' · 🔁 闭环' : ''}</div></td>
              <td>${c.score_before.toFixed(3)} → <strong>${c.score_after.toFixed(3)}</strong> <span class="kpi-delta-pill ${c.delta_pct >= 0 ? 'pos' : 'neg'}" style="font-size:11px;padding:1px 7px;">${c.delta_pct >= 0 ? '+' : ''}${c.delta_pct}%</span></td>
              <td>${c.min_seam_before.toFixed(3)} → <strong>${c.min_seam_after.toFixed(3)}</strong></td>
              <td>${c.loop_seam_after !== null && c.loop_seam_after !== undefined ? `<strong>${c.loop_seam_after.toFixed(3)}</strong>` : '—'}</td>
              <td style="font-size:12px;color:var(--ink-2);line-height:1.55;">1. ${escapeHtml(c.head_title)}<br/>… ${escapeHtml(c.mid_title)}<br/>尾. ${escapeHtml(c.tail_title)}</td>
              <td><button class="btn sm soft-emerald" onclick="closeModal('compareModal'); switchMode('${c.mode}')">采用</button></td>
            </tr>
          `).join('')}
        </tbody>
      </table>`;
  } catch (err) {
    document.getElementById('compareBody').innerHTML = `<div style="color:var(--rose);">${escapeHtml(err.message)}</div>`;
  }
}

export function openApplyModal() {
  const p = state.preview;
  if (!p) return;
  if (p.read_only) {
    showToast(p.read_only_reason || '该歌单受只读保护，不支持写回云端。', true);
    return;
  }
  document.getElementById('applySummary').innerHTML = `
    即将把歌单 <strong>「${escapeHtml(p.title)}」</strong>（共 ${p.count} 首）按 <strong>${escapeHtml(p.mode_label)}</strong> 原地同步到 QQ 音乐云端：<br/>
    • 顺滑度变化：<strong>${p.score_before.toFixed(3)} → ${p.score_after.toFixed(3)}</strong>（最弱接缝 <strong>${p.min_seam_before.toFixed(3)} → ${p.min_seam_after.toFixed(3)}</strong>）<br/>
    • 写回前会自动把原顺序备份到 <code>snapshots/</code>，并强制核对云端曲目全量一致；<br/>
    • 写回后自动回读校验，随时可在右上角「历史快照 / 还原」一键无损恢复。
  `;
  document.getElementById('applyModal').style.display = 'flex';
}

export async function executeApply() {
  const p = state.preview;
  if (!p || p.read_only) return;
  const btn = document.getElementById('confirmApplyBtn');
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
      }),
    });
    closeModal('applyModal');
    showToast(res.message + (res.snapshot_id ? `（快照：${res.snapshot_id}）` : ''), !res.ok);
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

export async function openSnapshotsModal() {
  document.getElementById('snapshotsModal').style.display = 'flex';
  const body = document.getElementById('snapshotsBody');
  body.innerHTML = '正在读取本地快照...';
  try {
    const data = await api('/api/snapshots');
    const snaps = data.snapshots || [];
    if (!snaps.length) {
      body.innerHTML = '<div style="padding:20px;text-align:center;">暂无历史快照记录（同步任意歌单后会自动保存）。</div>';
      return;
    }
    body.innerHTML = `
      <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px;flex-wrap:wrap;">
        <label style="display:inline-flex;align-items:center;gap:7px;font-size:12.5px;color:var(--ink-2);cursor:pointer;">
          <input type="checkbox" id="undoAllowDiffCheck" />
          <span>允许差异还原（若快照后增删过歌，保留新歌在顶部并还原其余老歌顺序）</span>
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
              <td><button class="btn sm danger" onclick="undoSnapshot('${escapeHtml(s.snapshot_id)}')">一键还原</button></td>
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
  if (!confirm(`确定要将歌单还原到快照 ${snapshotId} 之前的原始顺序吗？`)) return;
  try {
    const res = await api(`/api/snapshots/${encodeURIComponent(snapshotId)}/undo`, {
      method: 'POST',
      body: JSON.stringify({ allow_diff: allowDiff }),
    });
    showToast(res.message, !res.ok);
    closeModal('snapshotsModal');
    if (state.currentDirid !== null) await _callbacks.reloadCurrentPlaylist(false);
  } catch (err) {
    showToast(err.message, true);
    if (err.status === 401) {
      closeModal('snapshotsModal');
      openAuthModal({ autoStartQr: true });
    }
  }
}
