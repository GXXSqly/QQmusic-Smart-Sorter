/** Built-in browser QR code login modal (WeChat / QQ / Mobile App) & account management. */

import { api, closeModal, escapeHtml, showToast, state } from './api.js';

let _onAuthChanged = null;
let _qrRequestSeq = 0;
let _qrStartAbort = null;

export function setAuthChangedHandler(fn) {
  _onAuthChanged = fn;
}

export function renderAuthPill(auth) {
  const authEl = document.getElementById('authPill');
  if (!authEl) return;
  if (auth && auth.demo_mode) {
    authEl.className = 'status-chip ok';
    authEl.title = '当前为零账号体验沙盒，点击预览网页端三通道扫码登录界面';
    authEl.innerHTML = '<i class="status-dot"></i>体验沙盒 · 零账号';
  } else if (auth && auth.logged_in) {
    authEl.className = 'status-chip ok';
    authEl.title = '点击查看本机加密登录态、切换账号或重新扫码';
    authEl.innerHTML = `<i class="status-dot"></i>已登录 · ${escapeHtml(auth.login_type_label || 'QQ 音乐')}`;
  } else {
    authEl.className = 'status-chip warn';
    authEl.title = '点击弹出微信 / QQ / App 二维码扫码登录';
    authEl.innerHTML = '<i class="status-dot"></i>未登录 · 点击扫码登录';
  }
}

function renderAccountSummaryCard() {
  const box = document.getElementById('authAccountCard');
  const auth = state.status && state.status.auth;
  if (!box) return;
  if (auth && auth.demo_mode) {
    box.style.display = 'flex';
    box.innerHTML = `
      <div>
        <div style="font-size:14px;font-weight:800;color:var(--forest);">
          ● 零账号离线体验沙盒（预览模式）
        </div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px;">
          账号标识：Demo-Sandbox · 密钥存储：${escapeHtml(auth.keyring_backend || '隔离演示沙盒')}
        </div>
      </div>
      <span class="badge tracked">零隐私</span>
    `;
  } else if (auth && auth.logged_in) {
    box.style.display = 'flex';
    box.innerHTML = `
      <div>
        <div style="font-size:14px;font-weight:800;color:var(--forest);">
          ● 当前已登录（${escapeHtml(auth.login_type_label || 'QQ 音乐')}）
        </div>
        <div style="font-size:12px;color:var(--muted);margin-top:4px;">
          账号标识：${escapeHtml(auth.encrypt_uin_masked || String(auth.musicid || ''))} ·
          密钥存储：${escapeHtml(auth.keyring_backend || '系统钥匙串')}
        </div>
      </div>
      <button class="btn sm danger" onclick="logoutAccount()">退出登录</button>
    `;
  } else {
    box.style.display = 'none';
    box.innerHTML = '';
  }
}

function updateQrMethodTabs(method) {
  state.qrMethod = method;
  window.__qrRetryMethod = method;
  for (const m of ['wx', 'qq', 'mobile']) {
    const btn = document.getElementById(`qrTab_${m}`);
    if (btn) btn.classList.toggle('active', m === method);
  }
}

function setQrStatusUI(status, message, { showRefresh = false } = {}) {
  const pill = document.getElementById('qrStatusPill');
  const refreshBtn = document.getElementById('qrRefreshBtn');
  if (pill) {
    const cls = status === 'done'
      ? 'done'
      : status === 'confirm'
        ? 'confirm'
        : (status === 'error' || status === 'refused' || status === 'timeout')
          ? 'error'
          : 'scan';
    pill.className = `qr-status-pill ${cls}`;
    pill.textContent = message;
  }
  if (refreshBtn) {
    refreshBtn.style.display = showRefresh ? 'inline-flex' : 'none';
  }
}

export async function cancelActiveQrSession({ bumpSeq = true } = {}) {
  if (bumpSeq) {
    _qrRequestSeq += 1;
  }
  if (_qrStartAbort) {
    _qrStartAbort.abort();
    _qrStartAbort = null;
  }
  clearTimeout(state.qrPollTimer);
  state.qrPollTimer = null;
  const sid = state.qrSessionId;
  state.qrSessionId = null;
  if (sid) {
    try {
      await api(`/api/auth/qr/${encodeURIComponent(sid)}/cancel`, { method: 'POST' });
    } catch (_) {
      // Ignore cancellation errors on already-closed sessions
    }
  }
}

export async function openAuthModal({ autoStartQr = null } = {}) {
  document.getElementById('authModal').style.display = 'flex';
  renderAccountSummaryCard();
  const isDemo = Boolean(state.status && state.status.demo_mode);
  const isLoggedIn = Boolean(state.status && state.status.auth && state.status.auth.logged_in);
  const shouldStart = autoStartQr !== null ? autoStartQr : (isDemo || !isLoggedIn);

  const qrStage = document.getElementById('qrStage');
  const loggedInPrompt = document.getElementById('qrLoggedInHint');
  if (shouldStart) {
    if (loggedInPrompt) loggedInPrompt.style.display = 'none';
    if (qrStage) qrStage.style.display = 'flex';
    await startQrLogin(state.qrMethod || 'wx');
  } else {
    await cancelActiveQrSession();
    if (qrStage) qrStage.style.display = 'none';
    if (loggedInPrompt) loggedInPrompt.style.display = 'flex';
  }
}

export async function closeAuthModal() {
  await cancelActiveQrSession();
  closeModal('authModal');
}

export async function startQrLogin(method = 'wx') {
  const qrStage = document.getElementById('qrStage');
  const loggedInPrompt = document.getElementById('qrLoggedInHint');
  if (loggedInPrompt) loggedInPrompt.style.display = 'none';
  if (qrStage) qrStage.style.display = 'flex';

  const reqSeq = ++_qrRequestSeq;
  updateQrMethodTabs(method);
  await cancelActiveQrSession({ bumpSeq: false });
  if (reqSeq !== _qrRequestSeq) return;

  const controller = new AbortController();
  _qrStartAbort = controller;

  const methodNames = { wx: '微信扫码', qq: 'QQ 扫码', mobile: 'QQ 音乐 App 扫码' };
  const frame = document.getElementById('qrFrame');
  frame.innerHTML = '<div class="spinner" style="width:28px;height:28px;"></div>';
  setQrStatusUI('scan', `正在申请【${methodNames[method] || method}】二维码...`, { showRefresh: false });

  try {
    const data = await api('/api/auth/qr/start', {
      method: 'POST',
      body: JSON.stringify({ method }),
      signal: controller.signal,
    });
    if (reqSeq !== _qrRequestSeq || data.superseded || !data.session_id) {
      if (data.session_id) {
        api(`/api/auth/qr/${encodeURIComponent(data.session_id)}/cancel`, { method: 'POST' }).catch(() => {});
      }
      return;
    }
    state.qrSessionId = data.session_id;
    frame.innerHTML = `<img src="${data.qr_data_url}" alt="QQ 音乐扫码登录二维码" />`;
    setQrStatusUI('scan', data.message || '请使用手机扫描二维码', { showRefresh: false });

    clearTimeout(state.qrPollTimer);
    state.qrPollTimer = setTimeout(() => pollQrStatus(data.session_id, reqSeq), 1200);
  } catch (err) {
    if (err.name === 'AbortError' || reqSeq !== _qrRequestSeq) {
      return;
    }
    frame.innerHTML = '<div style="padding:18px;text-align:center;font-size:12.5px;color:var(--rose);">获取二维码失败</div>';
    setQrStatusUI('error', err.message, { showRefresh: true });
  } finally {
    if (_qrStartAbort === controller) {
      _qrStartAbort = null;
    }
  }
}

async function pollQrStatus(sessionId, reqSeq) {
  if (state.qrSessionId !== sessionId || reqSeq !== _qrRequestSeq) return;
  try {
    const data = await api(`/api/auth/qr/${encodeURIComponent(sessionId)}`);
    if (state.qrSessionId !== sessionId || reqSeq !== _qrRequestSeq) return;

    if (data.status === 'scan') {
      setQrStatusUI('scan', data.message, { showRefresh: false });
      state.qrPollTimer = setTimeout(() => pollQrStatus(sessionId, reqSeq), 1200);
      return;
    }
    if (data.status === 'confirm') {
      setQrStatusUI('confirm', data.message, { showRefresh: false });
      state.qrPollTimer = setTimeout(() => pollQrStatus(sessionId, reqSeq), 1200);
      return;
    }

    // Terminal state: stop polling
    clearTimeout(state.qrPollTimer);
    state.qrPollTimer = null;
    state.qrSessionId = null;

    if (data.status === 'done') {
      setQrStatusUI('done', '登录成功！正在自动同步该账号的云端歌单...', { showRefresh: false });
      const prevMusicid = state.status && state.status.auth ? state.status.auth.musicid : null;
      const authPayload = data.auth ? { ...data.auth } : null;
      if (authPayload && prevMusicid && authPayload.musicid && prevMusicid !== authPayload.musicid) {
        authPayload.account_changed = true;
      }
      if (state.status && authPayload) {
        state.status.auth = authPayload;
      }
      renderAuthPill(authPayload);
      renderAccountSummaryCard();
      setTimeout(() => closeModal('authModal'), 450);
      if (typeof _onAuthChanged === 'function') {
        await _onAuthChanged(true, authPayload);
      } else {
        showToast('扫码登录成功！凭证已安全存入系统钥匙串。');
      }
      return;
    }

    setQrStatusUI(
      data.status === 'cancelled' ? 'scan' : 'error',
      data.message || '二维码已失效，请点击刷新重试。',
      { showRefresh: true },
    );
  } catch (err) {
    clearTimeout(state.qrPollTimer);
    state.qrPollTimer = null;
    state.qrSessionId = null;
    setQrStatusUI('error', err.message, { showRefresh: true });
  }
}

export async function logoutAccount() {
  if (!confirm('确定要清除本机系统钥匙串中保存的 QQ 音乐登录凭证吗？（不会影响本地歌单与 AI 缓存）')) {
    return;
  }
  await cancelActiveQrSession();
  try {
    const res = await api('/api/auth/logout', { method: 'POST' });
    if (state.status) {
      state.status.auth = res.auth;
    }
    renderAuthPill(res.auth);
    renderAccountSummaryCard();
    showToast(res.message || '已退出登录');
    if (typeof _onAuthChanged === 'function') {
      await _onAuthChanged(false, res.auth || null);
    }
    // Smoothly offer fresh QR login right inside the modal
    await startQrLogin(state.qrMethod || 'wx');
  } catch (err) {
    showToast(err.message, true);
  }
}
