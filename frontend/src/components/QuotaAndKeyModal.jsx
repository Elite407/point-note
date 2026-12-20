import { useEffect, useId, useRef, useState } from 'react';
import { CheckCircle2, Eye, EyeOff, KeyRound, ShieldCheck, Trash2, X } from 'lucide-react';
import {
  getSessionByokHint,
  getSessionByokKey,
  removeByok,
  setSessionByokKey,
  validateByok,
} from '../api/client.js';

function MeterBar({ label, windowData }) {
  if (!windowData) return null;
  const unlimited = windowData.limit == null;
  const limit = unlimited ? 0 : Math.max(1, windowData.limit);
  const used = Math.max(0, windowData.used ?? 0);
  const pct = unlimited ? 100 : Math.min(100, Math.round((used / limit) * 100));

  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between text-xs">
        <span className="font-medium text-slate-700">{label}</span>
        <span className="text-slate-500">
          {unlimited ? 'Unlimited (BYOK)' : `${windowData.remaining} / ${windowData.limit} left`}
        </span>
      </div>
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={unlimited ? undefined : limit}
        aria-valuenow={unlimited ? undefined : used}
        aria-valuetext={
          unlimited ? 'Unlimited with BYOK' : `${windowData.remaining} of ${windowData.limit} left`
        }
        className="h-2 rounded-full bg-slate-100 overflow-hidden"
      >
        <div
          className={`h-full rounded-full transition-all ${
            unlimited
              ? 'w-full bg-emerald-400/50'
              : pct >= 90
                ? 'bg-rose-500'
                : pct >= 70
                  ? 'bg-amber-500'
                  : 'bg-indigo-600'
          }`}
          style={unlimited ? undefined : { width: `${pct}%` }}
        />
      </div>
    </div>
  );
}

export default function QuotaAndKeyModal({ isOpen, onClose, quota, onQuotaUpdated }) {
  const titleId = useId();
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [showKey, setShowKey] = useState(false);
  const [saveOnServer, setSaveOnServer] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [feedback, setFeedback] = useState(null);

  const inputRef = useRef(null);
  const previousFocusRef = useRef(null);

  useEffect(() => {
    if (!isOpen) return undefined;
    previousFocusRef.current = document.activeElement;
    setApiKeyInput(getSessionByokKey());
    setShowKey(false);
    setSaveOnServer(false);
    setFeedback(null);

    const timer = window.setTimeout(() => {
      inputRef.current?.focus();
    }, 0);

    function handleKeyDown(event) {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose?.();
      }
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('keydown', handleKeyDown);
      if (previousFocusRef.current && typeof previousFocusRef.current.focus === 'function') {
        previousFocusRef.current.focus();
      }
    };
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const sessionKeyHint = getSessionByokHint();
  const hasSessionKey = Boolean(getSessionByokKey());
  const isByokActive = hasSessionKey || quota?.key_mode === 'byok';

  async function handleValidateAndActivate(event) {
    event.preventDefault();
    const trimmed = apiKeyInput.trim();
    if (!trimmed) {
      setFeedback({ ok: false, text: 'Enter a Gemini API key first.' });
      return;
    }

    setSubmitting(true);
    setFeedback(null);
    try {
      const res = await validateByok(trimmed, saveOnServer);
      if (!res.valid) {
        setFeedback({ ok: false, text: res.message || 'Key validation failed.' });
        return;
      }
      if (saveOnServer) {
        setSessionByokKey('');
        setApiKeyInput('');
        setShowKey(false);
      } else {
        setSessionByokKey(trimmed);
      }
      setFeedback({ ok: true, text: res.message });
      await onQuotaUpdated?.();
    } catch (err) {
      setFeedback({ ok: false, text: err.message || 'Unable to validate key right now.' });
    } finally {
      setSubmitting(false);
    }
  }

  async function handleClearByok() {
    setSubmitting(true);
    setFeedback(null);
    try {
      if (quota?.saved_byok_hint) {
        await removeByok();
      }
      setSessionByokKey('');
      setApiKeyInput('');
      setShowKey(false);
      setFeedback({ ok: true, text: 'BYOK key cleared. Switched back to managed credits.' });
      await onQuotaUpdated?.();
    } catch (err) {
      setFeedback({ ok: false, text: err.message || 'Could not clear saved server key.' });
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose?.();
      }}
      className="fixed inset-0 z-50 bg-slate-900/50 backdrop-blur-xs flex items-center justify-center p-4"
    >
      <div className="w-full max-w-lg rounded-2xl border border-slate-200 bg-white shadow-xl overflow-hidden">
        <div className="px-5 py-4 border-b border-slate-200 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="h-8 w-8 rounded-lg bg-indigo-50 text-indigo-600 flex items-center justify-center">
              <KeyRound className="h-4 w-4" />
            </div>
            <div>
              <h2 id={titleId} className="text-sm font-semibold text-slate-900">
                AI Credits &amp; Bring Your Own Key (BYOK)
              </h2>
              <p className="text-xs text-slate-500">
                Plan: <span className="font-medium uppercase">{quota?.plan || 'free'}</span> · Max{' '}
                {quota?.max_pages_per_session ?? 5} pages/session
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="rounded-lg p-1.5 text-slate-400 hover:text-slate-700 hover:bg-slate-100 cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="p-5 space-y-5">
          <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                Credit Quotas
              </span>
              {isByokActive && (
                <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-800">
                  <ShieldCheck className="h-3 w-3" /> BYOK Active (0 Platform Credits)
                </span>
              )}
            </div>
            {quota ? (
              <div className="space-y-2.5">
                <MeterBar label="Current Session Cap" windowData={quota.session} />
                <MeterBar label="Daily Cap (24h)" windowData={quota.daily} />
                <MeterBar label="Weekly Cap (7d)" windowData={quota.weekly} />
              </div>
            ) : (
              <p className="text-xs text-slate-500">
                Start the FastAPI backend on port 8000 to load live credit usage.
              </p>
            )}
          </div>

          <form onSubmit={handleValidateAndActivate} className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <label htmlFor="byok-input" className="text-xs font-semibold text-slate-700">
                User Gemini API Key (X-User-Gemini-Key)
              </label>
              {hasSessionKey ? (
                <span className="text-[11px] text-emerald-700 font-medium">
                  Session key: {sessionKeyHint}
                </span>
              ) : (
                quota?.saved_byok_hint && (
                  <span className="text-[11px] text-emerald-700 font-medium">
                    Saved on server: {quota.saved_byok_hint}
                  </span>
                )
              )}
            </div>
            <div className="relative">
              <input
                ref={inputRef}
                id="byok-input"
                type={showKey ? 'text' : 'password'}
                value={apiKeyInput}
                onChange={(e) => setApiKeyInput(e.target.value)}
                placeholder="AIza…"
                autoComplete="off"
                className="w-full rounded-lg border border-slate-300 px-3 py-2 pr-10 text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-500"
              />
              <button
                type="button"
                onClick={() => setShowKey((prev) => !prev)}
                aria-label={showKey ? 'Hide key' : 'Show key'}
                className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-700 cursor-pointer"
              >
                {showKey ? <EyeOff className="h-4 w-4" /> : <Eye className="h-4 w-4" />}
              </button>
            </div>

            <label className="flex items-center gap-2 text-xs text-slate-600 cursor-pointer">
              <input
                type="checkbox"
                checked={saveOnServer}
                onChange={(e) => setSaveOnServer(e.target.checked)}
                className="rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
              />
              <span>Save encrypted on server (Fernet AES-128) instead of session-only</span>
            </label>

            {feedback && (
              <div
                role="status"
                aria-live="polite"
                className={`rounded-lg px-3 py-2 text-xs flex items-center gap-2 ${
                  feedback.ok ? 'bg-emerald-50 text-emerald-800' : 'bg-rose-50 text-rose-800'
                }`}
              >
                {feedback.ok && <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />}
                <span>{feedback.text}</span>
              </div>
            )}

            <div className="flex items-center justify-between pt-1">
              <button
                type="button"
                disabled={submitting || !isByokActive}
                onClick={handleClearByok}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
              >
                <Trash2 className="h-3.5 w-3.5" />
                <span>Clear BYOK</span>
              </button>
              <button
                type="submit"
                disabled={submitting}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-indigo-700 disabled:opacity-50 cursor-pointer"
              >
                {submitting ? 'Validating…' : 'Validate & Activate'}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
}
