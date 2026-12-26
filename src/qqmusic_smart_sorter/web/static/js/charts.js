/** Dual-dimension (Energy & Valence) interactive SVG chart renderer. */

import { escapeHtml, state, versionPillHtml } from './api.js';

const CHART_EXPANDED_KEY = 'qmss_chart_expanded';
const SVG_W = 920;
const SVG_H = 225;
const PAD_L = 54;
const PAD_R = 22;
const PAD_T = 20;
const PAD_B = 30;
const LARGE_DOT_THRESHOLD = 60;

let _lastHoverIdx = -1;

export function isChartExpanded() {
  const card = document.getElementById('chartCard');
  if (!card) return false;
  if (card.classList && typeof card.classList.contains === 'function') {
    return !card.classList.contains('collapsed');
  }
  return true;
}

export function setChartExpanded(expanded, { persist = true } = {}) {
  const card = document.getElementById('chartCard');
  const btn = document.getElementById('chartToggleBtn');
  if (!card) return;
  card.classList.toggle('collapsed', !expanded);
  if (btn) {
    btn.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    btn.textContent = expanded ? '收起走势图 ▴' : '展开走势图 ▾';
  }
  if (persist) {
    try {
      window.localStorage.setItem(CHART_EXPANDED_KEY, expanded ? '1' : '0');
    } catch (_) {}
  }
  if (expanded && state.preview) {
    renderCurveSvg(state.preview);
  }
}

export function initChartPanelState() {
  let expanded = false;
  try {
    expanded = window.localStorage.getItem(CHART_EXPANDED_KEY) === '1';
  } catch (_) {}
  setChartExpanded(expanded, { persist: false });
}

export function toggleChartPanel() {
  setChartExpanded(!isChartExpanded(), { persist: true });
}

export function setChartMode(mode, { autoExpand = false } = {}) {
  state.chartMode = mode;
  document.getElementById('chartTabEnergy').classList.toggle('active', mode === 'energy');
  document.getElementById('chartTabValence').classList.toggle('active', mode === 'valence');
  document.getElementById('chartTabBoth').classList.toggle('active', mode === 'both');
  if (autoExpand && !isChartExpanded()) {
    setChartExpanded(true, { persist: true });
    return;
  }
  if (state.preview && isChartExpanded()) renderCurveSvg(state.preview);
}

function xOfIndex(i, n) {
  return n <= 1 ? SVG_W / 2 : PAD_L + (i / (n - 1)) * (SVG_W - PAD_L - PAD_R);
}

function yOfValue(val) {
  return PAD_T + (1 - Math.max(0, Math.min(10, val)) / 10) * (SVG_H - PAD_T - PAD_B);
}

function bindSvgDelegation(svg) {
  if (!svg || svg._qmssDelegated) return;
  svg._qmssDelegated = true;

  svg.addEventListener('mousemove', evt => {
    const p = state.preview;
    if (!p || !p.tracks || !p.tracks.length) return;
    const n = p.tracks.length;
    const targetCircle = evt.target && evt.target.tagName === 'circle' && evt.target.dataset.idx !== undefined
      ? evt.target
      : null;
    let idx = -1;
    if (targetCircle) {
      idx = Number(targetCircle.dataset.idx);
    } else if (n > LARGE_DOT_THRESHOLD) {
      const rect = svg.getBoundingClientRect();
      if (rect.width <= 0) return;
      const svgX = ((evt.clientX - rect.left) / rect.width) * SVG_W;
      if (svgX < PAD_L - 8 || svgX > SVG_W - PAD_R + 8) {
        hidePointTip();
        return;
      }
      const frac = Math.max(0, Math.min(1, (svgX - PAD_L) / (SVG_W - PAD_L - PAD_R)));
      idx = Math.round(frac * (n - 1));
    } else {
      return;
    }

    if (idx < 0 || idx >= n) return;
    const hoverDot = svg.querySelector('#curveHoverDot');
    if (hoverDot) {
      const t = p.tracks[idx];
      const val = state.chartMode === 'valence' ? t.valence : t.energy;
      hoverDot.setAttribute('cx', xOfIndex(idx, n).toFixed(1));
      hoverDot.setAttribute('cy', yOfValue(val).toFixed(1));
      hoverDot.style.display = '';
    }
    if (idx !== _lastHoverIdx) {
      _lastHoverIdx = idx;
      showPointTip(evt, idx);
    }
  });

  svg.addEventListener('mouseleave', () => {
    _lastHoverIdx = -1;
    const hoverDot = svg.querySelector('#curveHoverDot');
    if (hoverDot) hoverDot.style.display = 'none';
    hidePointTip();
  });
}

export function renderCurveSvg(p) {
  const svg = document.getElementById('curveSvg');
  const legendEl = document.getElementById('chartLegend');
  if (!svg || !legendEl) return;
  bindSvgDelegation(svg);
  _lastHoverIdx = -1;

  const n = p.count;
  if (n <= 0) {
    legendEl.innerHTML = '';
    svg.innerHTML = `<text x="${SVG_W / 2}" y="${SVG_H / 2}" text-anchor="middle" fill="#a8a29e" font-size="13">当前歌单暂无曲目走势</text>`;
    return;
  }
  const toPath = arr => arr.map((v, i) => `${i === 0 ? 'M' : 'L'}${xOfIndex(i, n).toFixed(1)},${yOfValue(v).toFixed(1)}`).join(' ');

  const isEnergy = state.chartMode === 'energy';
  const isValence = state.chartMode === 'valence';

  let primaryArr, dashedArr, mainColor, gradId, topHint, botHint;
  const hasNewMarkers = p.inserted_count > 0 || (p.tracks || []).some(t => t.is_new_since_baseline);
  const insertedLegend = hasNewMarkers
    ? '<span><i class="dot-swatch" style="background:#b54522;"></i>新增曲目</span>'
    : '';
  if (isEnergy) {
    primaryArr = p.after_energies;
    dashedArr = p.before_energies;
    mainColor = '#0f9f6e';
    gradId = 'energyAreaGrad';
    topHint = '高燃 (10)';
    botHint = '静谧 (0)';
    legendEl.innerHTML = `
      <span><i class="line-swatch dashed"></i>排序前能量</span>
      <span><i class="line-swatch" style="background:#0f9f6e;"></i>排序后能量（当前方案）</span>
      ${insertedLegend}
      <span><i class="dot-swatch" style="background:#c26d0a;"></i>手动锁定锚点</span>
    `;
  } else if (isValence) {
    primaryArr = p.after_valences;
    dashedArr = p.before_valences;
    mainColor = '#7c3aed';
    gradId = 'valenceAreaGrad';
    topHint = '欢快 (10)';
    botHint = '伤感 (0)';
    legendEl.innerHTML = `
      <span><i class="line-swatch dashed"></i>排序前情绪明暗</span>
      <span><i class="line-swatch" style="background:#7c3aed;"></i>排序后情绪明暗（当前方案）</span>
      ${insertedLegend}
      <span><i class="dot-swatch" style="background:#c26d0a;"></i>手动锁定锚点</span>
    `;
  } else {
    primaryArr = p.after_energies;
    dashedArr = null;
    mainColor = '#0f9f6e';
    gradId = 'energyAreaGrad';
    topHint = '高 (10)';
    botHint = '低 (0)';
    legendEl.innerHTML = `
      <span><i class="line-swatch" style="background:#0f9f6e;"></i>排序后能量（动静）</span>
      <span><i class="line-swatch" style="background:#7c3aed;"></i>排序后情绪（悲喜）</span>
      ${insertedLegend}
      <span><i class="dot-swatch" style="background:#c26d0a;"></i>手动锁定锚点</span>
    `;
  }

  const gridValues = [0, 2.5, 5, 7.5, 10];
  const gridLines = gridValues.map(v => {
    const y = yOfValue(v).toFixed(1);
    const label = v === 10 ? topHint : (v === 0 ? botHint : String(v));
    return `
      <line x1="${PAD_L}" y1="${y}" x2="${SVG_W - PAD_R}" y2="${y}" stroke="#e7e2d8" stroke-dasharray="${v === 0 ? '0' : '4 4'}"/>
      <text x="${PAD_L - 8}" y="${Number(y) + 4}" text-anchor="end" fill="#a8a29e" font-size="11" font-weight="600">${label}</text>
    `;
  }).join('');

  const step = Math.max(1, Math.ceil(n / 16));
  const xLabels = [];
  for (let i = 0; i < n; i += 1) {
    if (i % step === 0 || i === n - 1) {
      xLabels.push(`<text x="${xOfIndex(i, n).toFixed(1)}" y="${SVG_H - 8}" text-anchor="middle" fill="#a8a29e" font-size="11" font-weight="600">#${i + 1}</text>`);
    }
  }

  const mainPath = toPath(primaryArr);
  const areaPath = mainPath + ` L${xOfIndex(n - 1, n).toFixed(1)},${(SVG_H - PAD_B).toFixed(1)} L${xOfIndex(0, n).toFixed(1)},${(SVG_H - PAD_B).toFixed(1)} Z`;

  const secondCurve = dashedArr
    ? `<path d="${toPath(dashedArr)}" fill="none" stroke="#a8a29e" stroke-width="2" stroke-dasharray="6 5" />`
    : `<path d="${toPath(p.after_valences)}" fill="none" stroke="#7c3aed" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />`;

  // For large playlists (>60), draw only key anchor dots + one reusable hover cursor dot
  const dotParts = [];
  const compactDots = n > LARGE_DOT_THRESHOLD;
  for (let i = 0; i < n; i += 1) {
    const t = p.tracks[i];
    const isNew = Boolean(t.is_new_since_baseline || t.is_inserted);
    if (compactDots && !t.is_locked && !isNew) continue;
    const cx = xOfIndex(i, n).toFixed(1);
    const val = isValence ? t.valence : t.energy;
    const cy = yOfValue(val).toFixed(1);
    const fill = t.is_locked ? '#c26d0a' : (isNew ? '#b54522' : mainColor);
    const r = t.is_locked ? 6 : 4.5;
    dotParts.push(`<circle data-idx="${i}" cx="${cx}" cy="${cy}" r="${r}" fill="${fill}" stroke="#fdfcf9" stroke-width="2" style="cursor:pointer;"/>`);
  }
  const hoverDotHtml = compactDots
    ? `<circle id="curveHoverDot" cx="0" cy="0" r="5.5" fill="${mainColor}" stroke="#fdfcf9" stroke-width="2" style="display:none;pointer-events:none;"/>`
    : '';

  svg.innerHTML = `
    <defs>
      <linearGradient id="energyAreaGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#0f9f6e" stop-opacity="0.22"/>
        <stop offset="100%" stop-color="#0f9f6e" stop-opacity="0.01"/>
      </linearGradient>
      <linearGradient id="valenceAreaGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#7c3aed" stop-opacity="0.18"/>
        <stop offset="100%" stop-color="#7c3aed" stop-opacity="0.01"/>
      </linearGradient>
    </defs>
    ${gridLines}
    ${xLabels.join('')}
    <path d="${areaPath}" fill="url(#${gradId})" />
    ${secondCurve}
    <path d="${mainPath}" fill="none" stroke="${mainColor}" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" />
    ${dotParts.join('')}
    ${hoverDotHtml}
  `;
}

export function showPointTip(evt, idx) {
  const t = state.preview && state.preview.tracks ? state.preview.tracks[idx] : null;
  const tip = document.getElementById('chartTooltip');
  if (!t || !tip || !tip.parentElement) return;
  const wrap = tip.parentElement.getBoundingClientRect();
  tip.innerHTML = `
    <div style="font-weight:800;font-size:14px;color:var(--ink);margin-bottom:4px;">
      #${t.new_pos} ${escapeHtml(t.title)} ${versionPillHtml(t.version_type, t.version_label)}
    </div>
    <div style="color:var(--muted);font-size:12px;margin-bottom:6px;">
      ${escapeHtml(t.singers.join(' / '))} · ${escapeHtml(t.sub_genre || t.primary_genre)}
    </div>
    <div style="font-size:12.5px;display:flex;gap:12px;">
      <span>能量 <strong style="color:#086346;">${t.energy.toFixed(1)}</strong></span>
      <span>情绪 <strong style="color:#7c3aed;">${t.valence.toFixed(1)}</strong></span>
      <span>BPM <strong>${t.bpm || '—'}</strong></span>
    </div>
    ${t.seam_to_next !== null ? `<div style="margin-top:5px;font-size:12px;color:var(--emerald-ink);font-weight:600;">与下一首衔接流畅度：${t.seam_to_next.toFixed(3)}</div>` : ''}
  `;
  tip.style.display = 'block';
  const left = Math.min(wrap.width - 280, Math.max(10, evt.clientX - wrap.left + 14));
  tip.style.left = left + 'px';
  tip.style.top = '8px';
}

export function hidePointTip() {
  const tip = document.getElementById('chartTooltip');
  if (tip) tip.style.display = 'none';
}
