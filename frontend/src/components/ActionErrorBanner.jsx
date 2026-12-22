import { useEffect, useState } from 'react';
import { AlertCircle, Clock, KeyRound, RefreshCw } from 'lucide-react';

/**
 * Shared actionable error banner for UploadDropzone, WalkthroughPanel, and AskPanel.
 * - 429 Rate Limit: live ticking Retry-After countdown disabling Retry until ready
 * - 402 Quota Exceeded: clear BYOK upgrade prompt with Settings button
 * - 401 / 503 Key Errors: direct Open Settings / BYOK action
 */
export default function ActionErrorBanner({
  errorInfo = null,
  loading = false,
  onRetry = null,
  onOpenSettings = null,
  className = '',
}) {
  const initialWait =
    errorInfo?.status === 429 && Number.isFinite(errorInfo?.retryAfter) && errorInfo.retryAfter > 0
      ? Math.ceil(errorInfo.retryAfter)
      : 0;

  const [secondsLeft, setSecondsLeft] = useState(initialWait);

  useEffect(() => {
    setSecondsLeft(initialWait);
    if (initialWait <= 0) return undefined;

    const timer = window.setInterval(() => {
      setSecondsLeft((prev) => {
        if (prev <= 1) {
          window.clearInterval(timer);
          return 0;
        }
        return prev - 1;
      });
    }, 1000);

    return () => window.clearInterval(timer);
  }, [errorInfo, initialWait]);

  if (!errorInfo) return null;

  const isRateLimited = errorInfo.status === 429;
  const isQuotaExceeded = errorInfo.status === 402;
  const isSlideUnavailable = errorInfo.detail?.error === 'slide_conversion_unavailable';
  const showByokButton =
    Boolean(onOpenSettings) &&
    !isSlideUnavailable &&
    (errorInfo.status === 401 || isQuotaExceeded || errorInfo.status === 503);
  const retryDisabled = loading || (isRateLimited && secondsLeft > 0);

  return (
    <div
      role="alert"
      data-testid="action-error-banner"
      className={`rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800 space-y-2 ${className}`}
    >
      <div className="flex items-start gap-2">
        {isRateLimited && secondsLeft > 0 ? (
          <Clock className="h-4 w-4 shrink-0 mt-0.5 text-rose-600" />
        ) : (
          <AlertCircle className="h-4 w-4 shrink-0 mt-0.5 text-rose-600" />
        )}
        <div className="space-y-1 leading-relaxed min-w-0">
          {isQuotaExceeded ? (
            <>
              <p className="font-semibold text-rose-900">
                Managed credits used — switch to BYOK to keep studying with your own Gemini API key.
              </p>
              {errorInfo.message && <p className="text-rose-800/90">{errorInfo.message}</p>}
            </>
          ) : isRateLimited ? (
            <>
              <p>{errorInfo.message}</p>
              <p className="text-[11px] font-medium text-rose-700 tabular-nums">
                {secondsLeft > 0
                  ? `Rate-limit cooldown: retry available in ${secondsLeft}s.`
                  : 'Rate-limit cooldown cleared — ready to retry.'}
              </p>
            </>
          ) : (
            <p>
              {errorInfo.message}
              {errorInfo.retryAfter != null && ` (Retry in ${errorInfo.retryAfter}s)`}
            </p>
          )}
        </div>
      </div>

      {(onRetry || showByokButton) && (
        <div className="flex flex-wrap items-center gap-2 pl-6">
          {onRetry && (
            <button
              type="button"
              disabled={retryDisabled}
              onClick={onRetry}
              className="inline-flex items-center gap-1 rounded-md border border-rose-300 bg-white px-2.5 py-1 text-[11px] font-semibold text-rose-800 hover:bg-rose-100 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer tabular-nums"
            >
              <RefreshCw className="h-3 w-3" />
              <span>
                {isRateLimited && secondsLeft > 0 ? `Retry in ${secondsLeft}s` : 'Retry'}
              </span>
            </button>
          )}
          {showByokButton && (
            <button
              type="button"
              onClick={onOpenSettings}
              className="inline-flex items-center gap-1 rounded-md bg-rose-700 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-rose-800 cursor-pointer"
            >
              <KeyRound className="h-3 w-3" />
              <span>{isQuotaExceeded ? 'Switch to BYOK' : 'Open Settings / BYOK'}</span>
            </button>
          )}
        </div>
      )}
    </div>
  );
}
