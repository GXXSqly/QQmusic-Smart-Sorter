/** Cached Songs SQLite Library Browser & Incremental AI Version Backfill. */

import { api, coverThumbHtml, escapeHtml, showToast, state, versionPillHtml } from './api.js';

const CACHE_PAGE_SIZE = 100;
let _cacheOffset = 0;
let _cacheLoadedCount = 0;
let _cacheTotalMatched = 0;
let _cacheRequestSeq = 0;
let _cacheLoadingMore = false;

function renderCacheSongRows(songs) {
  return songs.map(s => {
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
        <td><button class="btn sm danger" type="button" onclick="deleteCachedSong(${s.song_id}, '${escapeHtml(s.title).replace(/'/g, '')}')">重置</button></td>
      </tr>`;
  }).join('');
}

function updateCachePaginationUi() {
  const shownEl = document.getElementById('cacheShownCount');
  if (shownEl) {
    shownEl.textContent = _cacheTotalMatched > _cacheLoadedCount
      ? `当前显示 ${_cacheLoadedCount} / 共匹配 ${_cacheTotalMatched} 首`
      : `当前显示 ${_cacheLoadedCount} 首`;
  }
  const wrap = document.getElementById('cacheLoadMoreWrap');
  const btn = document.getElementById('cacheLoadMoreBtn');
  if (!wrap || !btn) return;
  const remaining = Math.max(0, _cacheTotalMatched - _cacheLoadedCount);
  if (remaining > 0) {
    wrap.style.display = 'flex';
    btn.disabled = _cacheLoadingMore;
    btn.textContent = _cacheLoadingMore
      ? '正在加载更多曲目...'
      : `加载更多曲目（剩余 ${remaining} 首）`;
  } else {
    wrap.style.display = 'none';
  }
}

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

export function setCacheScope(scope) {
  state.cacheScope = scope === 'account' ? 'account' : 'all';
  const allBtn = document.getElementById('cacheScopeAll');
  const accBtn = document.getElementById('cacheScopeAccount');
  if (allBtn) allBtn.classList.toggle('active', state.cacheScope === 'all');
  if (accBtn) accBtn.classList.toggle('active', state.cacheScope === 'account');
  loadCacheLibrary();
}

let libraryPage = null;

function confirmBackfill(vector) {
  const page = libraryPage;
  if (!page || page.scope !== (state.cacheScope || 'all')) {
    showToast('请等待曲库刷新后再选择补全。', true);
    return null;
  }
  const count = vector ? page.missing_embedding_count : page.missing_version_count;
  const scope = page.scope === 'all' ? '本机全部账号的共享曲库' : '当前账号关联曲库';
  const lyric = vector ? '' : '可能包含最多 4 个关联歌单标题。'
    + (page.include_lyric ? '可能包含最多 140 字歌词。' : '不发送歌词。');
  if (!count || !confirm(`要为${scope}中缺少${vector ? '向量' : '版本'}的 ${count} 首歌补全吗？搜索和分页只影响展示。\n服务 ${page.service} · ${page.default_provider_key}\n${lyric}可能产生费用。`)) return null;
  return { scope: page.scope, task_version: page.task_version, confirm_all: page.scope === 'all' };
}

export async function loadCacheLibrary(options = {}) {
  const append = Boolean(options && options.append);
  if (append && (_cacheLoadingMore || _cacheLoadedCount >= _cacheTotalMatched)) return;
  const previousPage = libraryPage;
  libraryPage = null;
  const seq = ++_cacheRequestSeq;
  const q = encodeURIComponent(document.getElementById('cacheSearchInput').value || '');
  const ver = encodeURIComponent(state.cacheVersionFilter || '');
  const scope = encodeURIComponent(state.cacheScope || 'all');
  const tbody = document.getElementById('cacheTbody');
  const reqOffset = append ? _cacheOffset : 0;

  if (append) {
    _cacheLoadingMore = true;
    updateCachePaginationUi();
  } else {
    _cacheOffset = 0;
    _cacheLoadedCount = 0;
    _cacheTotalMatched = 0;
    const wrap = document.getElementById('cacheLoadMoreWrap');
    if (wrap) wrap.style.display = 'none';
    tbody.innerHTML = '<tr><td colspan="7" style="padding:24px;text-align:center;color:var(--muted);">正在读取本地 SQLite 缓存...</td></tr>';
  }

  try {
    const data = await api(
      `/api/cache/songs?q=${q}&version=${ver}&scope=${scope}&limit=${CACHE_PAGE_SIZE}&offset=${reqOffset}`
    );
    if (seq !== _cacheRequestSeq) return;
    if (append && previousPage?.task_version !== data.task_version) return loadCacheLibrary();
    libraryPage = data;
    updateCacheIndicators(data.stats);
    const totalAll = Number(data.total_native_count ?? data.stats.native_songs ?? 0);
    const totalAcc = Number(data.account_song_count ?? 0);
    const allBtn = document.getElementById('cacheScopeAll');
    const accBtn = document.getElementById('cacheScopeAccount');
    if (allBtn) {
      allBtn.classList.toggle('active', data.scope !== 'account');
      allBtn.textContent = `全部本机缓存 (${totalAll})`;
    }
    if (accBtn) {
      accBtn.classList.toggle('active', data.scope === 'account');
      accBtn.textContent = `仅看当前账号歌单 (${totalAcc})`;
    }
    const scopeHint = document.getElementById('cacheScopeHint');
    if (scopeHint) {
      scopeHint.innerHTML = data.active_account_logged_in
        ? `💡 <strong>共享与隔离说明：</strong>本机歌曲资料与画像跨账号共享，补全按所选范围处理；当前账号（<strong>${escapeHtml(data.active_account_label || '已登录')}</strong>）已打开或整理过的歌单共关联 <strong>${totalAcc} 首</strong> 曲目，各账号歌单目录与基线严格隔离存档。`
        : '💡 <strong>共享与隔离说明：</strong>本机歌曲资料与画像跨账号共享；扫码登录后可按当前账号歌单筛选对应曲目。';
    }

    document.getElementById('cacheTotalBadge').textContent = data.scope === 'account'
      ? `当前账号关联 ${totalAcc} 首`
      : `本机共缓存 ${totalAll} 首`;
    document.getElementById('cacheDbInfo').textContent =
      `数据库文件：${data.db_path}（${data.db_size_kb} KB） · AI 画像 ${data.stats.ai_profiles} 条 · 当前账号已整理歌单 ${data.stats.tracked_playlists} 个`;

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

    const embBanner = document.getElementById('cacheEmbBanner');
    const missingEmbCnt = Number(data.missing_embedding_count || 0);
    if (embBanner) {
      if (missingEmbCnt > 0 && !(state.status && state.status.demo_mode) && data.default_provider_key && !data.default_provider_key.startsWith('native_only')) {
        embBanner.style.display = 'flex';
        document.getElementById('cacheEmbText').innerHTML =
          `检测到 <strong>${missingEmbCnt} 首</strong> 缓存曲目缺少真实语义向量（Embedding，排序时仅回退至词频匹配）。点右侧一键极速补全（<strong>仅补向量、不重跑大模型打标</strong>，耗时数秒且费用极低）。`;
      } else {
        embBanner.style.display = 'none';
      }
    }

    const songs = Array.isArray(data.songs) ? data.songs : [];
    _cacheTotalMatched = Number(data.total_matched ?? (reqOffset + songs.length));

    if (!append && !songs.length) {
      _cacheLoadedCount = 0;
      _cacheOffset = 0;
      const emptyText = data.scope === 'account' && Number(data.account_song_count || 0) === 0
        ? '当前账号尚无已打开或已整理的歌单曲目缓存；点左侧任意歌单加载后会自动归属统计，也可切换到「全部本机缓存」查看共享曲库。'
        : '没有符合条件的已缓存歌曲';
      tbody.innerHTML = `<tr><td colspan="7" style="padding:28px;text-align:center;color:var(--muted);line-height:1.6;">${emptyText}</td></tr>`;
      updateCachePaginationUi();
      return;
    }

    const rowsHtml = renderCacheSongRows(songs);
    if (append) {
      tbody.insertAdjacentHTML('beforeend', rowsHtml);
      _cacheLoadedCount += songs.length;
    } else {
      tbody.innerHTML = rowsHtml;
      _cacheLoadedCount = songs.length;
    }
    _cacheOffset = reqOffset + songs.length;
    updateCachePaginationUi();
  } catch (err) {
    if (seq !== _cacheRequestSeq) return;
    if (err.status === 409 && !options.reloaded) {
      await api('/api/settings');
      if (seq === _cacheRequestSeq) return loadCacheLibrary({reloaded: true});
      return;
    }
    if (append) {
      showToast(err.message, true);
    } else {
      tbody.innerHTML = `<tr><td colspan="7" style="padding:20px;color:var(--rose);">${escapeHtml(err.message)}</td></tr>`;
    }
  } finally {
    if (seq === _cacheRequestSeq) {
      _cacheLoadingMore = false;
      updateCachePaginationUi();
    }
  }
}

export async function loadMoreCacheSongs() {
  return loadCacheLibrary({ append: true });
}

export async function backfillMissingVersions() {
  const task = confirmBackfill(false);
  if (!task) return;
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

  let pollStopped = false;
  let pollTimer = null;
  const pollLoop = async () => {
    if (pollStopped) return;
    try {
      const p = await api('/api/cache/refresh_versions/progress');
      if (pollStopped) return;
      const pct = Math.max(4, Number(p.percent || 0));
      if (progressText && p.message) progressText.textContent = p.message;
      if (progressPct) {
        progressPct.textContent = p.total > 0 ? `${p.current}/${p.total} (${p.percent}%)` : `${p.percent}%`;
      }
      if (barFill) barFill.style.width = `${pct}%`;
    } catch (_) {
      // Ignore transient poll errors while main request runs
    } finally {
      if (!pollStopped) pollTimer = setTimeout(pollLoop, 450);
    }
  };
  pollTimer = setTimeout(pollLoop, 450);

  try {
    const res = await api('/api/cache/refresh_versions', {
      method: 'POST',
      body: JSON.stringify(task),
    });
    const total = res.updated_count + res.remaining_missing;
    const pct = total ? Math.round(100 * res.updated_count / total) : 100;
    if (barFill) barFill.style.width = pct + '%';
    if (progressPct) progressPct.textContent = pct + '%';
    if (progressText) progressText.textContent = res.message;
    showToast(res.message, !res.ok);
    await loadCacheLibrary();
    renderBackfillResultModal(res);
  } catch (err) {
    showToast(err.message, true);
    if (err.status === 409) {
      libraryPage = null;
      await api('/api/settings');
      await loadCacheLibrary();
    }
  } finally {
    pollStopped = true;
    clearTimeout(pollTimer);
    btn.disabled = false;
    btn.textContent = oldLabel;
    if (progressWrap) progressWrap.style.display = 'none';
  }
}

export async function backfillMissingEmbeddings() {
  const task = confirmBackfill(true);
  if (!task) return;
  const btn = document.getElementById('cacheEmbBtn');
  const progressWrap = document.getElementById('cacheEmbProgressWrap');
  const progressText = document.getElementById('cacheEmbProgressText');
  const progressPct = document.getElementById('cacheEmbPercent');
  const barFill = document.getElementById('cacheEmbBarFill');
  if (!btn) return;

  btn.disabled = true;
  const oldLabel = btn.textContent;
  btn.textContent = '补全向量中...';
  if (progressWrap) progressWrap.style.display = 'flex';
  if (progressText) progressText.textContent = '正在扫描缺少语义向量的缓存曲目...';
  if (progressPct) progressPct.textContent = '0%';
  if (barFill) barFill.style.width = '4%';

  let pollStopped = false;
  let pollTimer = null;
  const pollLoop = async () => {
    if (pollStopped) return;
    try {
      const p = await api('/api/cache/refresh_versions/progress');
      if (pollStopped) return;
      const pct = Math.max(4, Number(p.percent || 0));
      if (progressText && p.message) progressText.textContent = p.message;
      if (progressPct) {
        progressPct.textContent = p.total > 0 ? `${p.current}/${p.total} (${p.percent}%)` : `${p.percent}%`;
      }
      if (barFill) barFill.style.width = `${pct}%`;
    } catch (_) {
      // Ignore transient poll errors while main request runs
    } finally {
      if (!pollStopped) pollTimer = setTimeout(pollLoop, 400);
    }
  };
  pollTimer = setTimeout(pollLoop, 400);

  try {
    const res = await api('/api/cache/refresh_embeddings', {
      method: 'POST',
      body: JSON.stringify(task),
    });
    if (res.ok) {
      if (barFill) barFill.style.width = '100%';
      if (progressPct) progressPct.textContent = '100%';
      if (progressText) progressText.textContent = res.message || '语义向量补全完成！';
      showToast(res.message || '语义向量补全完成！');
    } else {
      const total = Number(res.updated_count || 0) + Number(res.remaining_missing || 0);
      const pct = total > 0 ? Math.round((Number(res.updated_count || 0) / total) * 100) : 0;
      if (barFill) barFill.style.width = `${pct}%`;
      if (progressPct) progressPct.textContent = `${pct}%`;
      if (progressText) progressText.textContent = res.message || '部分或全部曲目未能补全语义向量';
      showToast(res.message || '部分或全部曲目未能补全语义向量，请稍后重试', true);
    }
    await loadCacheLibrary();
  } catch (err) {
    showToast(err.message, true);
    if (err.status === 409) {
      libraryPage = null;
      await api('/api/settings');
      await loadCacheLibrary();
    }
  } finally {
    pollStopped = true;
    clearTimeout(pollTimer);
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
    : `<div class="health-empty">本次已补全的标签中没有版本变动。</div>`;

  body.innerHTML = `
    <div class="health-summary">
      <div class="health-head-row">
        <div>
          <div class="health-grade">已完成 ${res.updated_count || 0} 首旧缓存的 AI 细粒度版本识别</div>
          <div style="font-size:12.5px;color:var(--muted);margin-top:4px;">${escapeHtml(res.message || '')}</div>
        </div>
        <span class="badge ${changes.length ? 'diff' : 'tracked'}">
          ${res.remaining_missing ? `仍缺 ${res.remaining_missing} 首` : '版本标签已补全'}
        </span>
      </div>
      ${breakdownHtml ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:12px;">${breakdownHtml}</div>` : ''}
    </div>

    <div class="health-section">
      <div class="health-section-title">识别前后版本标签变化明细（旧规则 → AI 精细识别）</div>
      <div class="health-list">${changesHtml}</div>
    </div>

    <div style="margin-top:16px;font-size:12px;color:var(--muted);line-height:1.6;">
      💡 <strong>生效位置</strong>：更新后的精细版本已永久存入本地 SQLite，将自动作用于「已缓存库」版本筛选、「排序前后实证对比」与曲目列表展示，以及排序算法中录音室与 Live/翻唱/Remix 之间的顺滑衔接权重。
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
