/** Modals: Empirical Sort Proof, Compare 6 Modes, Apply Confirmation, and Snapshots / Undo. */

import { DISC_SVG, api, closeModal, coverThumbHtml, escapeHtml, showToast, state, versionPillHtml } from './api.js';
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

function miniCoverHtml(url) {
  if (!url) return `<div class="proof-mini-cover">${DISC_SVG}</div>`;
  return `<div class="proof-mini-cover"><img src="${escapeHtml(url)}" referrerpolicy="no-referrer" loading="lazy" alt="" onerror="this.parentElement.innerHTML=window.DISC_SVG"/></div>`;
}

function trackSpecsText(t) {
  const parts = [t.singers.join(' / ')];
  if (t.sub_genre || t.primary_genre) parts.push(t.sub_genre || t.primary_genre);
  parts.push(`能 ${t.energy.toFixed(1)}`);
  if (t.bpm) parts.push(`${t.bpm} BPM`);
  if (t.language) parts.push(t.language);
  return parts.join(' · ');
}

function renderDeltaPill(deltaText, tone) {
  return `<span class="proof-delta ${tone}">${escapeHtml(deltaText)}</span>`;
}

function neighborTagClass(tag) {
  const s = String(tag || '');
  if (s.includes('跨度大') || s.includes('较大') || s.includes('→')) return 'neutral';
  const bpmMatch = s.match(/^BPM 差 (\d+)/);
  if (bpmMatch && Number(bpmMatch[1]) >= 15) return 'neutral';
  return 'smooth';
}

function neighborTagTitle(tag) {
  const s = String(tag || '');
  if (s.includes('官方相似推荐')) {
    return '在 QQ 音乐曲库中互为官方「相似歌曲」直接推荐，曲风与听感高度接近（强关联）。';
  }
  if (s.includes('热门歌单')) {
    return '两首歌同时被收录在相同的 QQ 音乐热门公开歌单里，说明大众听歌场景或情绪氛围相近（场景关联）。';
  }
  if (s.includes('共同相似曲')) {
    return '两首歌在 QQ 音乐官方相似歌曲列表中存在多首共同推荐曲目，听感邻域接近。';
  }
  return '';
}

function renderNeighborRow(dirLabel, nb) {
  if (!nb) {
    const emptyText = dirLabel === '前接' ? '排在开场第 1 首' : '排在收尾末位';
    return `<div class="proof-neighbor-line" style="color:var(--muted);">${escapeHtml(emptyText)}</div>`;
  }
  const t = nb.track;
  const wrapPrefix = nb.is_loop_wrap ? '🔁 ' : '';
  const tagsHtml = (nb.smooth_tags || [])
    .map(tag => {
      const tip = neighborTagTitle(tag);
      const titleAttr = tip ? ` title="${escapeHtml(tip)}"` : '';
      return `<span class="proof-tag ${neighborTagClass(tag)}"${titleAttr}>${escapeHtml(tag)}</span>`;
    })
    .join('');
  return `
    <div class="proof-neighbor-line">
      <div class="proof-neighbor-top">
        <span class="proof-neighbor-dir">${escapeHtml(dirLabel)}</span>
        <span class="proof-neighbor-name">${wrapPrefix}#${t.pos} 《${escapeHtml(t.title)}》</span>
        <span style="font-size:11px;color:var(--muted);">能 ${t.energy.toFixed(1)}${t.bpm ? ` · ${t.bpm} BPM` : ''}${t.language ? ` · ${escapeHtml(t.language)}` : ''}</span>
      </div>
      ${tagsHtml ? `<div class="proof-tag-row">${tagsHtml}</div>` : ''}
    </div>`;
}

export async function openProofModal() {
  if (state.currentDirid === null || !state.preview) return;
  const p = state.preview;
  document.getElementById('proofModal').style.display = 'flex';
  const body = document.getElementById('proofBody');
  body.innerHTML = '<div style="color:var(--muted);padding:16px;">正在基于独立外部客观指标生成排序实证对比...</div>';
  try {
    const r = await api(`/api/playlists/${state.currentDirid}/proof`, {
      method: 'POST',
      body: JSON.stringify({
        mode: p.mode,
        mode_label: p.mode_label,
        ordered_indices: p.ordered_indices,
        is_custom_order: Boolean(p.is_custom_order),
        locked_positions: state.lockedPositions,
        loop_closure: Boolean(p.loop_closure),
      }),
    });

    const m = r.metrics || {};
    const metricCards = [];

    // 1. Energy hard jumps
    const ehj = m.energy_hard_jumps;
    if (ehj) {
      const diff = ehj.after - ehj.before;
      let tone = 'neutral';
      let pill = '持平';
      if (diff < 0) { tone = 'better'; pill = `减少 ${Math.abs(diff)} 次`; }
      else if (diff > 0) { tone = 'worse'; pill = `增加 ${diff} 次`; }
      else if (ehj.avg_step_after < ehj.avg_step_before - 0.05) {
        tone = 'better';
        pill = `均差 ${(ehj.avg_step_after - ehj.avg_step_before).toFixed(2)}`;
      }
      metricCards.push(`
        <div class="proof-metric-card">
          <div class="proof-metric-top">
            <span class="proof-metric-label" title="相邻两首歌的能量（动静强弱，0~10分）相差 ${ehj.threshold} 分以上的次数，例如高燃摇滚直切安静慢情歌。越少越不跳戏。">突兀动静硬切<span class="help-dot">?</span></span>
            <span class="proof-source-tag">动静落差</span>
          </div>
          <div class="proof-metric-val-row">
            <span class="proof-metric-val">${ehj.before} → ${ehj.after} 次</span>
            ${renderDeltaPill(pill, tone)}
          </div>
          <div class="proof-metric-foot">相邻能量平均差 ${ehj.avg_step_before.toFixed(2)} → <strong>${ehj.avg_step_after.toFixed(2)}</strong>（越低越丝滑）</div>
        </div>`);
    }

    // 2. Official BPM octave-aware span
    const bpm = m.official_bpm_span;
    if (bpm) {
      if (bpm.available) {
        const diff = bpm.after_avg - bpm.before_avg;
        const tone = diff < -0.2 ? 'better' : (diff > 0.2 ? 'worse' : 'neutral');
        const pill = Math.abs(diff) <= 0.2 ? '持平' : `${diff > 0 ? '+' : ''}${diff.toFixed(1)} BPM`;
        metricCards.push(`
          <div class="proof-metric-card">
            <div class="proof-metric-top">
              <span class="proof-metric-label" title="基于 QQ 音乐官方曲库真实 BPM（每分钟节拍数）计算相邻切歌的速度跨度，已自动兼容半拍/倍频衔接（如 70 接 140 BPM 视为同速）。越低越平稳。">相邻节奏快慢差 (BPM)<span class="help-dot">?</span></span>
              <span class="proof-source-tag">官方曲库</span>
            </div>
            <div class="proof-metric-val-row">
              <span class="proof-metric-val">${bpm.before_avg.toFixed(1)} → ${bpm.after_avg.toFixed(1)}</span>
              ${renderDeltaPill(pill, tone)}
            </div>
            <div class="proof-metric-foot">基于 ${bpm.after_pairs} 处有官方 BPM 的相邻切歌（含倍频衔接）</div>
          </div>`);
      } else {
        metricCards.push(`
          <div class="proof-metric-card">
            <div class="proof-metric-top">
              <span class="proof-metric-label" title="基于 QQ 音乐官方曲库真实 BPM 计算相邻切歌的速度跨度。">相邻节奏快慢差 (BPM)<span class="help-dot">?</span></span>
              <span class="proof-source-tag">官方曲库</span>
            </div>
            <div class="proof-metric-val-row">
              <span class="proof-metric-val">—</span>
              ${renderDeltaPill('数据不足', 'neutral')}
            </div>
            <div class="proof-metric-foot">仅 ${bpm.bpm_covered_tracks}/${r.total_tracks} 首有官方 BPM，不强行评估</div>
          </div>`);
      }
    }

    // 3. Language switches
    const lang = m.language_switches;
    if (lang) {
      if (lang.single_language) {
        const only = (lang.distinct_languages && lang.distinct_languages[0]) || '单一语种';
        metricCards.push(`
          <div class="proof-metric-card">
            <div class="proof-metric-top">
              <span class="proof-metric-label" title="相邻两首歌切换不同演唱语种的次数（如英语直切国语），越少听感越连贯。">语种硬切次数<span class="help-dot">?</span></span>
              <span class="proof-source-tag">官方语种</span>
            </div>
            <div class="proof-metric-val-row">
              <span class="proof-metric-val">0 → 0 次</span>
              ${renderDeltaPill('单一语种', 'neutral')}
            </div>
            <div class="proof-metric-foot">全歌单均为「${escapeHtml(only)}」，天然无跨语种硬切</div>
          </div>`);
      } else {
        const diff = lang.after - lang.before;
        const tone = diff < 0 ? 'better' : (diff > 0 ? 'worse' : 'neutral');
        const pill = diff < 0 ? `减少 ${Math.abs(diff)} 次` : (diff > 0 ? `增加 ${diff} 次` : '持平');
        metricCards.push(`
          <div class="proof-metric-card">
            <div class="proof-metric-top">
              <span class="proof-metric-label" title="相邻两首歌切换不同演唱语种的次数（如英语直切国语），越少听感越连贯。">语种硬切次数<span class="help-dot">?</span></span>
              <span class="proof-source-tag">官方语种</span>
            </div>
            <div class="proof-metric-val-row">
              <span class="proof-metric-val">${lang.before} → ${lang.after} 次</span>
              ${renderDeltaPill(pill, tone)}
            </div>
            <div class="proof-metric-foot">涉及语种：${escapeHtml((lang.distinct_languages || []).join(' / '))}</div>
          </div>`);
      }
    }

    // 4. QQ Music official graph / public playlist co-occurrence
    const gr = m.official_graph_hits;
    if (gr) {
      const grTip = '完全来自 QQ 音乐官方大数据（不依赖 AI 打分）：只要相邻两首歌「互为官方相似歌曲推荐」或「同时出现在同一个热门公开歌单里」，即计为 1 处官方背书的顺耳切歌（两类来源可能重合，总对数已去重）。';
      if (gr.has_graph_data) {
        const diff = gr.after - gr.before;
        const tone = diff > 0 ? 'better' : (diff < 0 ? 'worse' : 'neutral');
        const pill = diff > 0
          ? `+${diff} 对 · 占 ${gr.after_rate.toFixed(0)}%`
          : (diff < 0 ? `${diff} 对 · 占 ${gr.after_rate.toFixed(0)}%` : `占 ${gr.after_rate.toFixed(0)}%`);
        metricCards.push(`
          <div class="proof-metric-card">
            <div class="proof-metric-top">
              <span class="proof-metric-label" title="${escapeHtml(grTip)}">官方大数据认证顺耳切歌<span class="help-dot">?</span></span>
              <span class="proof-source-tag">QQ 音乐官方</span>
            </div>
            <div class="proof-metric-val-row">
              <span class="proof-metric-val">${gr.before} → ${gr.after} 对</span>
              ${renderDeltaPill(pill, tone)}
            </div>
            <div class="proof-metric-foot">全单共 ${gr.total_pairs} 处切歌 · 互为相似曲 ${gr.direct_before}→<strong>${gr.direct_after}</strong> 对 · 同现热门歌单 ${gr.shared_playlist_before}→<strong>${gr.shared_playlist_after}</strong> 对</div>
          </div>`);
      } else {
        metricCards.push(`
          <div class="proof-metric-card">
            <div class="proof-metric-top">
              <span class="proof-metric-label" title="${escapeHtml(grTip)}">官方大数据认证顺耳切歌<span class="help-dot">?</span></span>
              <span class="proof-source-tag">QQ 音乐官方</span>
            </div>
            <div class="proof-metric-val-row">
              <span class="proof-metric-val">—</span>
              ${renderDeltaPill('暂无交集', 'neutral')}
            </div>
            <div class="proof-metric-foot">歌单内曲目在官方相似推荐与热门歌单中暂无交集</div>
          </div>`);
      }
    }

    // 5. Release era span
    const era = m.release_era_span;
    if (era && era.available) {
      const diff = era.after_avg - era.before_avg;
      const tone = diff < -0.4 ? 'better' : (diff > 0.8 ? 'worse' : 'neutral');
      const pill = Math.abs(diff) <= 0.4 ? '持平' : `${diff > 0 ? '+' : ''}${diff.toFixed(1)} 年`;
      metricCards.push(`
        <div class="proof-metric-card">
          <div class="proof-metric-top">
            <span class="proof-metric-label" title="相邻两首歌官方发行年份的平均相差年数。相近年代的编曲音色更贴近；跨年代但曲风一致同样顺耳，仅供参考。">相邻发行年代差<span class="help-dot">?</span></span>
            <span class="proof-source-tag">官方年份</span>
          </div>
          <div class="proof-metric-val-row">
            <span class="proof-metric-val">${era.before_avg.toFixed(1)} → ${era.after_avg.toFixed(1)} 年</span>
            ${renderDeltaPill(pill, tone)}
          </div>
          <div class="proof-metric-foot">基于 ${era.after_pairs} 处有官方发行年份的相邻切歌</div>
        </div>`);
    }

    // 6. Cyclic loop seam (#N -> #1)
    const loop = m.loop_seam;
    if (loop) {
      const lb = loop.before;
      const la = loop.after;
      const seamDiff = la.seam_score - lb.seam_score;
      const eDiff = la.energy_diff - lb.energy_diff;
      let tone = 'neutral';
      let pill = loop.enabled ? '闭环已开' : '闭环未开';
      if (seamDiff >= 0.015 || (eDiff < -0.5 && seamDiff >= -0.005)) {
        tone = 'better';
        pill = seamDiff >= 0.005 ? `顺滑 +${seamDiff.toFixed(2)}` : `能量差 ${eDiff.toFixed(1)}`;
      } else if (seamDiff <= -0.015 && eDiff > 0.5) {
        tone = 'worse';
        pill = `顺滑 ${seamDiff.toFixed(2)}`;
      } else if (Math.abs(seamDiff) < 0.005 && Math.abs(eDiff) < 0.05) {
        pill = '持平';
      }
      metricCards.push(`
        <div class="proof-metric-card">
          <div class="proof-metric-top">
            <span class="proof-metric-label" title="列表循环播完最后一首自动回到第 1 首时的能量差，越低循环播完越不断档。">🔁 循环尾接首 (#${r.total_tracks} → #1)<span class="help-dot">?</span></span>
            <span class="proof-source-tag">${loop.enabled ? '闭环优化' : '开路对比'}</span>
          </div>
          <div class="proof-metric-val-row">
            <span class="proof-metric-val">能量差 ${lb.energy_diff.toFixed(1)} → ${la.energy_diff.toFixed(1)}</span>
            ${renderDeltaPill(pill, tone)}
          </div>
          <div class="proof-metric-foot">排后：《${escapeHtml(la.tail.title)}》→《${escapeHtml(la.head.title)}》· <span style="white-space:nowrap;">顺滑 ${lb.seam_score.toFixed(2)}→${la.seam_score.toFixed(2)}</span></div>
        </div>`);
    }

    // Jarring Top 3 Cases
    const casesHtml = (r.jarring_cases || []).length
      ? r.jarring_cases.map(c => {
          const ta = c.track_a;
          const tb = c.track_b;
          const bt = c.before_transition;
          const statusCls = c.resolution_status === 'separated' ? 'separated' : 'neutral';
          const contrastTagsHtml = (bt.contrast_tags || [])
            .map(tag => `<span class="proof-tag contrast">${escapeHtml(tag)}</span>`)
            .join('');
          return `
            <div class="proof-case-card">
              <div class="proof-case-head">
                <span class="proof-case-rank">排前最跳戏 #${c.rank} · 原第 #${c.orig_pos_a} → #${c.orig_pos_b} 位</span>
                <span class="proof-case-status ${statusCls}">${escapeHtml(c.resolution_summary)}</span>
              </div>
              <div class="proof-before-strip">
                <div class="proof-strip-eyebrow">
                  <span>排前硬切现场（原本紧挨播放）</span>
                  <span style="font-weight:600;color:#78230b;">原接缝参考 ${bt.seam_score.toFixed(3)}</span>
                </div>
                <div class="proof-pair-row">
                  <div class="proof-mini-track">
                    ${miniCoverHtml(ta.cover_url)}
                    <div style="min-width:0;">
                      <div class="proof-mini-title">原 #${c.orig_pos_a} 《${escapeHtml(ta.title)}》</div>
                      <div class="proof-mini-meta">${escapeHtml(trackSpecsText(ta))}</div>
                    </div>
                  </div>
                  <div class="proof-cut-arrow">⚡ 硬切 →</div>
                  <div class="proof-mini-track">
                    ${miniCoverHtml(tb.cover_url)}
                    <div style="min-width:0;">
                      <div class="proof-mini-title">原 #${c.orig_pos_b} 《${escapeHtml(tb.title)}》</div>
                      <div class="proof-mini-meta">${escapeHtml(trackSpecsText(tb))}</div>
                    </div>
                  </div>
                </div>
                <div class="proof-tag-row">${contrastTagsHtml}</div>
              </div>
              <div class="proof-after-grid">
                <div class="proof-after-box">
                  <div class="proof-after-head">
                    <span>《${escapeHtml(ta.title)}》排后移至 #${c.track_a_after.new_pos}</span>
                    <span class="badge">能 ${ta.energy.toFixed(1)}</span>
                  </div>
                  ${renderNeighborRow('前接', c.track_a_after.prev_neighbor)}
                  ${renderNeighborRow('后接', c.track_a_after.next_neighbor)}
                </div>
                <div class="proof-after-box">
                  <div class="proof-after-head">
                    <span>《${escapeHtml(tb.title)}》排后移至 #${c.track_b_after.new_pos}</span>
                    <span class="badge">能 ${tb.energy.toFixed(1)}</span>
                  </div>
                  ${renderNeighborRow('前接', c.track_b_after.prev_neighbor)}
                  ${renderNeighborRow('后接', c.track_b_after.next_neighbor)}
                </div>
              </div>
            </div>`;
        }).join('')
      : '<div class="health-empty">曲目数量不足 2 首，暂无切歌案例可对比。</div>';

    // Conditional Zero-Presence Cross-Album Duplicate Neutral Reminder
    const dupGroups = r.cross_album_duplicates || [];
    const dupSectionHtml = dupGroups.length
      ? `
        <div class="proof-dup-note">
          <div class="proof-dup-head">顺手提醒 · 发现 ${dupGroups.length} 组不同专辑/版本的同名曲目</div>
          <div class="proof-dup-desc">QQ 音乐官方仅拦截完全同 ID 重复，同一首歌跨专辑/精选集/多版本收录时不会拦截；如为刻意保留（例如原版 + 现场版），直接忽略即可。</div>
          ${dupGroups.map(g => `
            <div class="proof-dup-group">
              <div class="proof-dup-hint">《${escapeHtml(g.display_title)}》 · ${escapeHtml(g.hint)}</div>
              ${g.entries.map(e => `
                <div class="proof-dup-entry">
                  <div class="song-cell" style="min-width:0;">
                    ${coverThumbHtml(e.cover_url)}
                    <div style="min-width:0;">
                      <div class="song-title" style="font-size:13.5px;">#${e.pos} ${escapeHtml(e.title)}${versionPillHtml(e.version_type, e.version_label)}</div>
                      <div class="song-meta">${escapeHtml(e.singers.join(' / '))}${e.album ? ' · 《' + escapeHtml(e.album) + '》' : ''}</div>
                    </div>
                  </div>
                </div>`).join('')}
            </div>`).join('')}
        </div>`
      : '';

    const fref = r.fusion_reference || {};
    body.innerHTML = `
      <div class="proof-summary">
        <div class="proof-head-row">
          <div>
            <div class="proof-headline${r.order_changed ? '' : ' neutral'}">${escapeHtml(r.headline)}</div>
            <div class="proof-sub">${escapeHtml(r.summary_note)}</div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <span class="badge tracked">${escapeHtml(r.mode_label)}</span>
            <span class="badge">共 ${r.total_tracks} 首</span>
          </div>
        </div>
        <div class="proof-method-note">
          <span>以下外部客观指标独立于 AI 内部融合分，方便你用真实听感与官方曲库数据交叉验货（只读展示，绝不改歌单）。</span>
          <span>内部顺滑度参考：${Number(fref.score_before || 0).toFixed(3)} → <strong>${Number(fref.score_after || 0).toFixed(3)}</strong></span>
        </div>
      </div>

      <div class="proof-section">
        <div class="proof-section-title">
          <span>1. 独立外部客观指标前后对比</span>
          <span class="proof-section-hint">基于全歌单 ${m.total_pairs || 0} 处相邻切歌统计</span>
        </div>
        <div class="proof-metrics-grid">${metricCards.join('')}</div>
      </div>

      <div class="proof-section">
        <div class="proof-section-title">
          <span>2. 排前最跳戏 Top 3 硬切 vs 排后新邻接</span>
          <span class="proof-section-hint">肉眼直验：原本最突兀的切歌拆去了哪里</span>
        </div>
        <div class="proof-case-list">${casesHtml}</div>
      </div>

      ${dupSectionHtml}`;
  } catch (err) {
    body.innerHTML = `<div style="color:var(--rose);padding:12px;">${escapeHtml(err.message)}</div>`;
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
    if (data.damaged_count) showToast("部分历史快照损坏，已跳过。", true);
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
