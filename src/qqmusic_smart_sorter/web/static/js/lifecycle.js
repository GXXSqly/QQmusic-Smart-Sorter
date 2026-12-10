/** Browser-tab heartbeat & sleep-wake resilience for independent desktop window auto-exit. */

const HEARTBEAT_INTERVAL_MS = 4000;
const WAKE_GAP_THRESHOLD_MS = 15000;

function generateClientId() {
  if (window.crypto && typeof window.crypto.randomUUID === 'function') {
    return window.crypto.randomUUID();
  }
  return `tab-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

let _clientId = null;
let _timer = null;
let _lastTickAt = Date.now();
let _byeSent = false;
let _onWakeCallback = null;

async function sendHeartbeat({ wake = false } = {}) {
  if (!_clientId) return;
  try {
    await fetch('/api/lifecycle/heartbeat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ client_id: _clientId, wake: Boolean(wake) }),
      keepalive: true,
    });
  } catch (_) {
    // Ignore transient errors while computer is waking from sleep or server is restarting
  }
}

function sendByeBeacon() {
  if (!_clientId || _byeSent) return;
  _byeSent = true;
  const payload = JSON.stringify({ client_id: _clientId });
  try {
    if (navigator.sendBeacon) {
      const blob = new Blob([payload], { type: 'application/json' });
      navigator.sendBeacon('/api/lifecycle/bye', blob);
      return;
    }
  } catch (_) {
    // Fallback to keepalive fetch below
  }
  try {
    fetch('/api/lifecycle/bye', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: payload,
      keepalive: true,
    }).catch(() => {});
  } catch (_) {}
}

function checkWakeAndPulse({ forceImmediate = false } = {}) {
  const now = Date.now();
  const gap = now - _lastTickAt;
  const wokeUp = gap >= WAKE_GAP_THRESHOLD_MS;
  _lastTickAt = now;
  if (wokeUp || forceImmediate) {
    sendHeartbeat({ wake: wokeUp });
    if (wokeUp && typeof _onWakeCallback === 'function') {
      try {
        _onWakeCallback();
      } catch (_) {}
    }
  }
}

export function startLifecycleHeartbeat({ onWake = null } = {}) {
  if (_clientId) return;
  _clientId = generateClientId();
  _onWakeCallback = onWake;
  _lastTickAt = Date.now();
  _byeSent = false;

  sendHeartbeat({ wake: false });

  _timer = setInterval(() => {
    checkWakeAndPulse({ forceImmediate: true });
  }, HEARTBEAT_INTERVAL_MS);

  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') {
      _byeSent = false;
      checkWakeAndPulse({ forceImmediate: true });
    }
  });

  window.addEventListener('focus', () => {
    _byeSent = false;
    checkWakeAndPulse({ forceImmediate: true });
  });

  window.addEventListener('online', () => {
    _byeSent = false;
    checkWakeAndPulse({ forceImmediate: true });
  });

  window.addEventListener('pageshow', () => {
    _byeSent = false;
    sendHeartbeat({ wake: false });
  });

  window.addEventListener('pagehide', () => {
    sendByeBeacon();
  });

  window.addEventListener('beforeunload', () => {
    sendByeBeacon();
  });
}

export function stopLifecycleHeartbeat() {
  if (_timer) {
    clearInterval(_timer);
    _timer = null;
  }
}
