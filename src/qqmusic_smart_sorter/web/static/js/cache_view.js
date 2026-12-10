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
  if (!btn) return;
  btn.disabled = true;
  const oldLabel = btn.textContent;
  btn.textContent = '正在增量补全 AI 版本识别...';
  try {
    const res = await api('/api/cache/refresh_versions', {
      method: 'POST',
      body: JSON.stringify({}),
    });
    showToast(res.message || '增量补全完成！');
    await loadCacheLibrary();
  } catch (err) {
    showToast(err.message, true);
  } finally {
    btn.disabled = false;
    btn.textContent = oldLabel;
  }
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
