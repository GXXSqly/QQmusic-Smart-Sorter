/** Cached Songs SQLite Library Browser & Incremental AI Version Backfill. */

import { api, coverThumbHtml, escapeHtml, showToast, state, versionPillHtml } from './api.js';

export function updateCacheIndicators(cs) {
  if (!cs) return;
  const el = document.getElementById('tabCacheCount');
  if (el) el.textContent = String(cs.native_songs);
}

export function debouncedLoadCache() {
  clearTimeout(state.cacheSearchTimer);
  state.cacheSearchTimer = setTimeout(() => loadCacheLibrary(), 180);
}

export function setCacheVersionFilter(btn, ver) {
  state.cacheVersionFilter = ver;
  document.querySelectorAll('.filter-pill').forEach(el => el.classList.remove('active'));
  btn.classList.add('active');
  loadCacheLibrary();
}

export async function loadCacheLibrary() {
  const q = encodeURIComponent(document.getElementById('cacheSearchInput').value || '');
  const ver = encodeURIComponent(state.cacheVersionFilter || '');
  const tbody = document.getElementById('cacheTbody');
  tbody.innerHTML = '<tr><td colspan="7" style="padding:24px;text-align:center;color:var(--muted);">正在读取本地 SQLite 缓存...</td></tr>';
  try {
    const data = await api(`/api/cache/songs?q=${q}&version=${ver}&limit=500`);
    updateCacheIndicators(data.stats);
    document.getElementById('cacheTotalBadge').textContent = `共缓存 ${data.stats.native_songs} 首`;
    document.getElementById('cacheDbInfo').textContent =
      `数据库文件：${data.db_path}（${data.db_size_kb} KB） · AI 画像 ${data.stats.ai_profiles} 条 · 已整理歌单 ${data.stats.tracked_playlists} 个`;
    document.getElementById('cacheShownCount').textContent = `当前显示 ${data.songs.length} 首`;

    const upgradeBanner = document.getElementById('cacheUpgradeBanner');
    const missingCnt = Number(data.missing_version_count || 0);
    if (upgradeBanner) {
      if (missingCnt > 0 && data.default_provider_key && !data.default_provider_key.startsWith('native_only')) {
        upgradeBanner.style.display = 'flex';
        document.getElementById('cacheUpgradeText').innerHTML =
          `检测到 <strong>${missingCnt} 首</strong> 早期入库的旧缓存缺少 AI 细粒度版本识别（如区分原唱 / 翻唱 / 合唱 Live），可按需增量补全，不重复处理已有记录。`;
      } else {
        upgradeBanner.style.display = 'none';
      }
    }

    if (!data.songs.length) {
      tbody.innerHTML = '<tr><td colspan="7" style="padding:28px;text-align:center;color:var(--muted);">没有符合条件的已缓存歌曲</td></tr>';
      return;
    }
    tbody.innerHTML = data.songs.map(s => {
      const p = s.profile;
      const albumText = s.album ? ` · 《${escapeHtml(s.album)}》` : '';
      return `
        <tr>
          <td>
            <div class="song-cell">
              ${coverThumbHtml(s.cover_url)}
              <div style="min-width:0;">
                <div class="song-title">${escapeHtml(s.title)}${versionPillHtml(s.version_type, s.version_label)}</div>
                <div class="song-meta">${escapeHtml((s.singers || []).join(' / '))}${albumText}</div>
              </div>
            </div>
          </td>
          <td>
            <div class="genre-main">${escapeHtml(p ? p.primary_genre : (s.genre || '—'))}</div>
            <div class="genre-sub">${escapeHtml(p ? p.sub_genre : '未生成 AI 画像')}</div>
          </td>
          <td>
            ${p ? `
              <div class="meter-pair">
                <div class="meter-row"><span style="min-width:40px;white-space:nowrap;">能 ${p.energy.toFixed(1)}</span><div class="meter-bar"><div class="meter-fill-e" style="width:${Math.round(p.energy * 10)}%"></div></div></div>
                <div class="meter-row"><span style="min-width:40px;white-space:nowrap;">情 ${p.valence.toFixed(1)}</span><div class="meter-bar"><div class="meter-fill-v" style="width:${Math.round(p.valence * 10)}%"></div></div></div>
              </div>` : '<span style="color:var(--muted-2);">—</span>'}
          </td>
          <td style="font-weight:600;color:var(--muted);">${s.bpm || '—'}</td>
          <td><div class="vibe-text">${escapeHtml(p ? p.vibe_summary : '—')}</div></td>
          <td style="font-size:11.5px;color:var(--muted);">${escapeHtml((s.native_updated_at || '').replace('T', ' ').slice(0, 16))}</td>
          <td><button class="btn sm danger" onclick="deleteCachedSong(${s.song_id}, '${escapeHtml(s.title).replace(/'/g, '')}')">重置</button></td>
        </tr>`;
    }).join('');
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="7" style="padding:20px;color:var(--rose);">${escapeHtml(err.message)}</td></tr>`;
  }
}

export async function backfillMissingVersions() {
  const btn = document.getElementById('cacheUpgradeBtn');
  const progressWrap = document.getElementById('cacheUpgradeProgressWrap');
  const progressText = document.getElementById('cacheUpgradeProgressText');
  const progressPct = document.getElementById('cacheUpgradePercent');
  const barFill = document.getElementById('cacheUpgradeBarFill');
  if (!btn) return;

  btn.disabled = true;
  const oldLabel = btn.textContent;
  btn.textContent = '补全进行中...';
  if (progressWrap) progressWrap.style.display = 'flex';
  if (progressText) progressText.textContent = '正在扫描缺少 AI 版本识别的旧缓存曲目...';
  if (progressPct) progressPct.textContent = '0%';
  if (barFill) barFill.style.width = '4%';

  const pollTimer = setInterval(async () => {
    try {
      const p = await api('/api/cache/refresh_versions/progress');
      const pct = Math.max(4, Number(p.percent || 0));
      if (progressText && p.message) progressText.textContent = p.message;
      if (progressPct) {
        progressPct.textContent = p.total > 0 ? `${p.current}/${p.total} (${p.percent}%)` : `${p.percent}%`;
      }
      if (barFill) barFill.style.width = `${pct}%`;
    } catch (_) {
      // Ignore transient poll errors while main request runs
    }
  }, 450);

  try {
    const res = await api('/api/cache/refresh_versions', {
      method: 'POST',
      body: JSON.stringify({}),
    });
    if (barFill) barFill.style.width = '100%';
    if (progressPct) progressPct.textContent = '100%';
    if (progressText) progressText.textContent = res.message || '补全完成！';
    showToast(res.message || '增量补全完成！');
    await loadCacheLibrary();
    renderBackfillResultModal(res);
  } catch (err) {
    showToast(err.message, true);
  } finally {
    clearInterval(pollTimer);
    btn.disabled = false;
    btn.textContent = oldLabel;
    if (progressWrap) progressWrap.style.display = 'none';
  }
}

function renderBackfillResultModal(res) {
  const modal = document.getElementById('backfillResultModal');
  const body = document.getElementById('backfillResultBody');
  if (!modal || !body) return;

  const changes = Array.isArray(res.changes) ? res.changes : [];
  const breakdown = res.version_breakdown || {};
  const breakdownHtml = Object.entries(breakdown)
    .map(([label, cnt]) => `<span class="badge tracked">${escapeHtml(label)} ${cnt} 首</span>`)
    .join(' ');

  const changesHtml = changes.length
    ? changes.map(item => `
        <div class="health-item">
          <div class="song-cell" style="flex:1;min-width:220px;">
            ${coverThumbHtml(item.cover_url)}
            <div style="min-width:0;">
              <div class="song-title">${escapeHtml(item.title)}</div>
              <div class="song-meta">${escapeHtml((item.singers || []).join(' / '))}${item.album ? ' · 《' + escapeHtml(item.album) + '》' : ''}</div>
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:4px;flex-wrap:wrap;">
            ${versionPillHtml(item.old_version_type, item.old_version_label)}
            <span class="diff-arrow">→</span>
            ${versionPillHtml(item.new_version_type, item.new_version_label)}
          </div>
        </div>`).join('')
    : `<div class="health-empty">✓ 本次复核的 ${res.updated_count || 0} 首曲目均经 AI 确认版本准确，未发现隐藏翻唱或误标曲目！</div>`;

  body.innerHTML = `
    <div class="health-summary">
      <div class="health-head-row">
        <div>
          <div class="health-grade">已完成 ${res.updated_count || 0} 首旧缓存的 AI 细粒度版本识别</div>
          <div style="font-size:12.5px;color:var(--muted);margin-top:4px;">${escapeHtml(res.message || '')}</div>
        </div>
        <span class="badge ${changes.length ? 'diff' : 'tracked'}">
          ${changes.length ? `共纠正 ${changes.length} 首标签` : '全部核验无误'}
        </span>
      </div>
      ${breakdownHtml ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:12px;">${breakdownHtml}</div>` : ''}
    </div>

    <div class="health-section">
      <div class="health-section-title">识别前后版本标签变化明细（旧规则 → AI 精细识别）</div>
      <div class="health-list">${changesHtml}</div>
    </div>

    <div style="margin-top:16px;font-size:12px;color:var(--muted);line-height:1.6;">
      💡 <strong>生效位置</strong>：更新后的精细版本已永久存入本地 SQLite，将自动作用于「已缓存库」版本筛选、「歌单体检」非原唱清点，以及排序算法中录音室与 Live/翻唱/Remix 之间的顺滑衔接权重。
    </div>`;

  modal.style.display = 'flex';
}

export async function deleteCachedSong(songId, title) {
  if (!confirm(`确定要清除《${title}》的本地缓存吗？下次打开包含这首歌的歌单时会重新拉取并让 Gemini 4 Neon 重新分析。`)) return;
  try {
    await api(`/api/cache/songs/${songId}`, { method: 'DELETE' });
    showToast(`已重置《${title}》的本地缓存`);
    await loadCacheLibrary();
  } catch (err) {
    showToast(err.message, true);
  }
}
