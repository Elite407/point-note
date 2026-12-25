import { useState } from 'react';
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { logIn, logInWithGoogle, signUp } from '../api/client.js';
import Field from '../components/site/Field.jsx';
import GoogleButton from '../components/site/GoogleButton.jsx';
import Notice from '../components/site/Notice.jsx';
import { primaryButton } from '../components/site/buttons.js';
import { useSite } from '../context/siteContext.js';
import usePageMeta from '../hooks/usePageMeta.js';
import { safeNextPath } from '../utils/navigation.js';

const COPY = {
  login: {
    title: 'Log in',
    intro: 'Any notes you made as a guest in this browser will be added to your account.',
    submit: 'Log in',
    busy: 'Logging in…',
    switchText: 'New here?',
    switchLink: 'Create an account',
    switchTo: '/signup',
  },
  signup: {
    title: 'Create your account',
    intro: 'Keep your notes and open them on any device. Notes you already made here come along.',
    submit: 'Create account',
    busy: 'Creating your account…',
    switchText: 'Already have an account?',
    switchLink: 'Log in',
    switchTo: '/login',
  },
};

export default function AuthPage({ mode }) {
  const copy = COPY[mode];
  usePageMeta(copy.title);
  const { config, user, setUser } = useSite();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const next = safeNextPath(searchParams.get('next'));
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  if (user && !user.is_guest && !busy) return <Navigate to={next} replace />;

  async function run(action) {
    setBusy(true);
    setError('');
    try {
      const profile = await action();
      setUser(profile);
      navigate(profile.password_removed ? '/account?password=removed' : next, { replace: true });
    } catch (err) {
      setError(err.message || 'Something went wrong. Please try again.');
      setBusy(false);
    }
  }

  function handleSubmit(event) {
    event.preventDefault();
    void run(() =>
      mode === 'login' ? logIn({ email, password }) : signUp({ email, password, displayName }),
    );
  }

  const accountsOff = config.loaded && !config.accounts_available;

  return (
    <div className="graph-paper min-h-[75vh] px-5 py-14">
      <div className="mx-auto max-w-md rounded-xl border border-ink/15 bg-white p-7 sm:p-9">
        <h1 className="font-display text-3xl font-extrabold tracking-tight">{copy.title}</h1>
        {accountsOff ? (
          <>
            <Notice className="mt-5">
              Accounts are switched off on this server. You can still use PointNote as a guest, and
              your notes stay with this browser.
            </Notice>
            <Link to="/app" className={`${primaryButton} mt-6 w-full`}>
              Continue as a guest
            </Link>
          </>
        ) : (
          <>
            <p className="mt-3 leading-relaxed text-ink-soft">{copy.intro}</p>
            {config.google_client_id && (
              <>
                <div className="mt-6">
                  <GoogleButton
                    clientId={config.google_client_id}
                    onCredential={(credential) => run(() => logInWithGoogle(credential))}
                  />
                </div>
                <p className="my-5 text-center text-sm text-ink-soft">or use your email</p>
              </>
            )}
            <form onSubmit={handleSubmit} className="mt-6 space-y-5">
              {mode === 'signup' && (
                <Field
                  label="Name (optional)"
                  autoComplete="name"
                  maxLength={80}
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                />
              )}
              <Field
                label="Email"
                type="email"
                autoComplete="email"
                required
                maxLength={254}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
              <Field
                label="Password"
                type="password"
                autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                required
                minLength={mode === 'signup' ? 8 : undefined}
                maxLength={128}
                hint={
                  mode === 'signup'
                    ? 'At least 8 characters. Save it somewhere safe: passwords can’t be reset by email yet.'
                    : undefined
                }
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              <Notice kind="error">{error}</Notice>
              <button type="submit" disabled={busy} className={`${primaryButton} w-full`}>
                {busy ? copy.busy : copy.submit}
              </button>
            </form>
            {mode === 'signup' && (
              <p className="mt-4 text-sm leading-relaxed text-ink-soft">
                By creating an account you agree to the{' '}
                <Link to="/terms" className="text-pen underline">
                  terms
                </Link>{' '}
                and{' '}
                <Link to="/privacy" className="text-pen underline">
                  privacy page
                </Link>
                .
              </p>
            )}
            <p className="mt-6 text-sm text-ink-soft">
              {copy.switchText}{' '}
              <Link
                to={`${copy.switchTo}${searchParams.get('next') ? `?next=${encodeURIComponent(next)}` : ''}`}
                className="font-semibold text-pen underline"
              >
                {copy.switchLink}
              </Link>
            </p>
          </>
        )}
      </div>
    </div>
  );
}
