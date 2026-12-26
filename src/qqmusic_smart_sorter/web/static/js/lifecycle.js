/** Persistent WebSocket tab presence & sleep-wake resilience.
 *
 * Unlike `setInterval` HTTP heartbeats (which Edge/Chrome throttle to 60s or freeze
 * in minimized/background tabs after 5 minutes), an open WebSocket on 127.0.0.1 stays
 * alive indefinitely while the tab is open and disconnects in <5ms when closed.
 */

const WAKE_GAP_THRESHOLD_MS = 20000;

let _ws = null;
let _started = false;
let _closing = false;
let _reconnectTimer = null;
let _offlineBannerTimer = null;
let _reconnectDelayMs = 1000;
let _lastActiveAt = Date.now();
let _onWakeCallback = null;

function setOfflineBannerVisible(visible) {
  const banner = document.getElementById('serverOfflineBanner');
  if (!banner) return;
  banner.style.display = visible ? 'flex' : 'none';
}

function buildWsUrl() {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}/api/lifecycle/ws`;
}

function scheduleReconnect() {
  if (_closing || _reconnectTimer) return;
  if (!_offlineBannerTimer) {
    _offlineBannerTimer = setTimeout(() => {
      if (!_ws || _ws.readyState !== WebSocket.OPEN) {
        setOfflineBannerVisible(true);
      }
    }, 3500);
  }
  const delay = _reconnectDelayMs;
  _reconnectDelayMs = Math.min(5000, Math.round(_reconnectDelayMs * 1.6));
  _reconnectTimer = setTimeout(() => {
    _reconnectTimer = null;
    connectWebSocket();
  }, delay);
}

function connectWebSocket() {
  if (_closing) return;
  if (_ws && (_ws.readyState === WebSocket.OPEN || _ws.readyState === WebSocket.CONNECTING)) {
    return;
  }
  try {
    const ws = new WebSocket(buildWsUrl());
    _ws = ws;

    ws.addEventListener('open', () => {
      _reconnectDelayMs = 1000;
      clearTimeout(_offlineBannerTimer);
      _offlineBannerTimer = null;
      const wasOffline = document.getElementById('serverOfflineBanner')?.style.display === 'flex';
      setOfflineBannerVisible(false);
      if (wasOffline && typeof _onWakeCallback === 'function') {
        try {
          _onWakeCallback();
        } catch (_) {}
      }
    });

    ws.addEventListener('close', () => {
      if (_ws === ws) _ws = null;
      if (!_closing) {
        scheduleReconnect();
      }
    });

    ws.addEventListener('error', () => {
      // `close` event will follow and schedule clean reconnect
    });
  } catch (_) {
    scheduleReconnect();
  }
}

function notifyWakeIfNeeded() {
  const now = Date.now();
  const gap = now - _lastActiveAt;
  _lastActiveAt = now;
  const wokeUp = gap >= WAKE_GAP_THRESHOLD_MS;

  if (!_ws || _ws.readyState !== WebSocket.OPEN) {
    connectWebSocket();
  } else if (wokeUp) {
    try {
      _ws.send(JSON.stringify({ type: 'wake' }));
    } catch (_) {}
  }

  if (wokeUp && typeof _onWakeCallback === 'function') {
    try {
      _onWakeCallback();
    } catch (_) {}
  }
}

export function startLifecycleHeartbeat({ onWake = null } = {}) {
  if (_started) return;
  _started = true;
  _closing = false;
  _onWakeCallback = onWake;
  _lastActiveAt = Date.now();

  connectWebSocket();

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') {
      _closing = false;
      notifyWakeIfNeeded();
    }
  });

  window.addEventListener('focus', () => {
    _closing = false;
    notifyWakeIfNeeded();
  });

  window.addEventListener('online', () => {
    _closing = false;
    notifyWakeIfNeeded();
  });

  window.addEventListener('pageshow', () => {
    _closing = false;
    connectWebSocket();
  });

  window.addEventListener('pagehide', () => {
    _closing = true;
    clearTimeout(_reconnectTimer);
    clearTimeout(_offlineBannerTimer);
    _reconnectTimer = null;
    _offlineBannerTimer = null;
    if (_ws && _ws.readyState === WebSocket.OPEN) {
      try {
        _ws.close(1000, 'pagehide');
      } catch (_) {}
    }
  });
}

export function stopLifecycleHeartbeat() {
  _closing = true;
  clearTimeout(_reconnectTimer);
  clearTimeout(_offlineBannerTimer);
  _reconnectTimer = null;
  _offlineBannerTimer = null;
  if (_ws) {
    try {
      _ws.close(1000, 'stop');
    } catch (_) {}
    _ws = null;
  }
}
