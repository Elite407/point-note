import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { CONFIG, GUEST, MEMBER, mockApi, renderAt } from './helpers.jsx';

const QUOTA_WINDOW = { used: 0, limit: 15, remaining: 15 };
const SESSIONS = [
  { session_id: 'sess_a', title: 'Queueing theory', pages: [], created_at: '2026-12-01T10:00:00Z' },
  { session_id: 'sess_b', title: 'Laplace transforms', pages: [], created_at: '2026-12-02T10:00:00Z' },
];
const signedOut = { 'GET /api/config': CONFIG };
const asGuest = {
  ...signedOut,
  'POST /api/auth/session': { authenticated: true },
  'GET /api/auth/me': GUEST,
};

describe('public pages', () => {
  it('do not start a guest session', async () => {
    const calls = mockApi(signedOut);
    renderAt('/');
    expect(await screen.findByRole('link', { name: 'Log in' })).toBeTruthy();
    expect(calls.map((c) => c.key)).toEqual(['GET /api/config']);
  });

  it('show a not found page for unknown addresses', async () => {
    mockApi(signedOut);
    renderAt('/nope');
    expect(await screen.findByText('Nothing written on this page')).toBeTruthy();
  });

  it('say so when included credits are off', async () => {
    mockApi({ 'GET /api/config': { ...CONFIG, platform_ai_available: false } });
    renderAt('/plans');
    expect(await screen.findByText(/Included credits are not switched on/)).toBeTruthy();
  });
});

describe('demo', () => {
  it('works with the backend offline', async () => {
    mockApi({});
    renderAt('/demo');
    expect(await screen.findByText('Flip the signs first')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByText('Read the first table')).toBeTruthy();
    await userEvent.click(screen.getByRole('button', { name: 'Hinglish' }));
    expect(await screen.findByText('Pehli table padho')).toBeTruthy();
  });
});

describe('signing in', () => {
  it('logs in and goes to the library', async () => {
    const calls = mockApi({
      ...asGuest,
      'POST /api/auth/login': MEMBER,
      'GET /api/auth/me': MEMBER,
      'GET /api/sessions': [],
    });
    renderAt('/login');
    await userEvent.type(await screen.findByLabelText('Email'), 'student@example.test');
    await userEvent.type(screen.getByLabelText('Password'), 'local-test-only');
    await userEvent.click(screen.getByRole('button', { name: 'Log in' }));
    expect(await screen.findByText('No notes yet')).toBeTruthy();
    expect(calls.find((c) => c.key === 'POST /api/auth/login').body).toEqual({
      email: 'student@example.test',
      password: 'local-test-only',
    });
  });

  it('shows why a login failed', async () => {
    mockApi({
      ...signedOut,
      'POST /api/auth/login': [401, { detail: 'Email or password is incorrect.' }],
    });
    renderAt('/login');
    await userEvent.type(await screen.findByLabelText('Email'), 'student@example.test');
    await userEvent.type(screen.getByLabelText('Password'), 'wrong');
    await userEvent.click(screen.getByRole('button', { name: 'Log in' }));
    expect((await screen.findByRole('alert')).textContent).toBe('Email or password is incorrect.');
  });

  it('offers guest mode when accounts are off', async () => {
    mockApi({ 'GET /api/config': { ...CONFIG, accounts_available: false } });
    renderAt('/signup');
    expect(await screen.findByRole('link', { name: 'Continue as a guest' })).toBeTruthy();
    expect(screen.queryByLabelText('Email')).toBeNull();
  });
});

describe('library', () => {
  it('searches and deletes notes after a confirmation', async () => {
    const calls = mockApi({
      ...asGuest,
      'GET /api/sessions': SESSIONS,
      'DELETE /api/sessions/sess_b': { status: 'deleted' },
    });
    renderAt('/library');
    await screen.findByText('Queueing theory');
    await userEvent.type(screen.getByRole('searchbox'), 'laplace');
    expect(screen.queryByText('Queueing theory')).toBeNull();

    await userEvent.click(screen.getByRole('button', { name: 'Delete Laplace transforms' }));
    expect(calls.some((c) => c.key.startsWith('DELETE'))).toBe(false);
    const dialog = screen.getByText('Delete these notes?').closest('dialog');
    await userEvent.click(within(dialog).getByText('Delete'));
    await waitFor(() => expect(screen.queryByText('Laplace transforms')).toBeNull());
    expect(calls.some((c) => c.key === 'DELETE /api/sessions/sess_b')).toBe(true);
  });
});

describe('account', () => {
  it('forgets the browser-tab Gemini key on log out', async () => {
    window.sessionStorage.setItem('pointnote_byok_key', 'not-a-real-key-just-a-test');
    mockApi({
      ...asGuest,
      'GET /api/auth/me': MEMBER,
      'GET /api/quota': { daily: QUOTA_WINDOW, weekly: QUOTA_WINDOW, saved_byok_hint: null },
      'POST /api/auth/logout': { status: 'logged_out' },
    });
    renderAt('/account');
    await userEvent.click(await screen.findByRole('button', { name: 'Log out' }));
    expect(await screen.findByRole('link', { name: 'Log in' })).toBeTruthy();
    expect(window.sessionStorage.getItem('pointnote_byok_key')).toBeNull();
  });
});

describe('workspace', () => {
  it('explains when saved notes cannot be opened', async () => {
    mockApi({
      ...asGuest,
      'GET /health': { async_jobs_supported: 'no' },
      'GET /api/quota': { daily: QUOTA_WINDOW, weekly: QUOTA_WINDOW, session: QUOTA_WINDOW },
      'GET /api/sessions': [],
      'GET /api/sessions/sess_gone': [404, { detail: 'Session not found.' }],
    });
    renderAt('/app/sess_gone');
    expect(await screen.findByText(/These notes could not be found/)).toBeTruthy();
    expect(screen.getByText('Add your notes')).toBeTruthy();
  });
});
