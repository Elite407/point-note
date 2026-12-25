import { render } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { vi } from 'vitest';
import App from '../src/App.jsx';

export const CONFIG = {
  accounts_available: true,
  google_client_id: '',
  platform_ai_available: true,
  slides_supported: false,
  max_upload_bytes: 4_500_000,
  free_plan: { daily_credits: 100, weekly_credits: 400, session_credits: 100, max_pages: 5 },
  byok_max_pages: 20,
};
export const GUEST = { user_id: 'u_guest', is_guest: true, email: null };
export const MEMBER = {
  user_id: 'u_member',
  is_guest: false,
  email: 'student@example.test',
  display_name: 'Test Student',
  has_password: true,
  has_google: false,
};

/**
 * Replace fetch with canned answers keyed by "METHOD /path".
 * A value can be the JSON body, or [status, body]. Returns the list of calls made.
 */
export function mockApi(routes) {
  const calls = [];
  vi.stubGlobal('fetch', async (url, options = {}) => {
    const method = options.method || 'GET';
    const path = String(url).split('?')[0];
    calls.push({ key: `${method} ${path}`, body: options.body ? JSON.parse(options.body) : null });
    const answer = routes[`${method} ${path}`];
    if (answer === undefined) throw new TypeError('Failed to fetch');
    const [status, body] = Array.isArray(answer) && typeof answer[0] === 'number' ? answer : [200, answer];
    return new Response(JSON.stringify(body), {
      status,
      headers: { 'content-type': 'application/json' },
    });
  });
  return calls;
}

export function renderAt(path) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );
}
