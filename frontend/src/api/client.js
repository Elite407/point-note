const BYOK_STORAGE_KEY = 'pointnote_byok_key';
const USER_ID_STORAGE_KEY = 'pointnote_user_id';

export class ApiError extends Error {
  constructor(message, { status = 500, detail = null, retryAfter = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    this.retryAfter = retryAfter;
  }
}

export function getUserId() {
  try {
    return window.localStorage.getItem(USER_ID_STORAGE_KEY) || 'local-dev';
  } catch {
    return 'local-dev';
  }
}

export function getSessionByokKey() {
  try {
    return window.sessionStorage.getItem(BYOK_STORAGE_KEY) || '';
  } catch {
    return '';
  }
}

export function setSessionByokKey(rawKey) {
  try {
    const trimmed = (rawKey || '').trim();
    if (trimmed) {
      window.sessionStorage.setItem(BYOK_STORAGE_KEY, trimmed);
    } else {
      window.sessionStorage.removeItem(BYOK_STORAGE_KEY);
    }
  } catch {
    // Ignore storage unavailability in restricted browser contexts.
  }
}

function buildHeaders(extraHeaders = {}) {
  const headers = {
    'X-User-Id': getUserId(),
    ...extraHeaders,
  };
  const byokKey = getSessionByokKey();
  if (byokKey) {
    headers['X-User-Gemini-Key'] = byokKey;
  }
  return headers;
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    ...options,
    headers: buildHeaders(options.headers || {}),
  });

  const contentType = response.headers.get('content-type') || '';
  const payload = contentType.includes('application/json')
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    const retryHeader = response.headers.get('retry-after');
    const detail = payload && typeof payload === 'object' ? payload.detail ?? payload : payload;
    const message =
      (detail && typeof detail === 'object' && detail.message) ||
      (typeof detail === 'string' && detail) ||
      `Request failed with status ${response.status}`;
    throw new ApiError(message, {
      status: response.status,
      detail,
      retryAfter: retryHeader ? Number(retryHeader) : null,
    });
  }

  return payload;
}

export function fetchQuota(sessionId = null) {
  const query = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : '';
  return requestJson(`/api/quota${query}`);
}

export function validateByok(apiKey, save = false) {
  return requestJson('/api/byok/validate', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ api_key: apiKey, save }),
  });
}

export function removeByok() {
  return requestJson('/api/byok', { method: 'DELETE' });
}

export function listSessions() {
  return requestJson('/api/sessions');
}

export function getSession(sessionId) {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}`);
}

export function getSessionTrace(sessionId) {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}/trace`);
}

export function uploadSession(files, title = '') {
  const formData = new FormData();
  for (const file of files) {
    formData.append('files', file);
  }
  if (title.trim()) {
    formData.append('title', title.trim());
  }
  return requestJson('/api/sessions', {
    method: 'POST',
    body: formData,
  });
}

export function generateWalkthrough(sessionId, tone = 'friend', language = 'english') {
  const params = new URLSearchParams({ tone, language });
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}/walkthrough?${params}`, {
    method: 'POST',
  });
}

export function askCircleQuestion(sessionId, payload) {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}/ask`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
}
