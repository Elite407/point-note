import { useEffect } from 'react';
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Eye,
  EyeOff,
  Globe,
  Layers,
  Link2,
  Loader2,
  Lock,
  Sparkles,
  UserRound,
} from 'lucide-react';
import ActionErrorBanner from './ActionErrorBanner.jsx';
import MathText from './MathText.jsx';
import { getCrossPageDependencyRefs } from '../utils/spotlight.js';

const TONE_OPTIONS = [
  { id: 'friend', label: 'Friend', hint: 'Warm, intuition-first buddy' },
  { id: 'prof', label: 'Prof', hint: 'Formal, rigorous derivations' },
  { id: 'exam_cram', label: 'Exam cram', hint: 'Fast formula & trick recap' },
];

const LANGUAGE_OPTIONS = [
  { id: 'english', label: 'English' },
  { id: 'hinglish', label: 'Hinglish' },
];

function isEditableTarget(target) {
  if (!target || !(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (target.isContentEditable) return true;
  return Boolean(target.closest('[contenteditable="true"], [role="dialog"]'));
}

/**
 * Walkthrough panel:
 * - Tone and language switcher (styles outside the plan are locked)
 * - Step cards with Previous / Next + ← / → keyboard shortcuts
 * - Auto page-flip callback via onGoToStep, KaTeX math rendering, and cross-page refs
 */
export default function WalkthroughPanel({
  steps = [],
  pages = [],
  activeStepIndex = 0,
  activePage = null,
  activePageNumber = 1,
  hasSession = false,
  loading = false,
  errorInfo = null,
  selectedTone = 'friend',
  selectedLanguage = 'english',
  allowedTones = ['friend'],
  allowedLanguages = ['english'],
  spotlightEnabled = true,
  quickRecallEnabled = false,
  revealedSpotIndices = [],
  shortcutsDisabled = false,
  lockedHint = 'Add your own Gemini key in Settings to use this',
  onSelectTone,
  onSelectLanguage,
  onToggleQuickRecall,
  onGoToStep,
  onJumpToPage,
  onInspectDependencyRef,
  onReturnToStep,
  onGenerateWalkthrough,
  onOpenSettings,
  onOpenInspector,
}) {
  const safeIndex = Math.min(activeStepIndex, Math.max(0, steps.length - 1));
  const activeStep = steps[safeIndex] || null;

  useEffect(() => {
    if (shortcutsDisabled || !steps.length) return undefined;

    function handleKeyDown(event) {
      if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      if (isEditableTarget(event.target)) return;
      if (document.querySelector('[role="dialog"]')) return;

      if (event.key === 'ArrowLeft' && safeIndex > 0) {
        event.preventDefault();
        onGoToStep?.(safeIndex - 1);
      } else if (event.key === 'ArrowRight' && safeIndex < steps.length - 1) {
        event.preventDefault();
        onGoToStep?.(safeIndex + 1);
      }
    }

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [shortcutsDisabled, steps.length, safeIndex, onGoToStep]);

  const crossPageRefs = getCrossPageDependencyRefs(activeStep, pages);
  const viewingDifferentPage =
    activeStep && activePageNumber && activePageNumber !== activeStep.page_number;
  const pageInkPct = activePage ? Math.round((activePage.ink_coverage || 0) * 100) : null;
  const pageInkPass = pageInkPct != null && pageInkPct >= 85;
  const activeToneLabel = TONE_OPTIONS.find((t) => t.id === selectedTone)?.label || selectedTone;
  const activeLangLabel =
    LANGUAGE_OPTIONS.find((l) => l.id === selectedLanguage)?.label || selectedLanguage;
  const primarySpotCount = activeStep?.primary_boxes?.length || 0;
  const revealedCount = revealedSpotIndices.filter((idx) => idx >= 0 && idx < primarySpotCount).length;

  return (
    <div className="flex flex-col gap-3">
      {/* Live Page Coverage & Block Summary Strip */}
      {activePage && (
        <button
          type="button"
          onClick={() => onOpenInspector?.()}
          title="See what was read on this page"
          className="hidden lg:flex w-full rounded-xl border border-slate-200 bg-white px-3 py-2 items-center justify-between gap-2 text-[11px] hover:border-indigo-200 hover:bg-indigo-50/30 transition-colors cursor-pointer"
        >
          <span className="inline-flex items-center gap-1.5 font-medium text-slate-700">
            <Layers className="h-3.5 w-3.5 text-indigo-600 shrink-0" />
            <span>
              Page {activePage.page_number} · {activePage.blocks?.length || 0} parts found
            </span>
          </span>
          <span
            data-testid="walkthrough-ink-badge"
            className={`rounded-full px-2 py-0.5 font-semibold tabular-nums ${
              pageInkPass ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'
            }`}
          >
            {pageInkPct}% read
          </span>
        </button>
      )}

      {/* Tone × Language Switcher */}
      <div className="rounded-xl border border-slate-200 bg-slate-50/75 p-3 space-y-2.5">
        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-500">
            <span className="inline-flex items-center gap-1">
              <UserRound className="h-3 w-3" />
              <span>Style</span>
            </span>
          </div>
          <div className="grid grid-cols-3 gap-1" role="group" aria-label="Explanation style">
            {TONE_OPTIONS.map((tone) => {
              const allowed = allowedTones.includes(tone.id);
              const active = selectedTone === tone.id;
              return (
                <button
                  key={tone.id}
                  type="button"
                  disabled={!allowed}
                  aria-pressed={active}
                  title={allowed ? tone.hint : lockedHint}
                  onClick={() => onSelectTone?.(tone.id)}
                  className={`inline-flex items-center justify-center gap-1 rounded-lg border px-2 py-1.5 text-[11px] font-medium transition-colors ${
                    active
                      ? 'border-indigo-300 bg-indigo-600 text-white shadow-xs'
                      : allowed
                        ? 'border-slate-200 bg-white text-slate-700 hover:bg-slate-100 cursor-pointer'
                        : 'border-slate-200/70 bg-slate-100/70 text-slate-400 cursor-not-allowed'
                  }`}
                >
                  {!allowed && <Lock className="h-2.5 w-2.5 shrink-0" />}
                  <span className="truncate">{tone.label}</span>
                </button>
              );
            })}
          </div>
        </div>

        <div className="space-y-1.5">
          <div className="flex items-center justify-between text-[11px] font-semibold uppercase tracking-wide text-slate-500">
            <span className="inline-flex items-center gap-1">
              <Globe className="h-3 w-3" />
              <span>Language</span>
            </span>
          </div>
          <div className="grid grid-cols-2 gap-1" role="group" aria-label="Explanation language">
            {LANGUAGE_OPTIONS.map((lang) => {
              const allowed = allowedLanguages.includes(lang.id);
              const active = selectedLanguage === lang.id;
              return (
                <button
                  key={lang.id}
                  type="button"
                  disabled={!allowed}
                  aria-pressed={active}
                  title={
                    allowed
                      ? `Explain in ${lang.label}`
                      : lockedHint
                  }
                  onClick={() => onSelectLanguage?.(lang.id)}
                  className={`inline-flex items-center justify-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors ${
                    active
                      ? 'border-indigo-200 bg-indigo-50 text-indigo-700'
                      : allowed
                        ? 'border-slate-200 bg-white text-slate-700 hover:bg-slate-100 cursor-pointer'
                        : 'border-slate-200/70 bg-slate-100/70 text-slate-400 cursor-not-allowed'
                  }`}
                >
                  {!allowed && <Lock className="h-2.5 w-2.5 shrink-0" />}
                  <span>{lang.label}</span>
                </button>
              );
            })}
          </div>
        </div>
      </div>

      <ActionErrorBanner
        errorInfo={errorInfo}
        loading={loading}
        onRetry={
          onGenerateWalkthrough
            ? () => onGenerateWalkthrough(selectedTone, selectedLanguage)
            : null
        }
        onOpenSettings={onOpenSettings}
      />

      {steps.length > 0 && (
        <div className="space-y-1">
          <button
            type="button"
            data-testid="quick-recall-toggle"
            aria-pressed={quickRecallEnabled}
            onClick={() => onToggleQuickRecall?.()}
            title="Blur the active step's highlighted spots so you can recall them before revealing"
            className={`w-full inline-flex items-center justify-between gap-2 rounded-xl border px-3 py-2 text-[11px] font-semibold transition-colors cursor-pointer ${
              quickRecallEnabled
                ? 'border-indigo-300 bg-indigo-50 text-indigo-800 shadow-xs hover:bg-indigo-100/80'
                : 'border-slate-200 bg-white text-slate-700 hover:border-indigo-200 hover:bg-slate-50'
            }`}
          >
            <span className="inline-flex items-center gap-1.5 min-w-0">
              {quickRecallEnabled ? (
                <EyeOff className="h-3.5 w-3.5 text-indigo-600 shrink-0" />
              ) : (
                <Eye className="h-3.5 w-3.5 text-slate-500 shrink-0" />
              )}
              <span className="truncate">Hide highlighted spots</span>
            </span>
            <span
              className={`shrink-0 rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                quickRecallEnabled ? 'bg-indigo-600 text-white' : 'bg-slate-100 text-slate-500'
              }`}
            >
              {quickRecallEnabled ? 'On' : 'Off'}
            </span>
          </button>
          {quickRecallEnabled && (
            <p className="px-1 text-[10px] text-indigo-700/90">
              {spotlightEnabled
                ? primarySpotCount > 0 && revealedCount > 0
                  ? `${revealedCount}/${primarySpotCount} revealed · changing steps re-hides spots`
                  : 'Try to remember what’s there, then click a blurred spot to check.'
                : 'Turn on Spotlight above the page to use this.'}
            </p>
          )}
        </div>
      )}

      {/* Loading / Step Card / Empty State */}
      {/* On phones the explanation comes before the settings above. */}
      <div className="order-first lg:order-none">
        {loading ? (
          <div
            role="status"
            aria-live="polite"
            data-testid="walkthrough-loading"
            className="rounded-xl border border-indigo-200 bg-indigo-50/60 p-5 text-center space-y-2.5"
          >
            <Loader2 className="h-6 w-6 text-indigo-600 animate-spin mx-auto" />
            <div className="space-y-1">
              <p className="text-xs font-semibold text-indigo-950">
                Writing your {activeToneLabel} walkthrough in {activeLangLabel}…
              </p>
              <p className="text-[11px] text-indigo-800/80 leading-relaxed">
                Working out the order of the steps, then checking each explanation against your page.
              </p>
            </div>
          </div>
        ) : activeStep ? (
          <div
            data-testid="walkthrough-step-card"
            className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs space-y-3"
          >
            <div className="flex items-center justify-between gap-2">
              <span className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-2.5 py-0.5 text-[11px] font-semibold text-indigo-700">
                <Sparkles className="h-3 w-3 shrink-0" />
                <span>
                  Step {activeStep.step_number} of {steps.length}
                </span>
              </span>
              <button
                type="button"
                onClick={() => onJumpToPage?.(activeStep.page_number)}
                className="rounded bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600 hover:bg-slate-200 cursor-pointer"
                title={`Jump to page ${activeStep.page_number}`}
              >
                Page {activeStep.page_number}
              </button>
            </div>

            {viewingDifferentPage && (
              <button
                type="button"
                onClick={() =>
                  onReturnToStep ? onReturnToStep() : onJumpToPage?.(activeStep.page_number)
                }
                className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1.5 text-[11px] font-semibold text-indigo-700 hover:bg-indigo-100 cursor-pointer"
              >
                <ArrowLeft className="h-3 w-3 shrink-0" />
                <span>Back to Step {activeStep.step_number} (Page {activeStep.page_number})</span>
              </button>
            )}

            {steps.length > 1 && (
              <div className="flex flex-wrap gap-1" aria-label="Jump to walkthrough step">
                {steps.map((step, idx) => {
                  const isCurrent = idx === safeIndex;
                  return (
                    <button
                      key={`step-pill-${step.step_number}-${idx}`}
                      type="button"
                      aria-current={isCurrent ? 'step' : undefined}
                      onClick={() => onGoToStep?.(idx)}
                      className={`h-6 min-w-6 rounded-md px-1.5 text-[11px] font-semibold tabular-nums transition-colors cursor-pointer ${
                        isCurrent
                          ? 'bg-indigo-600 text-white shadow-xs'
                          : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                      }`}
                    >
                      {step.step_number}
                    </button>
                  );
                })}
              </div>
            )}

            <div className="space-y-1">
              <h2 className="font-display text-lg font-bold text-slate-900">{activeStep.title}</h2>
              <p className="text-xs font-medium text-indigo-600">{activeStep.spatial_cue}</p>
            </div>

            {activeStep.visual_callout && (
              <div className="rounded-lg border border-indigo-100 bg-indigo-50/55 px-3 py-2 text-[11px] font-medium text-indigo-900">
                <MathText text={activeStep.visual_callout} />
              </div>
            )}

            <MathText
              text={activeStep.explanation}
              className="text-sm text-slate-700 leading-relaxed"
            />

            {activeStep.why_this_matters && (
              <div className="rounded-lg border border-emerald-100 bg-emerald-50/55 px-3 py-2 space-y-0.5">
                <p className="text-[10px] font-semibold uppercase tracking-wide text-emerald-700">
                  Why this matters
                </p>
                <MathText
                  text={activeStep.why_this_matters}
                  className="text-[11px] text-emerald-950 leading-relaxed"
                />
              </div>
            )}

            {crossPageRefs.length > 0 && (
              <div className="space-y-1 pt-1">
                <p className="text-[10px] font-semibold uppercase tracking-wide text-amber-700">
                  From another page
                </p>
                <div className="flex flex-wrap items-center gap-1.5">
                  {crossPageRefs.map((ref, idx) => (
                    <button
                      key={`${ref.block_id || idx}-${ref.page_number}`}
                      type="button"
                      data-testid="cross-page-dep-badge"
                      onClick={() =>
                        onInspectDependencyRef
                          ? onInspectDependencyRef(ref)
                          : onJumpToPage?.(ref.page_number)
                      }
                      className="inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-50 px-2.5 py-0.5 text-[11px] font-medium text-amber-900 hover:bg-amber-100 cursor-pointer transition-colors"
                    >
                      <Link2 className="h-3 w-3 text-amber-600 shrink-0" />
                      <span>{ref.displayLabel}</span>
                    </button>
                  ))}
                </div>
              </div>
            )}

            <div className="flex items-center justify-between pt-2.5 border-t border-slate-100">
              <button
                type="button"
                disabled={safeIndex <= 0}
                onClick={() => onGoToStep?.(safeIndex - 1)}
                className="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
              >
                <ChevronLeft className="h-3.5 w-3.5" />
                <span>Previous</span>
              </button>
              <span className="hidden sm:inline text-[10px] text-slate-400">← / → keys</span>
              <button
                type="button"
                disabled={safeIndex >= steps.length - 1}
                onClick={() => onGoToStep?.(safeIndex + 1)}
                className="inline-flex items-center gap-1 rounded-md bg-indigo-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
              >
                <span>Next</span>
                <ChevronRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>
        ) : (
          <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-3">
            <div className="space-y-1.5">
              <h2 className="text-sm font-semibold text-slate-900">
                {hasSession ? 'No walkthrough in this style yet' : 'Your walkthrough will appear here'}
              </h2>
              <p className="text-xs text-slate-600 leading-relaxed">
                {hasSession
                  ? `Create one in ${activeToneLabel} style, in ${activeLangLabel}.`
                  : 'Upload your notes first. Then go through them one step at a time with the Next button or the arrow keys.'}
              </p>
            </div>
            {hasSession && onGenerateWalkthrough && (
              <div className="space-y-1.5">
                <button
                  type="button"
                  onClick={() => onGenerateWalkthrough(selectedTone, selectedLanguage)}
                  className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white hover:bg-indigo-700 transition-colors shadow-xs cursor-pointer"
                >
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>
                    Create walkthrough
                  </span>
                </button>
                <p className="text-center text-[10px] text-slate-400">
                  Uses about 10 credits per page, or none with your own key
                </p>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
