/** Lightweight Settings Modal: AI provider, model, thinking level, masked API keys, and live probe. */

import { api, closeModal, escapeHtml, resetProviderChoice, showToast, state } from './api.js';

let _onSettingsSaved = null;
let _loadedSettings = null;
let settingsRequest = 0;

export function setSettingsSavedHandler(fn) {
  _onSettingsSaved = fn;
}

export function renderAiPill(statusOrSettings) {
  const pill = document.getElementById('aiPill');
  if (!pill || !statusOrSettings) return;
  const label = statusOrSettings.provider_chip
    || `${statusOrSettings.gemini_model || 'gemini-4-neon'} + ${statusOrSettings.gemini_embedding_model || 'gemini-embedding-2'}`;
  pill.innerHTML = `<span class="chip-gear" aria-hidden="true">⚙</span><span>${escapeHtml(label)}</span>`;
  pill.title = '点击打开 AI 引擎与系统设置（可视化修改模型、思考深度与 API Key，并测试连通性）';
}

function updateProviderFieldsets() {
  const provider = document.getElementById('setAiProvider').value;
  const isGemini = provider === 'gemini_ai_studio' || provider === 'gemini_vertex';
  document.getElementById('setGroupGeminiCommon').style.display = isGemini ? 'grid' : 'none';
  document.getElementById('setGroupGeminiStudio').style.display = provider === 'gemini_ai_studio' ? 'flex' : 'none';
  document.getElementById('setGroupGeminiVertex').style.display = provider === 'gemini_vertex' ? 'grid' : 'none';
  document.getElementById('setGroupOpenai').style.display = provider === 'openai_compatible' ? 'flex' : 'none';
  document.getElementById('setGroupNative').style.display = provider === 'native_only' ? 'block' : 'none';
}

export function onSettingsProviderChange() {
  updateProviderFieldsets();
  const box = document.getElementById('settingsTestResult');
  if (box) {
    box.style.display = 'none';
    box.innerHTML = '';
  }
}

function collectSettingsDraft() {
  const provider = document.getElementById('setAiProvider').value;
  const payload = {
    ai_provider: provider,
    include_lyric: document.getElementById('setIncludeLyric').checked,
    gemini_model: (document.getElementById('setGeminiModel').value || '').trim() || undefined,
    gemini_embedding_model: (document.getElementById('setGeminiEmbedding').value || '').trim() || undefined,
    gemini_thinking_level: document.getElementById('setThinkingLevel').value,
    gemini_api_key: document.getElementById('setGeminiKey').value,
    clear_gemini_api_key: Boolean(document.getElementById('setClearGeminiKey').checked),
    google_cloud_project: (document.getElementById('setGcpProject').value || '').trim(),
    google_cloud_location: (document.getElementById('setGcpLocation').value || '').trim() || 'us-central1',
    openai_base_url: (document.getElementById('setOpenaiBaseUrl').value || '').trim(),
    openai_api_key: document.getElementById('setOpenaiKey').value,
    clear_openai_api_key: Boolean(document.getElementById('setClearOpenaiKey').checked),
    openai_model: (document.getElementById('setOpenaiModel').value || '').trim(),
    openai_embedding_model: (document.getElementById('setOpenaiEmbedding').value || '').trim(),
    // Version of the configuration this form was loaded from (stale forms are refused).
    config_version: _loadedSettings ? _loadedSettings.config_version : undefined,
  };
  return payload;
}

export async function openSettingsModal() {
  const modal = document.getElementById('settingsModal');
  if (!modal) return;
  const request = ++settingsRequest;
  _loadedSettings = null;
  const save = document.getElementById('saveSettingsBtn');
  save.disabled = true;
  modal.style.display = 'flex';
  const testBox = document.getElementById('settingsTestResult');
  if (testBox) {
    testBox.style.display = 'none';
    testBox.innerHTML = '';
  }

  try {
    const s = await api('/api/settings');
    if (request !== settingsRequest) return;
    document.getElementById('setIncludeLyric').checked = s.include_lyric !== false;
    document.getElementById('setAiProvider').value = s.ai_provider || 'gemini_ai_studio';
    document.getElementById('setGeminiModel').value = s.gemini_model || 'gemini-4-neon';
    document.getElementById('setGeminiEmbedding').value = s.gemini_embedding_model || 'gemini-embedding-2';
    document.getElementById('setThinkingLevel').value = s.gemini_thinking_level || 'LOW';

    const gemKeyInput = document.getElementById('setGeminiKey');
    gemKeyInput.value = '';
    gemKeyInput.placeholder = s.has_gemini_api_key
      ? `已保存：${s.gemini_api_key_masked}（留空保持不变，输入新 Key 即覆盖）`
      : '粘贴你的 Google AI Studio API Key（AIza...）';
    document.getElementById('setClearGeminiKey').checked = false;
    document.getElementById('setClearGeminiWrap').style.display = s.has_gemini_api_key ? 'inline-flex' : 'none';
    document.getElementById('setGeminiKeyStatus').textContent = s.has_gemini_api_key
      ? `当前已安全配置：${s.gemini_api_key_masked}`
      : '当前未配置 GEMINI_API_KEY';

    document.getElementById('setGcpProject').value = s.google_cloud_project || '';
    document.getElementById('setGcpLocation').value = s.google_cloud_location || 'us-central1';

    const address = document.getElementById('setOpenaiBaseUrl');
    address.value = s.openai_base_url || '';
    address.oninput = () => {
      const field = document.getElementById('setOpenaiKey');
      field.value = '';
      field.placeholder = '地址变更后请重新填写，本地免密服务可留空';
    };
    document.getElementById('setOpenaiModel').value = s.openai_model || '';
    document.getElementById('setOpenaiEmbedding').value = s.openai_embedding_model || '';
    const oaKeyInput = document.getElementById('setOpenaiKey');
    oaKeyInput.value = '';
    oaKeyInput.placeholder = s.has_openai_api_key
      ? `已保存：${s.openai_api_key_masked}（地址不变时留空保留）`
      : '可选（Ollama / 本地模型可留空，云端接口填入 API Key）';
    document.getElementById('setClearOpenaiKey').checked = false;
    document.getElementById('setClearOpenaiWrap').style.display = s.has_openai_api_key ? 'inline-flex' : 'none';

    const metaEl = document.getElementById('settingsStorageMeta');
    if (metaEl && s.cache_stats) {
      metaEl.textContent =
        `配置文件：${s.env_path}${s.environment_fields?.length ? ' · 环境变量提供 ' + s.environment_fields.join('、') + '。网页明确保存的字段优先。' : ''} · 本地已缓存 ${s.cache_stats.native_songs} 首歌 / ${s.cache_stats.ai_profiles} 条 AI 画像（${s.db_size_kb} KB）`;
    }

    updateProviderFieldsets();
    _loadedSettings = s;
    save.disabled = !s.config_version;
  } catch (err) {
    showToast(`读取设置失败：${err.message}`, true);
  }
}

export async function testAiSettings() {
  const btn = document.getElementById('testAiBtn');
  const box = document.getElementById('settingsTestResult');
  if (!btn || !box) return;

  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '正在测试连通性...';
  box.style.display = 'block';
  box.className = 'settings-test-result loading';
  box.innerHTML = '正在用脱敏示例曲目《晴天 - 周杰伦》测试当前表单中的 AI 引擎配置...';

  try {
    const draft = collectSettingsDraft();
    const res = await api('/api/settings/test_ai', {
      method: 'POST',
      body: JSON.stringify(draft),
    });
    const embText = res.embedding_dim > 0
      ? `${res.embedding_dim} 维 (${res.embedding_model || 'embedding'})`
      : '文本 TF-IDF 兜底（未启用向量模型）';
    box.className = 'settings-test-result ok';
    box.innerHTML = `
      <div class="test-res-head">✅ ${escapeHtml(res.message)}</div>
      <div class="test-res-grid">
        <span><strong>曲风识别：</strong>${escapeHtml(res.primary_genre)} / ${escapeHtml(res.sub_genre)}</span>
        <span><strong>四维打分：</strong>能 ${Number(res.energy).toFixed(1)} · 情 ${Number(res.valence).toFixed(1)} · 速 ${Number(res.tempo_feel).toFixed(1)} · 原声 ${Number(res.acousticness).toFixed(1)}</span>
        <span><strong>语义向量：</strong>${escapeHtml(embText)}</span>
        <span><strong>听感概括：</strong>${escapeHtml(res.vibe_summary || '—')}</span>
      </div>`;
  } catch (err) {
    box.className = 'settings-test-result err';
    box.innerHTML = `<div class="test-res-head">❌ 连通性测试未通过</div><div style="margin-top:4px;line-height:1.55;">${escapeHtml(err.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = oldText;
  }
}

export async function saveSettings() {
  const btn = document.getElementById('saveSettingsBtn');
  if (!btn || btn.disabled || !_loadedSettings?.config_version) return;
  btn.disabled = true;
  const oldText = btn.textContent;
  btn.textContent = '正在安全写入 .env...';

  try {
    const prevProvider = _loadedSettings ? _loadedSettings.ai_provider : null;
    const payload = collectSettingsDraft();
    const res = await api('/api/settings', {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
    const updated = res.settings;
    _loadedSettings = updated;

    if (state.status && updated) {
      state.status.default_provider = updated.ai_provider;
      state.status.provider_chip = updated.provider_chip;
      state.status.gemini_model = updated.gemini_model;
      state.status.gemini_embedding_model = updated.gemini_embedding_model;
      state.status.gemini_thinking_level = updated.gemini_thinking_level;
      state.status.openai_model = updated.openai_model;
      state.status.has_gemini_key = updated.has_gemini_api_key;
      state.status.has_openai_endpoint = Boolean(updated.openai_base_url && updated.openai_model);
    }

    renderAiPill(updated);
    // Saving identical settings leaves the engine version unchanged.
    resetProviderChoice(updated.ai_provider);
    if (state.preview && state.activeTab === 'cache') {
      document.getElementById('providerNote').textContent =
        '当前预览来自保存设置前的分析，重新打开歌单将使用默认引擎。';
    }

    closeModal('settingsModal');
    showToast(res.message || '设置已保存并立即生效！');

    if (typeof _onSettingsSaved === 'function') {
      await _onSettingsSaved(updated, prevProvider !== updated.ai_provider);
    }
  } catch (err) {
    showToast(err.message, true);
    if (err.status === 409) {
      // Configuration changed elsewhere: reload the form from the latest saved version.
      await openSettingsModal();
    }
  } finally {
    btn.disabled = !_loadedSettings?.config_version;
    btn.textContent = oldText;
  }
}
