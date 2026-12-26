/** Shared frontend state, HTTP helper, toast, and safe HTML/badge utilities. */

export const state = {
  status: null,
  activeTab: 'playlists',
  playlists: [],
  diffsByDirid: {},
  currentDirid: null,
  providerChoice: null,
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

export function resetProviderChoice(defaultProvider = state.engine?.default_provider) {
  state.providerChoice = null;
  if (defaultProvider) document.getElementById('providerSelect').value = defaultProvider;
  document.getElementById('providerNote').textContent = '';
}

export function installEngine(engine, reset = false) {
  const changed = Boolean(state.engine && state.engine.version !== engine.version);
  if (!state.engine || reset || changed) {
    resetProviderChoice(engine.default_provider);
  }
  state.engine = engine;
  Object.assign(state.status, {
    default_provider: engine.default_provider,
    provider_chip: engine.provider_chip,
    include_lyric: engine.include_lyric,
  });
  return changed;
}

export function chooseProvider(provider) {
  const playlist = state.playlists.find(item => item.dirid === state.currentDirid);
  if (!playlist?.catalog_version || playlist.tid == null || !state.engine?.version) {
    resetProviderChoice();
    return;
  }
  const { dirid, tid, catalog_version } = playlist;
  state.providerChoice = { provider, dirid, tid, catalog_version, engine_version: state.engine.version };
}

// Chain only requests sharing this tab's analysis. A queued edit can use the
// preceding edit's operation ID, never one from a different load or tab.
let edits = null;
export async function api(url, opts = {}) {
  const match = url.match(/^\/api\/playlists\/(\d+)\/(load|preview|evaluate_custom|compare|proof)$/);
  if (match && opts.body) {
    const id = Number(match[1]);
    if (match[2] === 'load') {
      edits = null;
      const target = state.playlists.find(item => item.dirid === id);
      const body = {
        ...JSON.parse(opts.body),
        catalog_version: target?.catalog_version,
        engine_version: state.engine?.version,
      };
      delete body.provider;
      // The engine version is shared across playlists. Only this selection may opt in.
      const choice = state.providerChoice;
      if (choice && id === state.currentDirid) {
        if (choice.dirid === id && choice.tid === target?.tid
            && choice.catalog_version === body.catalog_version && choice.engine_version === body.engine_version) {
          body.provider = choice.provider;
        } else {
          resetProviderChoice();
        }
      }
      opts = { ...opts, body: JSON.stringify(body) };
    } else {
      const p = state.preview;
      if (!p || p.dirid !== id) throw new Error('请重新选择歌单。');
      if (!edits || edits.source !== p.source_version || edits.dirid !== id) {
        edits = { source: p.source_version, dirid: id, op: p.operation_id, tail: Promise.resolve() };
      }
      const chain = edits;
      const next = chain.tail.then(async () => {
        if (edits !== chain || state.preview?.source_version !== chain.source || state.currentDirid !== id)
          throw new Error('预览已变化，请重新选择。');
        const body = { ...JSON.parse(opts.body), source_version: chain.source, operation_id: chain.op };
        const data = await request(url, { ...opts, body: JSON.stringify(body) });
        if (edits !== chain || state.preview?.source_version !== chain.source || state.currentDirid !== id)
          throw new Error('预览已变化，请重新选择。');
        if (data.operation_id) chain.op = data.operation_id;
        return data;
      });
      chain.tail = next.catch(() => {});
      return next;
    }
  }
  return request(url, opts);
}

async function request(url, opts) {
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
