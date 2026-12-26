import { previewTopCount } from './api.js';
/** Incremental guidance panel, track table renderer, and drag-and-drop reordering controller. */

import { api, coverThumbHtml, escapeHtml, showToast, state, versionPillHtml } from './api.js';

let _callbacks = {
  beginPreview: () => 0,
  acceptPreview: () => false,
  isCurrentVersion: () => true,
};

let _jumpNewCursor = -1;
let _jumpChangedCursor = -1;
let _jumpHighlightTimer = null;

// Keyed row cache for zero-flicker DOM reconciliation (preserves <img> covers across tweaks)
let _rowCacheKey = '';
let _rowMap = new Map();
let _rowCount = 0;

// Optimistic local tweak state + 120ms trailing debounce to coalesce rapid Alt+Up/Down clicks
let _draftOrder = null;
let _draftTimer = null;
let _draftFocus = null;

// Cached drag-over geometry to eliminate per-frame layout thrashing
let _dragHoverRow = null;
let _dragHoverMidY = 0;
let _dragHoverBottom = null;

export function configureTrackTableCallbacks(cbs) {
  _callbacks = { ..._callbacks, ...cbs };
}

export function resetJumpCursors() {
  _jumpNewCursor = -1;
  _jumpChangedCursor = -1;
}

export function cancelPendingCustomOrder() {
  if (_draftTimer !== null) {
    clearTimeout(_draftTimer);
    _draftTimer = null;
  }
  _draftOrder = null;
  _draftFocus = null;
}

function clearJumpHighlights() {
  clearTimeout(_jumpHighlightTimer);
  document.querySelectorAll('#trackTbody tr.track-row').forEach(tr => {
    tr.classList.remove('jump-focus', 'jump-neighbor');
  });
}

export function jumpToTrackPosition(newPos1) {
  const p = state.preview;
  if (!p || !p.tracks || !p.tracks.length) return;
  const targetIdx = Number(newPos1) - 1;
  const rows = Array.from(document.querySelectorAll('#trackTbody tr.track-row'));
  const targetRow = rows[targetIdx];
  if (!targetRow) return;

  clearJumpHighlights();
  targetRow.classList.add('jump-focus');

  const n = rows.length;
  const prevIdx = targetIdx > 0 ? targetIdx - 1 : (p.loop_closure && n >= 3 ? n - 1 : -1);
  const nextIdx = targetIdx + 1 < n ? targetIdx + 1 : (p.loop_closure && n >= 3 ? 0 : -1);
  if (prevIdx >= 0 && prevIdx !== targetIdx && rows[prevIdx]) {
    rows[prevIdx].classList.add('jump-neighbor');
  }
  if (nextIdx >= 0 && nextIdx !== targetIdx && rows[nextIdx]) {
    rows[nextIdx].classList.add('jump-neighbor');
  }

  targetRow.scrollIntoView({ behavior: 'smooth', block: 'center' });
  targetRow.focus({ preventScroll: true });
  _jumpHighlightTimer = setTimeout(clearJumpHighlights, 4500);
}

export function jumpToNextNewTrack() {
  const p = state.preview;
  if (!p) return;
  const positions = (p.change_summary && p.change_summary.new_positions)
    || (p.tracks || []).filter(t => t.is_new_since_baseline || t.is_inserted).map(t => t.new_pos);
  if (!positions.length) {
    showToast('当前歌单没有新增曲目。');
    return;
  }
  _jumpNewCursor = (_jumpNewCursor + 1) % positions.length;
  jumpToTrackPosition(positions[_jumpNewCursor]);
}

export function jumpToNextChangedTrack() {
  const p = state.preview;
  if (!p) return;
  const positions = (p.change_summary && p.change_summary.changed_positions)
    || (p.tracks || []).filter(t => t.is_new_since_baseline || t.is_inserted || t.is_moved).map(t => t.new_pos);
  if (!positions.length) {
    showToast('当前曲序与云端原序一致，暂无变动曲目。');
    return;
  }
  _jumpChangedCursor = (_jumpChangedCursor + 1) % positions.length;
  jumpToTrackPosition(positions[_jumpChangedCursor]);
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
      return `<button type="button" class="inc-neighbor-chip" onclick="jumpToTrackPosition(${d.new_pos})" title="点击定位到第 #${d.new_pos} 位并高亮前后邻曲"><strong>《${escapeHtml(d.title)}》</strong> → #${d.new_pos}（${escapeHtml(nb)}）</button>`;
    }).join('');
    parts.push(`<div class="inc-neighbors">${chips}</div>`);
  }

  panel.style.display = 'flex';
  panel.innerHTML = parts.join('');
}

function buildSeamHtml(p, t, n) {
  if (t.seam_to_next !== null) {
    return `<span class="seam-chip${t.seam_to_next < 0.25 ? ' low' : ''}">${t.seam_to_next.toFixed(3)}</span>`;
  }
  if (n >= 3 && p.loop_seam_after !== null && p.loop_seam_after !== undefined) {
    const firstTitle = p.tracks[0] ? p.tracks[0].title : '第 1 首';
    const cls = p.loop_closure
      ? (p.loop_seam_after < 0.25 ? 'seam-chip loop-chip low' : 'seam-chip loop-chip')
      : 'seam-chip loop-muted';
    const tip = `列表循环尾→首衔接：播完本曲自动回到第 1 首《${firstTitle}》的顺滑度`;
    return `<span class="${cls}" title="${escapeHtml(tip)}">🔁 ${p.loop_seam_after.toFixed(3)}</span>`;
  }
  return '<span style="color:var(--muted-2);">—</span>';
}

function populateSlotSelectOptions(sel, n, selectedIdx) {
  if (sel.dataset.populated === String(n)) {
    sel.value = String(selectedIdx);
    return;
  }
  const frag = document.createDocumentFragment();
  for (let s = 0; s < n; s += 1) {
    const opt = document.createElement('option');
    opt.value = String(s);
    opt.textContent = `#${s + 1}`;
    if (s === selectedIdx) opt.selected = true;
    frag.appendChild(opt);
  }
  sel.textContent = '';
  sel.appendChild(frag);
  sel.dataset.populated = String(n);
}

function ensureTbodyDelegation(tbody) {
  if (!tbody || tbody._qmssDelegated) return;
  tbody._qmssDelegated = true;

  const rowIndexOf = el => {
    const tr = el && el.closest ? el.closest('tr.track-row') : null;
    if (!tr || !tbody.contains(tr)) return { tr: null, idx: -1 };
    return { tr, idx: Number(tr.dataset.rowIdx) };
  };

  tbody.addEventListener('click', evt => {
    const moveBtn = evt.target && evt.target.closest ? evt.target.closest('.kbd-move-btn') : null;
    if (moveBtn && !moveBtn.disabled) {
      const { idx } = rowIndexOf(moveBtn);
      if (idx >= 0) {
        moveTrackByOffset(idx, moveBtn.dataset.moveDir === 'up' ? -1 : 1);
      }
      return;
    }
    const lockBtn = evt.target && evt.target.closest ? evt.target.closest('.lock-btn') : null;
    if (lockBtn) {
      const { tr, idx } = rowIndexOf(lockBtn);
      if (tr && idx >= 0 && typeof window.toggleLock === 'function') {
        window.toggleLock(Number(tr.dataset.origIndex), idx);
      }
    }
  });

  const onSelectOpen = evt => {
    const sel = evt.target && evt.target.closest ? evt.target.closest('select.slot-select') : null;
    if (!sel) return;
    const { idx } = rowIndexOf(sel);
    if (idx >= 0 && _rowCount > 0) {
      populateSlotSelectOptions(sel, _rowCount, idx);
    }
  };
  tbody.addEventListener('pointerdown', onSelectOpen);
  tbody.addEventListener('focusin', onSelectOpen);

  tbody.addEventListener('change', evt => {
    const sel = evt.target && evt.target.closest ? evt.target.closest('select.slot-select') : null;
    if (!sel) return;
    const { tr } = rowIndexOf(sel);
    if (tr && typeof window.changeLockedSlot === 'function') {
      window.changeLockedSlot(Number(tr.dataset.origIndex), Number(sel.value));
    }
  });

  tbody.addEventListener('keydown', evt => {
    const { idx } = rowIndexOf(evt.target);
    if (idx >= 0) onTrackRowKeydown(evt, idx);
  });

  tbody.addEventListener('dragstart', evt => {
    const { tr, idx } = rowIndexOf(evt.target);
    if (tr && idx >= 0) onRowDragStart(evt, idx, tr);
  });
  tbody.addEventListener('dragover', evt => {
    const { tr, idx } = rowIndexOf(evt.target);
    if (tr && idx >= 0) onRowDragOver(evt, idx, tr);
  });
  tbody.addEventListener('dragleave', evt => {
    const { tr } = rowIndexOf(evt.target);
    if (tr) onRowDragLeave(evt, tr);
  });
  tbody.addEventListener('drop', evt => {
    const { tr, idx } = rowIndexOf(evt.target);
    if (tr && idx >= 0) onRowDrop(evt, idx, tr);
  });
  tbody.addEventListener('dragend', () => onRowDragEnd());
}

function createTrackRowElement(p, t, idx, n, hasBlocks) {
  const tr = document.createElement('tr');
  const isNew = Boolean(t.is_new_since_baseline || t.is_inserted);
  const albumText = t.album ? ` · 《${escapeHtml(t.album)}》` : '';
  const seamHtml = buildSeamHtml(p, t, n);
  const rowCls = ['track-row', t.is_locked ? 'locked-row' : (isNew ? 'inserted-row' : '')].filter(Boolean).join(' ');
  const lockCellSlot = t.is_locked
    ? `<select class="slot-select" aria-label="指定《${escapeHtml(t.title)}》锁定位置" title="指定锁定到第几位"><option value="${idx}" selected>#${idx + 1}</option></select>`
    : '';
  const newBadge = isNew ? '<span class="badge new-tag" style="margin-right:6px;">新歌</span>' : '';

  tr.className = rowCls;
  tr.dataset.origIndex = String(t.orig_index);
  tr.dataset.newPos = String(t.new_pos);
  tr.dataset.rowIdx = String(idx);
  tr.tabIndex = 0;
  tr.draggable = true;
  tr.innerHTML = `
    <td>
      <div class="rank-cell">
        <span class="drag-grip" aria-hidden="true" title="按住上下拖动调整歌曲位次">⋮⋮</span>
        <div class="kbd-move-group">
          <button class="kbd-move-btn" type="button" data-move-dir="up" ${idx === 0 ? 'disabled' : ''}
                  aria-label="将《${escapeHtml(t.title)}》上移一位" title="上移一位（或选中行按 Alt+↑）">▲</button>
          <button class="kbd-move-btn" type="button" data-move-dir="down" ${idx === n - 1 ? 'disabled' : ''}
                  aria-label="将《${escapeHtml(t.title)}》下移一位" title="下移一位（或选中行按 Alt+↓）">▼</button>
        </div>
        <div>
          <div class="rank-new">#${t.new_pos}</div>
          <div class="rank-old">原 #${t.orig_pos}</div>
        </div>
      </div>
    </td>
    <td class="col-lock-cell">
      <button class="lock-btn${t.is_locked ? ' locked' : ''}" type="button">${t.is_locked ? '🔒 已锁' : '🔓 锁定'}</button>
      ${lockCellSlot}
    </td>
    ${hasBlocks ? `<td class="col-block-cell"><span class="badge tracked">区块 ${t.block_label}</span></td>` : ''}
    <td>
      <div class="song-cell">
        ${coverThumbHtml(t.cover_url)}
        <div style="min-width:0;">
          <div class="song-title">${newBadge}${escapeHtml(t.title)}${versionPillHtml(t.version_type, t.version_label)}</div>
          <div class="song-meta">${escapeHtml(t.singers.join(' / '))}${albumText}</div>
        </div>
      </div>
    </td>
    <td class="col-genre">
      <div class="genre-main">${escapeHtml(t.primary_genre)}</div>
      <div class="genre-sub">${escapeHtml(t.sub_genre)}</div>
    </td>
    <td class="col-meter">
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
    <td class="col-bpm" style="font-weight:600;color:var(--muted);">${t.bpm || '—'}</td>
    <td class="col-seam-cell">${seamHtml}</td>
    <td class="col-vibe"><div class="vibe-text">${escapeHtml(t.vibe_summary)}</div></td>
  `;

  tr._els = {
    upBtn: tr.querySelector('.kbd-move-btn[data-move-dir="up"]'),
    downBtn: tr.querySelector('.kbd-move-btn[data-move-dir="down"]'),
    rankNew: tr.querySelector('.rank-new'),
    lockCell: tr.querySelector('.col-lock-cell'),
    lockBtn: tr.querySelector('.lock-btn'),
    blockCell: tr.querySelector('.col-block-cell'),
    titleEl: tr.querySelector('.song-title'),
    seamCell: tr.querySelector('.col-seam-cell'),
  };
  tr._state = {
    locked: Boolean(t.is_locked),
    isNew,
    blockLabel: t.block_label,
    seamHtml,
    titleText: t.title,
  };
  return tr;
}

function updateTrackRowElement(tr, p, t, idx, n, hasBlocks) {
  const els = tr._els;
  const st = tr._state;
  const isNew = Boolean(t.is_new_since_baseline || t.is_inserted);
  const isLocked = Boolean(t.is_locked);

  tr.dataset.newPos = String(t.new_pos);
  tr.dataset.rowIdx = String(idx);
  const wantLocked = isLocked;
  const wantInserted = !isLocked && isNew;
  tr.classList.toggle('locked-row', wantLocked);
  tr.classList.toggle('inserted-row', wantInserted);

  const rankText = `#${t.new_pos}`;
  if (els.rankNew.textContent !== rankText) els.rankNew.textContent = rankText;
  els.upBtn.disabled = idx === 0;
  els.downBtn.disabled = idx === n - 1;

  if (st.locked !== isLocked) {
    st.locked = isLocked;
    els.lockBtn.classList.toggle('locked', isLocked);
    els.lockBtn.textContent = isLocked ? '🔒 已锁' : '🔓 锁定';
    const existingSel = els.lockCell.querySelector('select.slot-select');
    if (isLocked && !existingSel) {
      const sel = document.createElement('select');
      sel.className = 'slot-select';
      sel.setAttribute('aria-label', `指定《${st.titleText}》锁定位置`);
      sel.title = '指定锁定到第几位';
      const opt = document.createElement('option');
      opt.value = String(idx);
      opt.textContent = `#${idx + 1}`;
      opt.selected = true;
      sel.appendChild(opt);
      els.lockCell.appendChild(sel);
    } else if (!isLocked && existingSel) {
      existingSel.remove();
    }
  } else if (isLocked) {
    const sel = els.lockCell.querySelector('select.slot-select');
    if (sel) {
      if (sel.dataset.populated === String(n)) {
        sel.value = String(idx);
      } else {
        const opt = sel.options[0];
        if (opt) {
          opt.value = String(idx);
          opt.textContent = `#${idx + 1}`;
          opt.selected = true;
        }
      }
    }
  }

  if (hasBlocks && els.blockCell && st.blockLabel !== t.block_label) {
    st.blockLabel = t.block_label;
    const badge = els.blockCell.firstElementChild;
    if (badge) badge.textContent = `区块 ${t.block_label}`;
  }

  if (st.isNew !== isNew) {
    st.isNew = isNew;
    const badge = els.titleEl.querySelector('.badge.new-tag');
    if (isNew && !badge) {
      const span = document.createElement('span');
      span.className = 'badge new-tag';
      span.style.marginRight = '6px';
      span.textContent = '新歌';
      els.titleEl.insertBefore(span, els.titleEl.firstChild);
    } else if (!isNew && badge) {
      badge.remove();
    }
  }

  const seamHtml = buildSeamHtml(p, t, n);
  if (st.seamHtml !== seamHtml) {
    st.seamHtml = seamHtml;
    els.seamCell.innerHTML = seamHtml;
  }
}

function reconcileRowOrderInDom(tbody, orderedRows) {
  let cursor = tbody.firstElementChild;
  for (let i = 0; i < orderedRows.length; i += 1) {
    const row = orderedRows[i];
    if (row === cursor) {
      cursor = cursor.nextElementSibling;
    } else {
      tbody.insertBefore(row, cursor);
    }
  }
  while (cursor) {
    const next = cursor.nextElementSibling;
    cursor.remove();
    cursor = next;
  }
}

export function renderTrackTable(p) {
  resetJumpCursors();
  cancelPendingCustomOrder();
  const hasBlocks = p.tracks.some(t => t.block_label !== null);
  document.getElementById('blockColHeader').style.display = hasBlocks ? '' : 'none';
  const tbody = document.getElementById('trackTbody');
  ensureTbodyDelegation(tbody);
  const n = p.count;
  _rowCount = n;

  const emptyNotice = document.getElementById('emptyTracksNotice');
  const scrollWrap = document.getElementById('tracksScrollWrap');
  const noChangeNotice = document.getElementById('noChangeNotice');
  const changePill = document.getElementById('changeSummaryPill');
  const jumpNewBtn = document.getElementById('jumpNewBtn');
  const jumpChangedBtn = document.getElementById('jumpChangedBtn');

  if (n === 0) {
    if (emptyNotice) emptyNotice.style.display = 'block';
    if (scrollWrap) scrollWrap.style.display = 'none';
    if (noChangeNotice) noChangeNotice.style.display = 'none';
    if (changePill) {
      changePill.className = 'badge';
      changePill.textContent = '空歌单 · 0 首';
    }
    if (jumpNewBtn) jumpNewBtn.style.display = 'none';
    if (jumpChangedBtn) jumpChangedBtn.style.display = 'none';
    _rowCacheKey = '';
    _rowMap.clear();
    tbody.textContent = '';
    return;
  }

  if (emptyNotice) emptyNotice.style.display = 'none';
  if (scrollWrap) scrollWrap.style.display = 'block';

  const cs = p.change_summary || {};
  const newPositions = Array.isArray(cs.new_positions)
    ? cs.new_positions
    : p.tracks.filter(t => t.is_new_since_baseline || t.is_inserted).map(t => t.new_pos);
  const changedPositions = Array.isArray(cs.changed_positions)
    ? cs.changed_positions
    : p.tracks.filter(t => t.is_new_since_baseline || t.is_inserted || t.is_moved).map(t => t.new_pos);
  const movedCount = Number(p.moved_count || 0);

  if (changePill) {
    const bits = [];
    if (p.added_since_baseline > 0) bits.push(`新增 +${p.added_since_baseline}`);
    if (p.removed_since_baseline > 0) bits.push(`移除 -${p.removed_since_baseline}`);
    if (movedCount > 0) bits.push(`变动 ${movedCount} 首`);
    if (bits.length) {
      changePill.className = p.added_since_baseline > 0 ? 'badge diff' : 'badge tracked';
      changePill.textContent = bits.join(' · ');
    } else {
      changePill.className = 'badge';
      changePill.textContent = '与云端一致 · 0 首变动';
    }
  }

  if (jumpNewBtn) {
    if (newPositions.length > 0) {
      jumpNewBtn.style.display = 'inline-flex';
      jumpNewBtn.textContent = `定位新歌 (${newPositions.length})`;
    } else {
      jumpNewBtn.style.display = 'none';
    }
  }

  if (jumpChangedBtn) {
    if (changedPositions.length > 0 && (newPositions.length === 0 || changedPositions.length > newPositions.length)) {
      jumpChangedBtn.style.display = 'inline-flex';
      jumpChangedBtn.textContent = `跳到变动处 (${changedPositions.length})`;
    } else {
      jumpChangedBtn.style.display = 'none';
    }
  }

  if (noChangeNotice) {
    if (movedCount === 0 && newPositions.length === 0) {
      noChangeNotice.style.display = 'flex';
      noChangeNotice.innerHTML = `
        <span>当前「${escapeHtml(p.mode_label)}」顺序与云端原序一致（无曲目位置变动），无需重复写入云端。</span>
        <button class="btn sm" type="button" onclick="openCompareModal()">比较 6 种全单方案</button>
      `;
    } else {
      noChangeNotice.style.display = 'none';
      noChangeNotice.innerHTML = '';
    }
  }

  const nextKey = `${p.dirid}|${p.tid}|${n}|${hasBlocks ? 1 : 0}|${p.provider_key || ''}|${p.cached_at || ''}`;
  const canReuse = (
    nextKey === _rowCacheKey
    && _rowMap.size === n
    && p.tracks.every(t => _rowMap.has(t.orig_index))
  );

  if (canReuse) {
    const orderedRows = new Array(n);
    for (let idx = 0; idx < n; idx += 1) {
      const t = p.tracks[idx];
      const tr = _rowMap.get(t.orig_index);
      updateTrackRowElement(tr, p, t, idx, n, hasBlocks);
      orderedRows[idx] = tr;
    }
    reconcileRowOrderInDom(tbody, orderedRows);
    return;
  }

  _rowCacheKey = nextKey;
  _rowMap = new Map();
  const frag = document.createDocumentFragment();
  for (let idx = 0; idx < n; idx += 1) {
    const t = p.tracks[idx];
    const tr = createTrackRowElement(p, t, idx, n, hasBlocks);
    _rowMap.set(t.orig_index, tr);
    frag.appendChild(tr);
  }
  tbody.textContent = '';
  tbody.appendChild(frag);
}

function focusTrackControl(focusAfter) {
  if (!focusAfter) return;
  const row = document.querySelector(`#trackTbody tr.track-row[data-new-pos="${focusAfter.newPos}"]`);
  if (!row) return;
  const btn = focusAfter.dir
    ? row.querySelector(`.kbd-move-btn[data-move-dir="${focusAfter.dir}"]`)
    : null;
  if (btn && !btn.disabled) btn.focus();
  else row.focus();
}

function applyOptimisticDomOrder(order, focusAfter = null) {
  const tbody = document.getElementById('trackTbody');
  if (!tbody || !_rowMap.size) return;
  const n = order.length;
  const orderedRows = new Array(n);
  for (let idx = 0; idx < n; idx += 1) {
    const origIdx = order[idx];
    const tr = _rowMap.get(origIdx);
    if (!tr) return;
    tr.dataset.rowIdx = String(idx);
    tr.dataset.newPos = String(idx + 1);
    if (tr._els) {
      tr._els.rankNew.textContent = `#${idx + 1}`;
      tr._els.upBtn.disabled = idx === 0;
      tr._els.downBtn.disabled = idx === n - 1;
    }
    orderedRows[idx] = tr;
  }
  reconcileRowOrderInDom(tbody, orderedRows);
  focusTrackControl(focusAfter);
}

async function applyCustomOrder(order, focusAfter = null) {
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
        // Keep the chosen old-song source and top-new count across hand tweaks.
        new_top_count: previewTopCount(),
        incremental_order_source: state.incrementalOrderSource,
      }),
    });
    if (_callbacks.acceptPreview(data, version) && focusAfter) {
      focusTrackControl(focusAfter);
    }
  } catch (err) {
    if (!_callbacks.isCurrentVersion(version)) return;
    if (state.preview) renderTrackTable(state.preview);
    showToast(err.message, true);
  }
}

function scheduleOptimisticCustomOrder(order, focusAfter = null) {
  _draftOrder = order;
  _draftFocus = focusAfter;
  const applyBtn = document.getElementById('applyBtn');
  if (applyBtn) applyBtn.disabled = true;
  applyOptimisticDomOrder(order, focusAfter);

  if (_draftTimer !== null) clearTimeout(_draftTimer);
  _draftTimer = setTimeout(() => {
    _draftTimer = null;
    const finalOrder = _draftOrder;
    const finalFocus = _draftFocus;
    _draftOrder = null;
    _draftFocus = null;
    if (finalOrder) {
      applyCustomOrder(finalOrder, finalFocus);
    }
  }, 120);
}

export async function moveTrackByOffset(idx, delta) {
  if (!state.preview || !state.preview.ordered_indices) return;
  const baseOrder = _draftOrder || state.preview.ordered_indices;
  const order = [...baseOrder];
  const dest = idx + delta;
  if (dest < 0 || dest >= order.length) return;
  const [moved] = order.splice(idx, 1);
  order.splice(dest, 0, moved);
  scheduleOptimisticCustomOrder(order, {
    newPos: dest + 1,
    dir: delta < 0 ? 'up' : 'down',
  });
}

export function onTrackRowKeydown(evt, idx) {
  if (evt.altKey && evt.key === 'ArrowUp') {
    evt.preventDefault();
    moveTrackByOffset(idx, -1);
  } else if (evt.altKey && evt.key === 'ArrowDown') {
    evt.preventDefault();
    moveTrackByOffset(idx, 1);
  }
}

/* Drag-and-Drop Manual Reordering */
export function clearAllDragIndicators() {
  if (_dragHoverRow) {
    _dragHoverRow.classList.remove('drag-over-top', 'drag-over-bottom');
    _dragHoverRow = null;
    _dragHoverBottom = null;
  }
  document.querySelectorAll('#trackTbody tr.track-row.dragging, #trackTbody tr.track-row.drag-over-top, #trackTbody tr.track-row.drag-over-bottom').forEach(tr => {
    tr.classList.remove('dragging', 'drag-over-top', 'drag-over-bottom');
  });
}

export function onRowDragStart(evt, idx, rowEl = null) {
  if (evt.target && evt.target.closest('button, select, option')) {
    evt.preventDefault();
    return;
  }
  const tr = rowEl || evt.currentTarget;
  state.dragFromIdx = idx;
  evt.dataTransfer.effectAllowed = 'move';
  evt.dataTransfer.setData('text/plain', String(idx));
  if (tr) tr.classList.add('dragging');
}

export function onRowDragOver(evt, idx, rowEl = null) {
  if (state.dragFromIdx === null || state.dragFromIdx === idx) return;
  evt.preventDefault();
  evt.dataTransfer.dropEffect = 'move';
  const tr = rowEl || evt.currentTarget;
  if (!tr) return;
  if (tr !== _dragHoverRow) {
    if (_dragHoverRow) {
      _dragHoverRow.classList.remove('drag-over-top', 'drag-over-bottom');
    }
    const rect = tr.getBoundingClientRect();
    _dragHoverRow = tr;
    _dragHoverMidY = rect.top + rect.height / 2;
    _dragHoverBottom = null;
  }
  const isBottom = evt.clientY > _dragHoverMidY;
  if (isBottom === _dragHoverBottom) return;
  _dragHoverBottom = isBottom;
  tr.classList.toggle('drag-over-top', !isBottom);
  tr.classList.toggle('drag-over-bottom', isBottom);
}

export function onRowDragLeave(evt, rowEl = null) {
  const tr = rowEl || evt.currentTarget;
  if (!tr) return;
  if (evt.relatedTarget && tr.contains(evt.relatedTarget)) return;
  tr.classList.remove('drag-over-top', 'drag-over-bottom');
  if (_dragHoverRow === tr) {
    _dragHoverRow = null;
    _dragHoverBottom = null;
  }
}

export async function onRowDrop(evt, targetIdx, rowEl = null) {
  evt.preventDefault();
  const fromIdx = state.dragFromIdx;
  const tr = rowEl || evt.currentTarget;
  let insertAfter = false;
  if (tr) {
    if (tr === _dragHoverRow) {
      insertAfter = evt.clientY > _dragHoverMidY;
    } else {
      const rect = tr.getBoundingClientRect();
      insertAfter = (evt.clientY - rect.top) > rect.height / 2;
    }
  }
  clearAllDragIndicators();
  state.dragFromIdx = null;

  if (fromIdx === null || !state.preview || fromIdx === targetIdx) return;

  const baseOrder = _draftOrder || state.preview.ordered_indices;
  const order = [...baseOrder];
  const [moved] = order.splice(fromIdx, 1);
  let dest = insertAfter ? targetIdx + 1 : targetIdx;
  if (fromIdx < dest) dest -= 1;
  dest = Math.max(0, Math.min(order.length, dest));
  if (dest === fromIdx) return;
  order.splice(dest, 0, moved);
  scheduleOptimisticCustomOrder(order);
}

export function onRowDragEnd() {
  state.dragFromIdx = null;
  clearAllDragIndicators();
}
