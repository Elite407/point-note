import { useEffect, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { changePassword, deleteAccount, fetchQuota, removeByok } from '../api/client.js';
import Field from '../components/site/Field.jsx';
import Notice from '../components/site/Notice.jsx';
import { primaryButton, secondaryButton } from '../components/site/buttons.js';
import { useSite } from '../context/siteContext.js';
import usePageMeta from '../hooks/usePageMeta.js';

function Section({ title, children }) {
  return (
    <section className="border-t border-rule py-8">
      <h2 className="font-display text-xl font-bold">{title}</h2>
      <div className="mt-4 max-w-md">{children}</div>
    </section>
  );
}

function UsageRow({ label, usage }) {
  return (
    <div className="flex justify-between border-b border-rule py-2.5">
      <dt className="text-ink-soft">{label}</dt>
      <dd className="font-semibold tabular-nums">
        {usage.limit == null ? 'No limit' : `${usage.remaining} of ${usage.limit} left`}
      </dd>
    </div>
  );
}

function PasswordForm({ user, onChanged }) {
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);

  async function handleSubmit(event) {
    event.preventDefault();
    setBusy(true);
    setResult(null);
    try {
      onChanged(await changePassword({ currentPassword, newPassword }));
      setCurrentPassword('');
      setNewPassword('');
      setResult({ kind: 'success', text: 'Password saved. Other devices have been logged out.' });
    } catch (err) {
      setResult({ kind: 'error', text: err.message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={handleSubmit} className="space-y-5">
      <input type="hidden" name="username" autoComplete="username" value={user.email} readOnly />
      {user.has_password && (
        <Field
          label="Current password"
          type="password"
          autoComplete="current-password"
          required
          value={currentPassword}
          onChange={(e) => setCurrentPassword(e.target.value)}
        />
      )}
      <Field
        label="New password"
        type="password"
        autoComplete="new-password"
        required
        minLength={8}
        maxLength={128}
        hint="At least 8 characters."
        value={newPassword}
        onChange={(e) => setNewPassword(e.target.value)}
      />
      <Notice kind={result?.kind}>{result?.text}</Notice>
      <button type="submit" disabled={busy} className={secondaryButton}>
        {user.has_password ? 'Change password' : 'Set a password'}
      </button>
    </form>
  );
}

function DeleteForm({ user, onDeleted }) {
  const [open, setOpen] = useState(false);
  const [confirmEmail, setConfirmEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  async function handleSubmit(event) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      await deleteAccount({ confirmEmail, password });
      onDeleted();
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <>
      <p className="leading-relaxed text-ink-soft">
        This removes your account, all your notes, your credit history and any saved Gemini key. It
        can’t be undone.
      </p>
      {!open ? (
        <button
          type="button"
          onClick={() => setOpen(true)}
          className={`${secondaryButton} mt-5 text-redpen`}
        >
          Delete account
        </button>
      ) : (
        <form onSubmit={handleSubmit} className="mt-5 space-y-5">
          <Field
            label={`Type ${user.email} to confirm`}
            type="email"
            autoComplete="off"
            required
            value={confirmEmail}
            onChange={(e) => setConfirmEmail(e.target.value)}
          />
          {user.has_password && (
            <Field
              label="Password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          )}
          <Notice kind="error">{error}</Notice>
          <div className="flex gap-3">
            <button
              type="submit"
              disabled={busy}
              className={`${primaryButton} bg-redpen hover:bg-red-800`}
            >
              {busy ? 'Deleting…' : 'Delete everything'}
            </button>
            <button type="button" onClick={() => setOpen(false)} className={secondaryButton}>
              Cancel
            </button>
          </div>
        </form>
      )}
    </>
  );
}

export default function AccountPage() {
  usePageMeta('Account');
  const { config, user, loadUser, setUser, logOut } = useSite();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const [quota, setQuota] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    loadUser()
      .then(() => fetchQuota())
      .then((loaded) => active && setQuota(loaded))
      .catch((err) => active && setError(err.message));
    return () => {
      active = false;
    };
  }, [loadUser]);

  async function handleLogOut() {
    try {
      await logOut();
      navigate('/');
    } catch (err) {
      setError(err.message);
    }
  }

  async function handleRemoveKey() {
    try {
      await removeByok();
      setQuota(await fetchQuota());
    } catch (err) {
      setError(err.message);
    }
  }

  return (
    <div className="mx-auto max-w-3xl px-5 py-12">
      <h1 className="font-display text-4xl font-extrabold tracking-tight">Account</h1>
      <Notice kind="error" className="mt-6">
        {error}
      </Notice>
      {searchParams.get('password') === 'removed' && !user?.has_password && (
        <Notice className="mt-6">
          Your account is now linked to Google. We removed its old password in case someone else had
          set it. You can set a new one below.
        </Notice>
      )}
      {!user && !error && (
        <p role="status" className="py-16 text-ink-soft">
          Loading your account…
        </p>
      )}

      {user && (
        <div className="mt-8">
          <Section title={user.is_guest ? 'You’re a guest' : 'Profile'}>
            {user.is_guest ? (
              <>
                <p className="leading-relaxed text-ink-soft">
                  Your notes are tied to this browser.{' '}
                  {config.accounts_available
                    ? 'Create an account to keep them and open them anywhere.'
                    : 'Accounts are switched off on this server.'}
                </p>
                {config.accounts_available && (
                  <div className="mt-5 flex gap-3">
                    <Link to="/signup?next=/account" className={primaryButton}>
                      Create account
                    </Link>
                    <Link to="/login?next=/account" className={secondaryButton}>
                      Log in
                    </Link>
                  </div>
                )}
              </>
            ) : (
              <>
                {user.display_name && <p className="font-semibold">{user.display_name}</p>}
                <p className="break-words">{user.email}</p>
                {user.has_google && (
                  <p className="mt-1 text-sm text-ink-soft">Google sign-in is connected.</p>
                )}
                <button type="button" onClick={handleLogOut} className={`${secondaryButton} mt-5`}>
                  Log out
                </button>
              </>
            )}
          </Section>

          {quota && (
            <Section title="Credits">
              <dl>
                <UsageRow label="Today" usage={quota.daily} />
                <UsageRow label="This week" usage={quota.weekly} />
              </dl>
              <p className="mt-4 text-sm">
                <Link to="/plans" className="text-pen underline">
                  How credits work
                </Link>
              </p>
            </Section>
          )}

          {quota && (
            <Section title="Gemini key">
              {quota.saved_byok_hint ? (
                <>
                  <p className="text-ink-soft">
                    Saved, encrypted: <code className="text-ink">{quota.saved_byok_hint}</code>
                  </p>
                  <button
                    type="button"
                    onClick={handleRemoveKey}
                    className={`${secondaryButton} mt-5`}
                  >
                    Remove key
                  </button>
                </>
              ) : (
                <>
                  <p className="leading-relaxed text-ink-soft">
                    No key saved. With your own key there are no PointNote credit limits.
                  </p>
                  <Link to="/app?settings=key" className={`${secondaryButton} mt-5`}>
                    Add a key
                  </Link>
                </>
              )}
            </Section>
          )}

          {!user.is_guest && (
            <>
              <Section title="Password">
                <PasswordForm user={user} onChanged={setUser} />
              </Section>
              <Section title="Delete account">
                <DeleteForm
                  user={user}
                  onDeleted={() => {
                    setUser(null);
                    navigate('/', { replace: true });
                  }}
                />
              </Section>
            </>
          )}
        </div>
      )}
    </div>
  );
}
