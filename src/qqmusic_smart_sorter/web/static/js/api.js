/** Shared frontend state, HTTP helper, toast, and safe HTML/badge utilities. */

export const state = {
  status: null,
  activeTab: 'playlists',
  playlists: [],
  diffsByDirid: {},
  currentDirid: null,
  currentMode: 'smooth_flow',
  chartMode: 'energy',
  preview: null,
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
  const el = document.getElementById(id);
  if (el) el.style.display = 'none';
}

export async function api(url, opts = {}) {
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

export function qqmusicLinkHtml(url, title = '') {
  if (!url) return '';
  const safeTip = title
    ? `在 QQ 音乐官方公开页核听《${title}》（y.qq.com）`
    : '在 QQ 音乐官方公开页核听（y.qq.com）';
  return `<a class="qq-ext-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(safeTip)}" onclick="event.stopPropagation()" aria-label="在 QQ 音乐查看">
    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
  </a>`;
}
