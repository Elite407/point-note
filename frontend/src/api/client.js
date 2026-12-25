const BYOK_STORAGE_KEY = 'pointnote_byok_key';

export class ApiError extends Error {
  constructor(message, { status = 500, detail = null, retryAfter = null } = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    this.retryAfter = retryAfter;
  }
}

export function getSessionByokKey() {
  try {
    return window.sessionStorage.getItem(BYOK_STORAGE_KEY) || '';
  } catch {
    return '';
  }
}

export function maskClientKey(rawKey) {
  const cleaned = (rawKey || '').trim();
  if (cleaned.length < 16) {
    return cleaned ? '****' : '';
  }
  return `${cleaned.slice(0, 4)}...${cleaned.slice(-4)}`;
}

export function getSessionByokHint() {
  return maskClientKey(getSessionByokKey());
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

function buildHeaders(extraHeaders = {}, { includeByokHeader = false } = {}) {
  const headers = { ...extraHeaders };
  if (includeByokHeader) {
    const byokKey = getSessionByokKey();
    if (byokKey) {
      headers['X-User-Gemini-Key'] = byokKey;
    }
  }
  return headers;
}

function formatDetailMessage(detail, status) {
  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (!item || typeof item !== 'object') return String(item || '');
        const loc = Array.isArray(item.loc) ? item.loc.slice(1).join('.') : '';
        return loc ? `${loc}: ${item.msg || 'Invalid value'}` : item.msg || 'Invalid value';
      })
      .filter(Boolean);
    if (parts.length > 0) {
      return parts.join('; ');
    }
  }
  if (detail && typeof detail === 'object' && detail.message) {
    return detail.message;
  }
  if (typeof detail === 'string' && detail.trim()) {
    return detail;
  }
  return `Request failed with status ${status}`;
}

function parseRetryAfter(response, detail) {
  const headerVal = response.headers.get('retry-after');
  if (headerVal != null && headerVal.trim() !== '') {
    const num = Number(headerVal);
    if (Number.isFinite(num) && num >= 0) {
      return num;
    }
  }
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    const bodyVal = Number(detail.retry_after);
    if (Number.isFinite(bodyVal) && bodyVal >= 0) {
      return bodyVal;
    }
  }
  return null;
}

async function requestJson(url, options = {}) {
  const { includeByokHeader = false, headers: extraHeaders, ...fetchOptions } = options;
  const response = await fetch(url, {
    credentials: 'include',
    ...fetchOptions,
    headers: buildHeaders(extraHeaders || {}, { includeByokHeader }),
  });

  const contentType = response.headers.get('content-type') || '';
  const payload = contentType.includes('application/json')
    ? await response.json()
    : await response.text();

  if (response.ok && contentType.includes('text/html')) {
    throw new ApiError('The PointNote server is not reachable right now.', { status: 503 });
  }

  if (!response.ok) {
    const detail = payload && typeof payload === 'object' ? (payload.detail ?? payload) : payload;
    throw new ApiError(formatDetailMessage(detail, response.status), {
      status: response.status,
      detail,
      retryAfter: parseRetryAfter(response, detail),
    });
  }

  return payload;
}

export function fetchHealth({ signal } = {}) {
  return requestJson('/health', { signal });
}

export function fetchConfig({ signal } = {}) {
  return requestJson('/api/config', { signal });
}

function sendJson(url, method, body) {
  return requestJson(url, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
}

export function fetchMe({ signal } = {}) {
  return requestJson('/api/auth/me', { signal });
}

export function signUp({ email, password, displayName = '' }) {
  return sendJson('/api/auth/signup', 'POST', { email, password, display_name: displayName });
}

export function logIn({ email, password }) {
  return sendJson('/api/auth/login', 'POST', { email, password });
}

export function logInWithGoogle(credential) {
  return sendJson('/api/auth/google', 'POST', { credential });
}

export function logOut() {
  return requestJson('/api/auth/logout', { method: 'POST' });
}

export function changePassword({ currentPassword, newPassword }) {
  return sendJson('/api/auth/password', 'POST', {
    current_password: currentPassword,
    new_password: newPassword,
  });
}

export function deleteAccount({ confirmEmail, password }) {
  return sendJson('/api/auth/delete-account', 'POST', { confirm_email: confirmEmail, password });
}

export async function ensureAuthSession({ signal } = {}) {
  try {
    return await requestJson('/api/auth/session', { method: 'POST', signal });
  } catch (err) {
    if (err?.name === 'AbortError') throw err;
    return null;
  }
}

export function fetchQuota(sessionId = null, { signal } = {}) {
  const query = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : '';
  return requestJson(`/api/quota${query}`, { signal });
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

export function listSessions({ signal } = {}) {
  return requestJson('/api/sessions', { signal });
}

export function getSession(sessionId, { signal } = {}) {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}`, { signal });
}

export function renameSession(sessionId, title) {
  return sendJson(`/api/sessions/${encodeURIComponent(sessionId)}`, 'PATCH', { title });
}

export function deleteSession(sessionId) {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' });
}

export function getSessionTrace(sessionId, { signal } = {}) {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}/trace`, { signal });
}

export function uploadSession(files, title = '', { asyncMode = false, signal } = {}) {
  const formData = new FormData();
  for (const file of files) {
    formData.append('files', file);
  }
  const cleanTitle = (title || '').trim();
  if (cleanTitle) {
    formData.append('title', cleanTitle);
  }
  const query = asyncMode ? '?async_mode=true' : '';
  return requestJson(`/api/sessions${query}`, {
    method: 'POST',
    body: formData,
    includeByokHeader: true,
    signal,
  });
}

export function subscribeToJobEvents(jobId, { onEvent, onError } = {}) {
  const source = new EventSource(`/api/jobs/${encodeURIComponent(jobId)}/events`, {
    withCredentials: true,
  });
  const eventTypes = [
    'stage1_started',
    'stage1_done',
    'stage2_started',
    'stage2_done',
    'stage2_5_started',
    'stage2_5_done',
    'completed',
    'failed',
  ];
  for (const type of eventTypes) {
    source.addEventListener(type, (evt) => {
      try {
        const parsed = JSON.parse(evt.data);
        onEvent?.(parsed);
        if (type === 'completed' || type === 'failed') {
          source.close();
        }
      } catch {
        onEvent?.({ event: type, message: evt.data });
      }
    });
  }
  source.onerror = (err) => {
    onError?.(err);
    source.close();
  };
  return () => source.close();
}

export function generateWalkthrough(
  sessionId,
  tone = 'friend',
  language = 'english',
  { signal } = {},
) {
  const params = new URLSearchParams({ tone, language });
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}/walkthrough?${params}`, {
    method: 'POST',
    includeByokHeader: true,
    signal,
  });
}

export function askCircleQuestion(sessionId, payload, { signal } = {}) {
  return requestJson(`/api/sessions/${encodeURIComponent(sessionId)}/ask`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    includeByokHeader: true,
    signal,
  });
}
