import { useEffect, useMemo, useState } from 'react';
import { Pencil, Search, Trash2 } from 'lucide-react';
import { Link } from 'react-router-dom';
import { deleteSession, listSessions, renameSession } from '../api/client.js';
import Field from '../components/site/Field.jsx';
import Notice from '../components/site/Notice.jsx';
import { primaryButton, secondaryButton } from '../components/site/buttons.js';
import { useSite } from '../context/siteContext.js';
import useModal from '../hooks/useModal.js';
import usePageMeta from '../hooks/usePageMeta.js';

function formatDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? ''
    : date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

function EditDialog({ session, action, onClose, onDone }) {
  const dialogRef = useModal();
  const [title, setTitle] = useState(session.title);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const deleting = action === 'delete';

  async function handleSubmit(event) {
    event.preventDefault();
    setBusy(true);
    setError('');
    try {
      if (deleting) await deleteSession(session.session_id);
      else await renameSession(session.session_id, title.trim());
      onDone(deleting ? null : title.trim());
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={dialogRef}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onClose();
      }}
      aria-labelledby="library-dialog-title"
      className="m-auto w-[calc(100%-2rem)] max-w-md rounded-xl p-7 text-ink backdrop:bg-ink/50"
    >
      <form onSubmit={handleSubmit} className="space-y-5">
        <h2 id="library-dialog-title" className="font-display text-xl font-bold">
          {deleting ? 'Delete these notes?' : 'Rename notes'}
        </h2>
        {deleting ? (
          <p className="leading-relaxed text-ink-soft">
            “{session.title}”, its pages and its walkthroughs will be deleted for good.
          </p>
        ) : (
          <Field
            label="Title"
            required
            maxLength={120}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        )}
        <Notice kind="error">{error}</Notice>
        <div className="flex justify-end gap-3">
          <button type="button" onClick={onClose} disabled={busy} className={secondaryButton}>
            Cancel
          </button>
          <button
            type="submit"
            disabled={busy || (!deleting && !title.trim())}
            className={`${primaryButton} ${deleting ? 'bg-redpen hover:bg-red-800' : ''}`}
          >
            {deleting ? 'Delete' : 'Save'}
          </button>
        </div>
      </form>
    </dialog>
  );
}

export default function LibraryPage() {
  usePageMeta('Library');
  const { config, user, loadUser } = useSite();
  const [sessions, setSessions] = useState(null);
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [editing, setEditing] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    loadUser()
      .then(() => listSessions({ signal: controller.signal }))
      .then((loaded) => !controller.signal.aborted && setSessions(loaded))
      .catch((err) => {
        if (!controller.signal.aborted) setError(err.message);
      });
    return () => controller.abort();
  }, [loadUser]);

  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (sessions || []).filter((s) => s.title.toLowerCase().includes(needle));
  }, [sessions, query]);

  function handleDone(newTitle) {
    const id = editing.session.session_id;
    setSessions((current) =>
      newTitle === null
        ? current.filter((s) => s.session_id !== id)
        : current.map((s) => (s.session_id === id ? { ...s, title: newTitle } : s)),
    );
    setEditing(null);
  }

  return (
    <div className="mx-auto max-w-6xl px-5 py-12">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="font-display text-4xl font-extrabold tracking-tight">Library</h1>
        <Link to="/app" className={primaryButton}>
          Add notes
        </Link>
      </div>

      {user?.is_guest && (
        <Notice className="mt-6">
          You’re using PointNote as a guest, so these notes are tied to this browser.{' '}
          {config.accounts_available && (
            <Link to="/signup" className="font-semibold underline">
              Create an account to keep them
            </Link>
          )}
        </Notice>
      )}
      <Notice kind="error" className="mt-6">
        {error && `Your notes could not be loaded. ${error}`}
      </Notice>

      {sessions === null && !error && (
        <p role="status" className="py-16 text-center text-ink-soft">
          Loading your notes…
        </p>
      )}

      {sessions?.length === 0 && (
        <div className="graph-paper mt-8 rounded-xl border border-rule px-6 py-16 text-center">
          <p className="font-display text-xl font-bold">No notes yet</p>
          <p className="mt-2 text-ink-soft">
            Upload a page to start, or{' '}
            <Link to="/demo" className="font-semibold text-pen underline">
              try the sample
            </Link>
            .
          </p>
        </div>
      )}

      {sessions?.length > 0 && (
        <>
          <div className="relative mt-8 max-w-sm">
            <Search
              aria-hidden="true"
              className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-ink-soft"
            />
            <input
              type="search"
              aria-label="Search your notes by title"
              placeholder="Search by title"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className="w-full rounded-lg border border-ink/25 py-2.5 pl-9 pr-3 text-base focus:border-pen focus:outline-2 focus:outline-pen/40"
            />
          </div>
          {shown.length === 0 && (
            <p className="mt-8 text-ink-soft">No notes match “{query.trim()}”.</p>
          )}
          <ul className="mt-8 grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
            {shown.map((session) => (
              <li
                key={session.session_id}
                className="overflow-hidden rounded-xl border border-ink/15 bg-white"
              >
                <Link to={`/app/${session.session_id}`} className="group block">
                  <div className="h-44 overflow-hidden border-b border-rule bg-sheet">
                    {session.pages?.[0] && (
                      <img
                        src={session.pages[0].display_url}
                        alt=""
                        loading="lazy"
                        className="w-full object-cover object-top"
                      />
                    )}
                  </div>
                  <h2 className="truncate px-4 pt-4 font-display text-lg font-bold group-hover:text-pen">
                    {session.title}
                  </h2>
                </Link>
                <div className="flex items-center justify-between px-4 pb-3 pt-1">
                  <p className="text-sm text-ink-soft">
                    {session.pages?.length || 0} {session.pages?.length === 1 ? 'page' : 'pages'}
                    {formatDate(session.created_at) && `, ${formatDate(session.created_at)}`}
                  </p>
                  <div className="flex">
                    <button
                      type="button"
                      aria-label={`Rename ${session.title}`}
                      onClick={() => setEditing({ session, action: 'rename' })}
                      className="rounded-md p-2.5 text-ink-soft hover:bg-sheet hover:text-ink cursor-pointer"
                    >
                      <Pencil className="h-4 w-4" />
                    </button>
                    <button
                      type="button"
                      aria-label={`Delete ${session.title}`}
                      onClick={() => setEditing({ session, action: 'delete' })}
                      className="rounded-md p-2.5 text-ink-soft hover:bg-red-50 hover:text-redpen cursor-pointer"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </>
      )}

      {editing && (
        <EditDialog
          session={editing.session}
          action={editing.action}
          onClose={() => setEditing(null)}
          onDone={handleDone}
        />
      )}
    </div>
  );
}
