import { useEffect, useRef, useState } from 'react';
import {
  Crosshair,
  Focus,
  Loader2,
  MapPin,
  RotateCcw,
  Send,
  Sparkles,
  X,
} from 'lucide-react';
import ActionErrorBanner from './ActionErrorBanner.jsx';
import MathText from './MathText.jsx';

const QUICK_CHIPS = [
  'Explain simply',
  'Why this step?',
  'What symbol is this?',
];

function isRefSame(a, b) {
  if (!a || !b) return false;
  if (a.page_number !== b.page_number) return false;
  if (a.block_id && b.block_id) return a.block_id === b.block_id;
  return Array.isArray(a.box) && Array.isArray(b.box) && a.box.join(',') === b.box.join(',');
}

/**
 * Circle and ask panel:
 * - Displays the active circled spot or clicked page block with [ymin, xmin, ymax, xmax]
 * - Quick prompt chips ("Explain simply", "Why this step?", "What symbol is this?")
 * - Multi-turn follow-up conversation inside the active circled region
 * - Clickable highlight chips that focus & pulse referenced boxes on NoteCanvas
 */
export default function AskPanel({
  selectedRegion = null,
  messages = [],
  loading = false,
  errorInfo = null,
  activeHighlightRef = null,
  selectedTone = 'friend',
  selectedLanguage = 'english',
  onAskQuestion,
  onRetryLast,
  onClearThread,
  onHighlightRef,
  onClearHighlight,
  onFocusRegion,
  onStartRecircle,
  onClearRegion,
  onOpenSettings,
}) {
  const [draft, setDraft] = useState('');
  const threadEndRef = useRef(null);

  useEffect(() => {
    threadEndRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }, [messages.length, loading]);

  if (!selectedRegion) {
    return (
      <div className="space-y-3">
        <div className="rounded-xl border border-slate-200 bg-amber-50/50 p-4 space-y-2">
          <h2 className="text-sm font-semibold text-slate-900">
            Ask about any spot on the page
          </h2>
          <p className="text-xs text-slate-600 leading-relaxed">
            Draw a box around a symbol, equation or table cell, or just click a part of the page.
          </p>
          {onStartRecircle && (
            <button
              type="button"
              onClick={onStartRecircle}
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 bg-white px-3 py-1.5 text-xs font-medium text-amber-800 hover:bg-amber-50 cursor-pointer"
            >
              <Crosshair className="h-3.5 w-3.5" />
              <span>Circle a spot</span>
            </button>
          )}
        </div>
      </div>
    );
  }

  function handleSubmit(event) {
    event.preventDefault();
    const trimmed = draft.trim();
    if (!trimmed || loading) return;
    setDraft('');
    onAskQuestion?.(trimmed);
  }

  function handleComposerKeyDown(event) {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      handleSubmit(event);
    }
  }

  return (
    <div className="flex flex-col h-full min-h-0 gap-3">
      {/* Active Region Summary Card */}
      <div className="shrink-0 rounded-xl border border-amber-200 bg-amber-50/45 p-3 space-y-2.5">
        <div className="flex items-center justify-between gap-2">
          <span className="inline-flex items-center gap-1.5 rounded-full bg-amber-100 px-2.5 py-0.5 text-[11px] font-semibold text-amber-900 truncate">
            <Crosshair className="h-3 w-3 shrink-0" />
            <span className="truncate">
              {selectedRegion.block?.block_id
                ? selectedRegion.block.type.replaceAll('_', ' ')
                : 'Your circled spot'}
            </span>
          </span>
          <span className="shrink-0 rounded bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600 ring-1 ring-slate-200">
            Page {selectedRegion.page_number}
          </span>
        </div>

        {selectedRegion.block?.brief_content && (
          <p className="text-[11px] text-slate-700 leading-relaxed line-clamp-2">
            {selectedRegion.block.brief_content}
          </p>
        )}

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={onFocusRegion}
            className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2 py-1 text-[11px] font-medium text-indigo-700 hover:bg-indigo-100 cursor-pointer"
          >
            <Focus className="h-3 w-3" />
            <span>Zoom to it</span>
          </button>
          <button
            type="button"
            onClick={onStartRecircle}
            className="inline-flex items-center gap-1 rounded-md border border-amber-300 bg-white px-2 py-1 text-[11px] font-medium text-amber-800 hover:bg-amber-50 cursor-pointer"
          >
            <Crosshair className="h-3 w-3" />
            <span>Circle again</span>
          </button>
          {activeHighlightRef && onClearHighlight && (
            <button
              type="button"
              onClick={onClearHighlight}
              className="inline-flex items-center gap-1 rounded-md border border-cyan-300 bg-cyan-50 px-2 py-1 text-[11px] font-medium text-cyan-800 hover:bg-cyan-100 cursor-pointer"
            >
              <X className="h-3 w-3" />
              <span>Hide highlight</span>
            </button>
          )}
          <button
            type="button"
            onClick={onClearRegion}
            className="ml-auto inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 cursor-pointer"
          >
            <X className="h-3 w-3" />
            <span>Clear</span>
          </button>
        </div>
      </div>

      {/* Quick Prompt Chips */}
      <div className="shrink-0 flex flex-wrap gap-1.5" role="group" aria-label="Quick questions">
        {QUICK_CHIPS.map((chip) => (
          <button
            key={chip}
            type="button"
            disabled={loading}
            onClick={() => onAskQuestion?.(chip)}
            className="inline-flex items-center gap-1 rounded-full border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-medium text-slate-700 hover:border-indigo-300 hover:bg-indigo-50 hover:text-indigo-700 disabled:opacity-45 cursor-pointer disabled:cursor-not-allowed transition-colors"
          >
            <Sparkles className="h-2.5 w-2.5 text-indigo-500 shrink-0" />
            <span>{chip}</span>
          </button>
        ))}
      </div>

      {/* Conversation Thread */}
      <div className="flex-1 min-h-0 overflow-y-auto space-y-2.5 pr-0.5">
        {messages.length > 0 && (
          <div className="flex items-center justify-between text-[10px] text-slate-400 px-0.5">
            <span className="capitalize">
              {selectedTone.replace('_', ' ')}, {selectedLanguage}
            </span>
            {onClearThread && (
              <button
                type="button"
                disabled={loading}
                onClick={onClearThread}
                className="inline-flex items-center gap-1 text-slate-500 hover:text-slate-800 disabled:opacity-40 cursor-pointer"
              >
                <RotateCcw className="h-2.5 w-2.5" />
                <span>Start over</span>
              </button>
            )}
          </div>
        )}

        {messages.map((msg, idx) => {
          if (msg.role === 'user') {
            return (
              <div key={`msg-${idx}`} className="flex justify-end">
                <div className="max-w-[88%] rounded-2xl rounded-br-sm bg-indigo-600 px-3 py-2 text-xs text-white leading-relaxed shadow-xs">
                  {msg.content}
                </div>
              </div>
            );
          }

          const refs = msg.highlight_boxes || [];
          return (
            <div
              key={`msg-${idx}`}
              data-testid="ask-answer-card"
              className="rounded-xl border border-slate-200 bg-white p-3 shadow-xs space-y-2"
            >
              {msg.spatial_cue && (
                <div className="flex items-center gap-1 text-[11px] font-medium text-indigo-600">
                  <MapPin className="h-3 w-3 shrink-0" />
                  <span>{msg.spatial_cue}</span>
                </div>
              )}

              <MathText text={msg.content} className="text-sm text-slate-700 leading-relaxed" />

              {refs.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 pt-1 border-t border-slate-100">
                  <span className="text-[10px] font-semibold uppercase tracking-wide text-slate-400 mr-0.5">
                    On the page
                  </span>
                  {refs.map((ref, refIdx) => {
                    const isActive = isRefSame(activeHighlightRef, ref);
                    const chipLabel =
                      ref.label ||
                      (ref.block_id
                        ? `Page ${ref.page_number} · ${ref.block_id}`
                        : `Page ${ref.page_number}`);
                    return (
                      <button
                        key={`${ref.block_id || refIdx}-${ref.page_number}`}
                        type="button"
                        aria-pressed={isActive}
                        onClick={() =>
                          isActive ? onClearHighlight?.() : onHighlightRef?.(ref)
                        }
                        className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold transition-colors cursor-pointer ${
                          isActive
                            ? 'border-cyan-500 bg-cyan-600 text-white shadow-xs'
                            : 'border-cyan-300 bg-cyan-50 text-cyan-900 hover:bg-cyan-100'
                        }`}
                      >
                        <Focus className="h-2.5 w-2.5 shrink-0" />
                        <span>{chipLabel}</span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}

        {loading && (
          <div
            role="status"
            aria-live="polite"
            className="rounded-xl border border-indigo-200 bg-indigo-50/60 px-3 py-2.5 flex items-center gap-2 text-xs text-indigo-900"
          >
            <Loader2 className="h-3.5 w-3.5 animate-spin text-indigo-600 shrink-0" />
            <span>Looking closely at that spot…</span>
          </div>
        )}

        <ActionErrorBanner
          errorInfo={errorInfo}
          loading={loading}
          onRetry={onRetryLast}
          onOpenSettings={onOpenSettings}
        />

        {messages.length === 0 && !loading && !errorInfo && (
          <p className="text-[11px] text-slate-400 px-1 leading-relaxed">
            Pick a question above or type your own. You can keep asking about the same spot.
          </p>
        )}

        <div ref={threadEndRef} />
      </div>

      {/* Composer */}
      <form onSubmit={handleSubmit} className="shrink-0 flex items-end gap-1.5 pt-2 border-t border-slate-100">
        <textarea
          rows={2}
          maxLength={1000}
          disabled={loading}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={handleComposerKeyDown}
          placeholder="Ask about this circled spot… (Enter to send)"
          aria-label="Question about circled region"
          className="flex-1 resize-none rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-900 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 focus:border-indigo-500 disabled:bg-slate-50"
        />
        <button
          type="submit"
          disabled={loading || !draft.trim()}
          aria-label="Send question"
          className="h-9 w-9 shrink-0 rounded-lg bg-indigo-600 text-white flex items-center justify-center hover:bg-indigo-700 disabled:opacity-45 cursor-pointer disabled:cursor-not-allowed shadow-xs"
        >
          <Send className="h-3.5 w-3.5" />
        </button>
      </form>
    </div>
  );
}
