/** Empirical Sort Proof & Compare 6 Modes modals (read-only analysis UI). */

import { DISC_SVG, api, coverThumbHtml, escapeHtml, state, versionPillHtml } from './api.js';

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

let _proofSeq = 0;
let _compareSeq = 0;

export async function openProofModal() {
  if (state.currentDirid === null || !state.preview) return;
  const dirid = state.currentDirid;
  const seq = ++_proofSeq;
  const p = state.preview;
  const modal = document.getElementById('proofModal');
  modal.style.display = 'flex';
  const body = document.getElementById('proofBody');
  body.innerHTML = '<div style="color:var(--muted);padding:16px;">正在基于独立外部客观指标生成排序实证对比...</div>';
  try {
    const r = await api(`/api/playlists/${dirid}/proof`, {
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
    if (seq !== _proofSeq || state.currentDirid !== dirid || modal.style.display === 'none') return;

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
    const verdict = r.verdict || (r.order_changed ? 'improved' : 'unchanged');
    const verdictLabel = r.verdict_label || (r.order_changed ? '已对比' : '持平');
    const verdictCls = verdict === 'improved'
      ? 'improved'
      : (verdict === 'mixed' ? 'mixed' : (verdict === 'regressed' ? 'regressed' : 'neutral'));
    const headlineCls = verdict === 'improved'
      ? ''
      : (verdict === 'mixed' ? ' mixed' : (verdict === 'regressed' ? ' regressed' : ' neutral'));

    const actualProviderKey = r.provider_key || p.provider_key || '';
    const isNativeEstimate = Boolean(r.is_native_estimate) || actualProviderKey.startsWith('native_only');
    const engineLabel = isNativeEstimate ? '无 Key 原生模式（规则估计）' : (actualProviderKey || '当前特征引擎');
    const nativeNoteHtml = isNativeEstimate
      ? `<div class="proof-engine-note">说明：本歌单当前采用<strong>无 Key 原生模式</strong>，能量与情绪分数为官方标签规则估计值；下方 BPM、语种、相似图谱与发行年代均直接来自 QQ 音乐官方曲库。</div>`
      : '';

    const improvements = Array.isArray(r.improvements) ? r.improvements : [];
    const regressions = Array.isArray(r.regressions) ? r.regressions : [];
    const breakdownHtml = (improvements.length && regressions.length) || regressions.length
      ? `<div class="proof-breakdown">
          ${improvements.length ? `<div><strong style="color:var(--emerald-ink);">改善项：</strong>${escapeHtml(improvements.join(' · '))}</div>` : ''}
          ${regressions.length ? `<div><strong style="color:var(--rose);">退步 / 需注意：</strong>${escapeHtml(regressions.join(' · '))}</div>` : ''}
        </div>`
      : '';

    const cov = r.coverage || {};
    const bpmCovText = cov.bpm_tracks !== undefined
      ? `BPM 覆盖 ${cov.bpm_tracks}/${r.total_tracks} 首`
      : (m.official_bpm_span ? `BPM 覆盖 ${m.official_bpm_span.bpm_covered_tracks}/${r.total_tracks} 首` : '');
    const loopScopeText = r.loop_closure ? '含尾→首循环' : '首尾开路';

    body.innerHTML = `
      <div class="proof-summary">
        <div class="proof-head-row">
          <div>
            <div class="proof-headline${headlineCls}">${escapeHtml(r.headline)}</div>
            <div class="proof-sub">${escapeHtml(r.summary_note)}</div>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
            <span class="proof-verdict-pill ${verdictCls}">${escapeHtml(verdictLabel)}</span>
            <span class="badge tracked">${escapeHtml(r.mode_label)}</span>
            <span class="badge">共 ${r.total_tracks} 首</span>
          </div>
        </div>
        ${breakdownHtml}
        ${nativeNoteHtml}
        <div class="proof-method-note">
          <span>实际引擎：<strong>${escapeHtml(engineLabel)}</strong> · 统计口径：${escapeHtml(loopScopeText)}（只读核验，绝不改歌单）。</span>
          <span>内部顺滑度参考：${Number(fref.score_before || 0).toFixed(3)} → <strong>${Number(fref.score_after || 0).toFixed(3)}</strong></span>
        </div>
      </div>

      <div class="proof-section">
        <div class="proof-section-title">
          <span>1. 独立外部客观指标前后对比</span>
          <span class="proof-section-hint">全单 ${m.total_pairs || 0} 处切歌${bpmCovText ? ` · ${bpmCovText}` : ''}</span>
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
    if (seq !== _proofSeq || modal.style.display === 'none') return;
    body.innerHTML = `
      <div class="inline-error-box" style="margin-bottom:10px;">生成实证对比失败：${escapeHtml(err.message)}</div>
      <button class="btn sm soft-emerald" type="button" onclick="openProofModal()">重新生成对比</button>`;
  }
}

export async function openCompareModal(overrideLoopClosure = null) {
  if (state.currentDirid === null) return;
  const dirid = state.currentDirid;
  const seq = ++_compareSeq;
  const p = state.preview;
  const useLoop = overrideLoopClosure !== null
    ? Boolean(overrideLoopClosure)
    : Boolean(p ? p.loop_closure : state.loopClosure);

  const modal = document.getElementById('compareModal');
  modal.style.display = 'flex';
  const body = document.getElementById('compareBody');
  body.innerHTML = '<div style="color:var(--muted);padding:14px;">正在按统一口径计算 6 种全单方案...</div>';
  try {
    const data = await api(`/api/playlists/${dirid}/compare`, {
      method: 'POST',
      body: JSON.stringify({
        locked_positions: state.lockedPositions,
        shuffle_seed: state.shuffleSeed,
        loop_closure: useLoop,
      }),
    });
    if (seq !== _compareSeq || state.currentDirid !== dirid || modal.style.display === 'none') return;
    const rows = data.comparisons || [];
    const baseScore = rows.length ? rows[0].score_before.toFixed(3) : '—';
    const actualEngine = p ? (p.is_native_engine ? '无 Key 原生模式（规则估计）' : p.provider_key) : '';
    const scopeLabel = useLoop ? '含尾→首循环（闭环）' : '线性首尾（不含循环）';

    body.innerHTML = `
      <div class="compare-toolbar">
        <div>
          <strong>统一打分口径：</strong>${escapeHtml(scopeLabel)} · 全部 6 种全单方案排前基准一致（<strong>${baseScore}</strong>）${actualEngine ? ` · 引擎：${escapeHtml(actualEngine)}` : ''}
          <div style="font-size:11.5px;color:var(--muted);margin-top:2px;">「增量精准插空」属于只排新歌的日常维护模式，不列入全单重排比较。</div>
        </div>
        <button class="btn sm soft-emerald" type="button" onclick="openCompareModal(${!useLoop})">
          切换为「${useLoop ? '线性首尾' : '含尾→首循环'}」对比
        </button>
      </div>
      <table class="tracks">
        <thead>
          <tr><th>全单方案</th><th>顺滑度 (排前→排后)</th><th>最弱接缝</th><th>尾→首循环</th><th>曲序骨架（首 / 中 / 尾）</th><th></th></tr>
        </thead>
        <tbody>
          ${rows.map(c => {
            const isCurrent = p && p.mode === c.mode;
            const subParts = [];
            if (isCurrent) subParts.push('当前预览');
            if (c.block_count) subParts.push(`${c.block_count} 个区块`);
            subParts.push(useLoop ? '🔁 闭环口径' : '线性口径');
            const loopCell = (c.loop_seam_after !== null && c.loop_seam_after !== undefined)
              ? `${c.loop_seam_before !== null && c.loop_seam_before !== undefined ? `${c.loop_seam_before.toFixed(3)} → ` : ''}<strong>${c.loop_seam_after.toFixed(3)}</strong>`
              : '—';
            return `
            <tr class="${isCurrent ? 'compare-active-row' : ''}">
              <td>
                <div style="font-weight:700;color:var(--ink);">${escapeHtml(c.label)}</div>
                <div class="genre-sub">${escapeHtml(subParts.join(' · '))}</div>
              </td>
              <td>${c.score_before.toFixed(3)} → <strong>${c.score_after.toFixed(3)}</strong> <span class="kpi-delta-pill ${c.delta_pct >= 0 ? 'pos' : 'neg'}" style="font-size:11px;padding:1px 7px;">${c.delta_pct >= 0 ? '+' : ''}${c.delta_pct}%</span></td>
              <td>${c.min_seam_before.toFixed(3)} → <strong>${c.min_seam_after.toFixed(3)}</strong></td>
              <td style="white-space:nowrap;">${loopCell}</td>
              <td style="font-size:12px;color:var(--ink-2);line-height:1.55;">1. ${escapeHtml(c.head_title)}<br/>… ${escapeHtml(c.mid_title)}<br/>尾. ${escapeHtml(c.tail_title)}</td>
              <td><button class="btn sm soft-emerald" type="button" onclick="closeModal('compareModal'); adoptComparedMode('${c.mode}', ${useLoop}, ${Number(data.shuffle_seed ?? state.shuffleSeed) || 0})">${isCurrent ? '保持' : '采用'}</button></td>
            </tr>`;
          }).join('')}
        </tbody>
      </table>`;
  } catch (err) {
    if (seq !== _compareSeq || modal.style.display === 'none') return;
    body.innerHTML = `
      <div class="inline-error-box" style="margin-bottom:10px;">比较 6 种全单方案失败：${escapeHtml(err.message)}</div>
      <button class="btn sm soft-emerald" type="button" onclick="openCompareModal(${useLoop})">重新计算</button>`;
  }
}
