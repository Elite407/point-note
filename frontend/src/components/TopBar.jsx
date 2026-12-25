import { ChevronDown, Gauge, Library, Plus, Settings, ShieldCheck, UserRound } from 'lucide-react';
import { Link } from 'react-router-dom';
import Logo from './site/Logo.jsx';

const ICON_LINK =
  'inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 transition-colors';

function formatWindow(win) {
  if (!win || win.remaining == null || win.limit == null) {
    return '∞';
  }
  return `${win.remaining}/${win.limit}`;
}

function isWindowEmpty(win) {
  return Boolean(win && win.remaining != null && win.remaining === 0);
}

function isWindowLow(win) {
  return Boolean(win && win.remaining != null && win.remaining <= 3);
}

export default function TopBar({
  sessions = [],
  activeSession = null,
  onSelectSession,
  accountsAvailable = false,
  signedIn = false,
  quota = null,
  quotaLoading = false,
  hasLocalByok = false,
  localByokHint = '',
  onOpenSettings,
  onNewNotes,
}) {
  const isByok = hasLocalByok || quota?.key_mode === 'byok';
  const activeHint = hasLocalByok ? localByokHint : quota?.saved_byok_hint;

  const anyEmpty =
    !isByok &&
    (isWindowEmpty(quota?.session) || isWindowEmpty(quota?.daily) || isWindowEmpty(quota?.weekly));
  const anyLow =
    !isByok &&
    (isWindowLow(quota?.session) || isWindowLow(quota?.daily) || isWindowLow(quota?.weekly));

  let meterStyle = 'border-slate-200 bg-slate-100 text-slate-700 hover:bg-slate-200/70';
  if (isByok) {
    meterStyle = 'border-emerald-200 bg-emerald-50 text-emerald-800 hover:bg-emerald-100';
  } else if (anyEmpty) {
    meterStyle = 'border-rose-200 bg-rose-50 text-rose-800 hover:bg-rose-100';
  } else if (anyLow) {
    meterStyle = 'border-amber-200 bg-amber-50 text-amber-800 hover:bg-amber-100';
  }

  const hasActiveInList =
    activeSession && sessions.some((s) => s.session_id === activeSession.session_id);

  return (
    <header className="h-14 shrink-0 border-b border-slate-200 bg-white px-3 sm:px-4 flex items-center justify-between gap-2 sm:gap-4">
      <div className="flex flex-1 items-center gap-2 sm:gap-3 min-w-0">
        <Logo compact />

        <span className="text-slate-300 hidden sm:inline">/</span>

        {sessions.length > 0 || activeSession ? (
          <div className="relative min-w-0 max-w-xs flex-1">
            <select
              aria-label="Open notes"
              value={activeSession?.session_id || ''}
              onChange={(e) => onSelectSession?.(e.target.value)}
              className="appearance-none w-full rounded-lg border border-slate-200 bg-slate-50 pl-3 pr-8 py-1.5 text-sm font-medium text-slate-800 truncate focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-500"
            >
              {!activeSession && <option value="">Choose your notes</option>}
              {activeSession && !hasActiveInList && (
                <option value={activeSession.session_id}>
                  {activeSession.title}
                </option>
              )}
              {sessions.map((sess) => (
                <option key={sess.session_id} value={sess.session_id}>
                  {sess.title}
                </option>
              ))}
            </select>
            <ChevronDown className="h-4 w-4 text-slate-400 pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2" />
          </div>
        ) : (
          <span className="text-sm font-medium text-slate-500 truncate">
            New notes
          </span>
        )}
      </div>

      <div className="flex items-center gap-1.5 sm:gap-2.5 shrink-0">
        <button
          type="button"
          onClick={onOpenSettings}
          title="Credits and Gemini key"
          aria-label="Credits and Gemini key"
          className={`inline-flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium transition-colors cursor-pointer ${meterStyle}`}
        >
          {isByok ? (
            <>
              <ShieldCheck className="h-3.5 w-3.5 text-emerald-600" />
              <span className="hidden sm:inline">Your key</span>
              {activeHint && (
                <span className="hidden md:inline text-emerald-700/80">({activeHint})</span>
              )}
            </>
          ) : quotaLoading ? (
            <>
              <Gauge className="h-3.5 w-3.5 animate-pulse" />
              <span className="hidden sm:inline">Checking credits…</span>
            </>
          ) : quota ? (
            <>
              <Gauge className="h-3.5 w-3.5" />
              <span className="hidden md:inline">
                {formatWindow(quota.daily)} credits today
              </span>
              <span className="md:hidden">{formatWindow(quota.daily)}</span>
            </>
          ) : (
            <>
              <Gauge className="h-3.5 w-3.5 text-slate-400" />
              <span className="hidden sm:inline">Credits unavailable</span>
            </>
          )}
        </button>

        <button
          type="button"
          onClick={onOpenSettings}
          aria-label="Settings"
          className="hidden sm:inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 transition-colors cursor-pointer"
        >
          <Settings className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Settings</span>
        </button>

        <Link to="/library" aria-label="Library" title="Library" className={ICON_LINK}>
          <Library className="h-3.5 w-3.5" />
          <span className="hidden xl:inline">Library</span>
        </Link>

        {(signedIn || accountsAvailable) && (
          <Link
            to={signedIn ? '/account' : '/login'}
            aria-label={signedIn ? 'Account' : 'Log in'}
            title={signedIn ? 'Account' : 'Log in'}
            className={ICON_LINK}
          >
            <UserRound className="h-3.5 w-3.5" />
            <span className="hidden xl:inline">{signedIn ? 'Account' : 'Log in'}</span>
          </Link>
        )}

        <button
          type="button"
          onClick={onNewNotes}
          aria-label="New notes"
          className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 transition-colors shadow-xs cursor-pointer"
        >
          <Plus className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">New notes</span>
        </button>
      </div>
    </header>
  );
}
