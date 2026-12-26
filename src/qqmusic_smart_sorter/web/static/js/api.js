/** Shared frontend state, HTTP helper, toast, and safe HTML/badge utilities. */

export const state = {
  status: null,
  activeTab: 'playlists',
  playlists: [],
  diffsByDirid: {},
  currentDirid: null,
  currentMode: 'smooth_flow',
  incrementalOrderSource: 'current',
  newTopCount: 0,
  loopClosure: null,
  chartMode: 'energy',
  preview: null,
  recovery: null,
  lockedPositions: {},
  shuffleSeed: 42,
  progressTimer: null,
  progressShowTimer: null,
  cacheVersionFilter: '',
  cacheScope: 'all',
  cacheSearchTimer: null,
  newSongsQueue: [],
  dragFromIdx: null,
  qrSessionId: null,
  qrPollTimer: null,
  qrMethod: 'wx',
};

export function previewTopCount() {
  const p = state.preview;
  if (state.currentMode !== 'incremental_insert' || !p) return 0;
  return p.has_baseline && !p.baseline_ambiguous ? 0 : state.newTopCount;
}

export const VALID_VER_TYPES = [
  'original', 'live_original', 'live_cover', 'live_collab',
  'live', 'cover', 'remix', 'acoustic', 'instrumental',
];

export const DISC_SVG = `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/></svg>`;
window.DISC_SVG = DISC_SVG;

export function showToast(msg, isError = false) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast' + (isError ? ' error' : '');
  el.style.display = 'block';
  clearTimeout(el._t);
  el._t = setTimeout(() => { el.style.display = 'none'; }, 4800);
}

export function closeModal(id) {
  if (id === 'recoverModal') {
    state.recovery = null;
    const summary = document.getElementById('recoverSummary');
    if (summary) summary.textContent = '';
  }
  const el = document.getElementById(id);
  if (el) el.style.display = 'none';
}

export async function api(url, opts = {}) {
  const match = url.match(/^\/api\/playlists\/(\d+)\/(load|preview|evaluate_custom|compare|proof)$/);
  if (match && opts.body) {
    const id = Number(match[1]);
    const version = match[2] === 'load'
      ? { catalog_version: state.playlists.find(item => item.dirid === id)?.catalog_version }
      : { source_version: state.preview?.dirid === id ? state.preview.source_version : null };
    opts = { ...opts, body: JSON.stringify({ ...JSON.parse(opts.body), ...version }) };
  }
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.detail || `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return data;
}

export function escapeHtml(str) {
  return String(str ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

export function versionPillHtml(verType, verLabel) {
  const safeType = VALID_VER_TYPES.includes(verType) ? verType : 'original';
  const text = safeType === 'original' ? `★ ${verLabel || '原唱'}` : (verLabel || '原唱');
  return `<span class="ver-pill ver-${safeType}">${escapeHtml(text)}</span>`;
}

export function coverThumbHtml(url) {
  if (!url) return `<div class="cover-thumb">${DISC_SVG}</div>`;
  return `<div class="cover-thumb"><img src="${escapeHtml(url)}" referrerpolicy="no-referrer" loading="lazy" alt="" onerror="this.parentElement.innerHTML=window.DISC_SVG"/></div>`;
}
