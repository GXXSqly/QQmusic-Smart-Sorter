/** Incremental guidance panel, track table renderer, and drag-and-drop reordering controller. */

import { api, coverThumbHtml, escapeHtml, showToast, state, versionPillHtml } from './api.js';

let _callbacks = {
  beginPreview: () => 0,
  acceptPreview: () => false,
  isCurrentVersion: () => true,
};

export function configureTrackTableCallbacks(cbs) {
  _callbacks = { ..._callbacks, ...cbs };
}

export function renderIncrementalPanel(p) {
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

export function renderTrackTable(p) {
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
export function clearAllDragIndicators() {
  document.querySelectorAll('#trackTbody tr.track-row').forEach(tr => {
    tr.classList.remove('dragging', 'drag-over-top', 'drag-over-bottom');
  });
}

export function onRowDragStart(evt, idx) {
  if (evt.target && evt.target.closest('button, select, option')) {
    evt.preventDefault();
    return;
  }
  state.dragFromIdx = idx;
  evt.dataTransfer.effectAllowed = 'move';
  evt.dataTransfer.setData('text/plain', String(idx));
  evt.currentTarget.classList.add('dragging');
}

export function onRowDragOver(evt, idx) {
  if (state.dragFromIdx === null || state.dragFromIdx === idx) return;
  evt.preventDefault();
  evt.dataTransfer.dropEffect = 'move';
  const tr = evt.currentTarget;
  const rect = tr.getBoundingClientRect();
  const isBottom = (evt.clientY - rect.top) > rect.height / 2;
  tr.classList.toggle('drag-over-top', !isBottom);
  tr.classList.toggle('drag-over-bottom', isBottom);
}

export function onRowDragLeave(evt) {
  evt.currentTarget.classList.remove('drag-over-top', 'drag-over-bottom');
}

export async function onRowDrop(evt, targetIdx) {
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

  const version = _callbacks.beginPreview();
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
    _callbacks.acceptPreview(data, version);
  } catch (err) {
    if (!_callbacks.isCurrentVersion(version)) return;
    showToast(err.message, true);
  }
}

export function onRowDragEnd() {
  state.dragFromIdx = null;
  clearAllDragIndicators();
}
