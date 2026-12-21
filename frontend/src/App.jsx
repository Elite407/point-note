import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  Bug,
  ChevronLeft,
  ChevronRight,
  Crosshair,
  Eye,
  EyeOff,
  Focus,
  Footprints,
  Link2,
  Maximize2,
  MessageCircleQuestion,
  RotateCcw,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import {
  ensureAuthSession,
  fetchQuota,
  getSession,
  getSessionByokHint,
  getSessionByokKey,
  listSessions,
} from './api/client.js';
import NoteCanvas, { MAX_ZOOM_SCALE, MIN_ZOOM_SCALE } from './components/NoteCanvas.jsx';
import PageStrip from './components/PageStrip.jsx';
import QuotaAndKeyModal from './components/QuotaAndKeyModal.jsx';
import TopBar from './components/TopBar.jsx';
import UploadDropzone from './components/UploadDropzone.jsx';

const SIDEBAR_TABS = [
  { id: 'walkthrough', label: 'Walkthrough', icon: Footprints },
  { id: 'ask', label: 'Circle & Ask', icon: MessageCircleQuestion },
  { id: 'debug', label: 'Pipeline Debug', icon: Bug },
];

const MIN_ZOOM_PCT = Math.round(MIN_ZOOM_SCALE * 100);
const MAX_ZOOM_PCT = Math.round(MAX_ZOOM_SCALE * 100);

export default function App() {
  const [sessions, setSessions] = useState([]);
  const [activeSession, setActiveSession] = useState(null);
  const [activePageNumber, setActivePageNumber] = useState(1);
  const [sidebarTab, setSidebarTab] = useState('walkthrough');

  const [quota, setQuota] = useState(null);
  const [quotaLoading, setQuotaLoading] = useState(true);
  const [workspaceError, setWorkspaceError] = useState('');
  const [isSettingsOpen, setIsSettingsOpen] = useState(false);

  // Canvas view state driven by NoteCanvas (Day 10 pan/zoom, Days 11-13 overlays)
  const canvasRef = useRef(null);
  const [zoomPct, setZoomPct] = useState(100);
  const [canResetView, setCanResetView] = useState(false);
  const [spotlightEnabled, setSpotlightEnabled] = useState(true);
  const [activeStepIndex, setActiveStepIndex] = useState(0);
  const [autoZoom, setAutoZoom] = useState(true);
  const [circleMode, setCircleMode] = useState(false);
  const [selectedRegion, setSelectedRegion] = useState(null);

  const loadAbortRef = useRef(null);
  const selectAbortRef = useRef(null);

  const loadWorkspaceData = useCallback(async (sessionId = null) => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    setQuotaLoading(true);
    try {
      await ensureAuthSession({ signal: controller.signal });
      const [quotaRes, sessionsRes] = await Promise.allSettled([
        fetchQuota(sessionId, { signal: controller.signal }),
        listSessions({ signal: controller.signal }),
      ]);
      if (controller.signal.aborted) return;

      if (quotaRes.status === 'fulfilled') {
        setQuota(quotaRes.value);
      } else {
        setQuota(null);
      }

      if (sessionsRes.status === 'fulfilled') {
        setSessions(sessionsRes.value);
      }
    } catch (err) {
      if (err?.name !== 'AbortError') {
        setQuota(null);
      }
    } finally {
      if (!controller.signal.aborted) {
        setQuotaLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    loadWorkspaceData(null);
    return () => {
      loadAbortRef.current?.abort();
      selectAbortRef.current?.abort();
    };
  }, [loadWorkspaceData]);

  async function handleSelectSession(sessionId) {
    if (!sessionId) return;
    selectAbortRef.current?.abort();
    const controller = new AbortController();
    selectAbortRef.current = controller;

    setWorkspaceError('');
    try {
      const loaded = await getSession(sessionId, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setActiveSession(loaded);
      setActivePageNumber(loaded.pages?.[0]?.page_number || 1);
      setActiveStepIndex(0);
      setSelectedRegion(null);
      setCircleMode(false);
      await loadWorkspaceData(sessionId);
    } catch (err) {
      if (err?.name !== 'AbortError') {
        setWorkspaceError(err?.message || 'Unable to load the selected study session.');
      }
    }
  }

  function handleNewNotesClick() {
    selectAbortRef.current?.abort();
    setActiveSession(null);
    setActivePageNumber(1);
    setActiveStepIndex(0);
    setSelectedRegion(null);
    setCircleMode(false);
    setZoomPct(100);
    setCanResetView(false);
    setWorkspaceError('');
    void loadWorkspaceData(null);
  }

  async function handleSessionReady(createdSession) {
    if (!createdSession) return;
    setActiveSession(createdSession);
    setActivePageNumber(createdSession.pages?.[0]?.page_number || 1);
    setActiveStepIndex(0);
    setSelectedRegion(null);
    setCircleMode(false);
    setZoomPct(100);
    setWorkspaceError('');
    await loadWorkspaceData(createdSession.session_id);
  }

  const handleSelectRegion = useCallback((region) => {
    setSelectedRegion(region);
    setCircleMode(false);
    setSidebarTab('ask');
  }, []);

  const activeSteps = useMemo(() => {
    const variants = activeSession?.walkthroughs;
    if (!variants || typeof variants !== 'object') return [];
    if (variants.friend_english?.steps?.length) {
      return variants.friend_english.steps;
    }
    const firstPopulated = Object.values(variants).find((v) => v?.steps?.length > 0);
    return firstPopulated?.steps || [];
  }, [activeSession]);

  const safeStepIndex = Math.min(activeStepIndex, Math.max(0, activeSteps.length - 1));
  const activeStep = activeSteps[safeStepIndex] || null;

  function goToStep(nextIndex) {
    const clamped = Math.max(0, Math.min(activeSteps.length - 1, nextIndex));
    setActiveStepIndex(clamped);
    const target = activeSteps[clamped];
    if (target?.page_number) {
      setActivePageNumber(target.page_number);
    }
  }

  const activePage =
    activeSession?.pages?.find((p) => p.page_number === activePageNumber) ||
    activeSession?.pages?.[0] ||
    null;

  return (
    <div className="h-screen flex flex-col bg-slate-50 text-slate-900 overflow-hidden">
      <TopBar
        sessions={sessions}
        activeSession={activeSession}
        onSelectSession={handleSelectSession}
        quota={quota}
        quotaLoading={quotaLoading}
        hasLocalByok={Boolean(getSessionByokKey())}
        localByokHint={getSessionByokHint()}
        onOpenSettings={() => setIsSettingsOpen(true)}
        onNewNotes={handleNewNotesClick}
      />

      {workspaceError && (
        <div
          role="alert"
          className="shrink-0 bg-rose-50 border-b border-rose-200 px-4 py-2 text-xs text-rose-800 flex items-center justify-between gap-3"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="h-3.5 w-3.5 shrink-0" />
            <span>{workspaceError}</span>
          </div>
          <button
            type="button"
            aria-label="Dismiss error"
            onClick={() => setWorkspaceError('')}
            className="rounded p-0.5 hover:bg-rose-100 cursor-pointer"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      <div className="flex-1 min-h-0 flex flex-col lg:flex-row">
        {/* Main 68%: NoteCanvas + toolbar + PageStrip */}
        <main className="flex-1 lg:w-[68%] min-w-0 min-h-0 flex flex-col bg-slate-100/80">
          <div className="h-11 shrink-0 border-b border-slate-200 bg-white/90 px-4 flex items-center justify-between gap-3">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                aria-label="Zoom out"
                disabled={!activePage || zoomPct <= MIN_ZOOM_PCT}
                onClick={() => canvasRef.current?.zoomOut()}
                title="Zoom out"
                className="rounded-md p-1.5 text-slate-600 hover:bg-slate-100 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
              >
                <ZoomOut className="h-4 w-4" />
              </button>
              <span className="w-12 text-center text-xs font-semibold text-slate-700 tabular-nums">
                {zoomPct}%
              </span>
              <button
                type="button"
                aria-label="Zoom in"
                disabled={!activePage || zoomPct >= MAX_ZOOM_PCT}
                onClick={() => canvasRef.current?.zoomIn()}
                title="Zoom in"
                className="rounded-md p-1.5 text-slate-600 hover:bg-slate-100 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
              >
                <ZoomIn className="h-4 w-4" />
              </button>
              <button
                type="button"
                disabled={!activePage || !canResetView}
                onClick={() => canvasRef.current?.resetView()}
                className="ml-1 inline-flex items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-45 cursor-pointer disabled:cursor-not-allowed"
              >
                <RotateCcw className="h-3 w-3" />
                <span>Reset View</span>
              </button>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                aria-pressed={spotlightEnabled}
                disabled={!activeStep}
                onClick={() => setSpotlightEnabled((v) => !v)}
                title={
                  activeStep
                    ? 'Toggle spotlight focus and dependency links'
                    : 'Available once a walkthrough is loaded'
                }
                className={`inline-flex shrink-0 items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed ${
                  spotlightEnabled && activeStep
                    ? 'border-indigo-200 bg-indigo-50 text-indigo-700'
                    : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                }`}
              >
                {spotlightEnabled ? (
                  <Eye className="h-3.5 w-3.5" />
                ) : (
                  <EyeOff className="h-3.5 w-3.5" />
                )}
                <span>Spotlight</span>
              </button>

              <button
                type="button"
                aria-pressed={autoZoom}
                onClick={() => setAutoZoom((v) => !v)}
                title={
                  autoZoom
                    ? 'Auto-Zoom is On: smoothly frames the active step. Click for Full Page.'
                    : 'Full Page view. Click to auto-zoom into each active step.'
                }
                className={`inline-flex shrink-0 items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
                  autoZoom
                    ? 'border-indigo-200 bg-indigo-50 text-indigo-700'
                    : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                }`}
              >
                {autoZoom ? <Focus className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
                <span>{autoZoom ? 'Auto-Zoom: On' : 'Full Page'}</span>
              </button>

              <button
                type="button"
                aria-pressed={circleMode}
                disabled={!activePage}
                onClick={() => {
                  setCircleMode((v) => !v);
                  setSidebarTab('ask');
                }}
                title={
                  activePage
                    ? 'Drag a box around any spot or click a Stage 2 block to ask'
                    : 'Upload notes first to circle a spot'
                }
                className={`inline-flex shrink-0 items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed ${
                  circleMode
                    ? 'border-amber-300 bg-amber-50 text-amber-800'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                <Crosshair className="h-3.5 w-3.5" />
                <span>Circle a Spot</span>
              </button>
            </div>
          </div>

          <div className="flex-1 min-h-0 flex items-center justify-center overflow-hidden">
            {activePage ? (
              <NoteCanvas
                ref={canvasRef}
                page={activePage}
                sessionKey={activeSession?.session_id || ''}
                activeStep={activeStep}
                spotlightEnabled={spotlightEnabled}
                autoZoom={autoZoom}
                circleMode={circleMode}
                selectedRegion={selectedRegion}
                showDebugBlocks={sidebarTab === 'debug'}
                onSelectRegion={handleSelectRegion}
                onCancelCircleMode={() => setCircleMode(false)}
                onZoomChange={setZoomPct}
                onResetNeededChange={setCanResetView}
              />
            ) : (
              <div className="p-4 w-full flex justify-center overflow-auto max-h-full">
                <UploadDropzone
                  maxPagesPerSession={quota?.max_pages_per_session ?? 5}
                  onSessionReady={handleSessionReady}
                  onOpenSettings={() => setIsSettingsOpen(true)}
                />
              </div>
            )}
          </div>

          <PageStrip
            pages={activeSession?.pages || []}
            activePageNumber={activePage?.page_number || 1}
            onSelectPage={setActivePageNumber}
          />
        </main>

        {/* Sidebar 32%: Walkthrough, Circle & Ask, Pipeline Debug */}
        <aside className="lg:w-[32%] lg:min-w-[340px] lg:max-w-[460px] min-h-0 border-t lg:border-t-0 lg:border-l border-slate-200 bg-white flex flex-col">
          <div
            role="tablist"
            aria-label="Tutor sidebar sections"
            className="h-11 shrink-0 border-b border-slate-200 px-2 flex items-center gap-1 bg-slate-50/70"
          >
            {SIDEBAR_TABS.map((tab) => {
              const Icon = tab.icon;
              const active = sidebarTab === tab.id;
              return (
                <button
                  key={tab.id}
                  id={`tab-${tab.id}`}
                  role="tab"
                  type="button"
                  aria-selected={active}
                  aria-controls={`panel-${tab.id}`}
                  onClick={() => setSidebarTab(tab.id)}
                  className={`flex-1 inline-flex items-center justify-center gap-1.5 rounded-md px-2.5 py-1.5 text-xs font-medium transition-colors cursor-pointer ${
                    active
                      ? 'bg-white text-indigo-700 shadow-xs border border-slate-200/80'
                      : 'text-slate-600 hover:text-slate-900 hover:bg-white/60'
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span>{tab.label}</span>
                </button>
              );
            })}
          </div>

          <div
            id={`panel-${sidebarTab}`}
            role="tabpanel"
            aria-labelledby={`tab-${sidebarTab}`}
            className="flex-1 min-h-0 overflow-y-auto p-4"
          >
            {sidebarTab === 'walkthrough' && (
              <div className="space-y-3">
                {activeStep ? (
                  <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-2.5 py-0.5 text-[11px] font-semibold text-indigo-700">
                        Step {activeStep.step_number} of {activeSteps.length}
                      </span>
                      <span className="rounded bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                        Page {activeStep.page_number}
                      </span>
                    </div>

                    <div className="space-y-1">
                      <h2 className="text-sm font-semibold text-slate-900">{activeStep.title}</h2>
                      <p className="text-[11px] font-medium text-indigo-600">
                        {activeStep.spatial_cue}
                      </p>
                    </div>

                    <p className="text-xs text-slate-700 leading-relaxed whitespace-pre-line">
                      {activeStep.explanation}
                    </p>

                    {(activeStep.dependency_refs || []).some(
                      (ref) => ref?.page_number && ref.page_number !== activeStep.page_number,
                    ) && (
                      <div className="flex flex-wrap items-center gap-1.5 pt-1">
                        {(activeStep.dependency_refs || [])
                          .filter(
                            (ref) => ref?.page_number && ref.page_number !== activeStep.page_number,
                          )
                          .map((ref, idx) => (
                            <button
                              key={`${ref.block_id || idx}-${ref.page_number}`}
                              type="button"
                              onClick={() => setActivePageNumber(ref.page_number)}
                              className="inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 text-[11px] font-medium text-amber-900 hover:bg-amber-100 cursor-pointer"
                            >
                              <Link2 className="h-3 w-3 text-amber-600 shrink-0" />
                              <span>{ref.label || `Page ${ref.page_number}`}</span>
                            </button>
                          ))}
                      </div>
                    )}

                    <div className="flex items-center justify-between pt-2 border-t border-slate-100">
                      <button
                        type="button"
                        disabled={safeStepIndex <= 0}
                        onClick={() => goToStep(safeStepIndex - 1)}
                        className="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
                      >
                        <ChevronLeft className="h-3.5 w-3.5" />
                        <span>Previous</span>
                      </button>
                      <button
                        type="button"
                        disabled={safeStepIndex >= activeSteps.length - 1}
                        onClick={() => goToStep(safeStepIndex + 1)}
                        className="inline-flex items-center gap-1 rounded-md bg-indigo-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-40 cursor-pointer disabled:cursor-not-allowed"
                      >
                        <span>Next</span>
                        <ChevronRight className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-1.5">
                    <p className="text-xs font-semibold uppercase tracking-wide text-indigo-600">
                      Walkthrough Panel
                    </p>
                    <h2 className="text-sm font-semibold text-slate-900">
                      Step-by-Step Grounded Explanations
                    </h2>
                    <p className="text-xs text-slate-600 leading-relaxed">
                      Once notes are uploaded, Teaching Beats from Stage 3 &amp; Stage 4 render here
                      with Friend / Prof / Exam Cram tones, KaTeX math, and auto page-flipping.
                    </p>
                  </div>
                )}
              </div>
            )}

            {sidebarTab === 'ask' && (
              <div className="space-y-3">
                {selectedRegion ? (
                  <div className="rounded-xl border border-amber-200 bg-amber-50/40 p-4 space-y-3">
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1.5 rounded-full bg-amber-100 px-2.5 py-0.5 text-[11px] font-semibold text-amber-900">
                        <Crosshair className="h-3 w-3 shrink-0" />
                        <span>
                          {selectedRegion.block?.block_id
                            ? `${selectedRegion.block.block_id} · ${selectedRegion.block.type}`
                            : 'Custom Circled Spot'}
                        </span>
                      </span>
                      <span className="rounded bg-white px-2 py-0.5 text-[11px] font-medium text-slate-600 ring-1 ring-slate-200">
                        Page {selectedRegion.page_number}
                      </span>
                    </div>

                    <div className="rounded-lg border border-amber-200/80 bg-white px-2.5 py-1.5 flex items-center justify-between gap-2 text-[11px]">
                      <span className="text-slate-500 font-medium">Box [ymin, xmin, ymax, xmax]</span>
                      <code className="font-mono font-semibold text-slate-800">
                        [{selectedRegion.box.join(', ')}]
                      </code>
                    </div>

                    {selectedRegion.block?.brief_content && (
                      <p className="text-xs text-slate-700 leading-relaxed line-clamp-3">
                        {selectedRegion.block.brief_content}
                      </p>
                    )}

                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <button
                        type="button"
                        onClick={() => {
                          if (activePage?.page_number === selectedRegion.page_number) {
                            canvasRef.current?.focusOnBoxes([selectedRegion.box], []);
                          } else {
                            setActivePageNumber(selectedRegion.page_number);
                          }
                        }}
                        className="inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2.5 py-1 text-xs font-medium text-indigo-700 hover:bg-indigo-100 cursor-pointer"
                      >
                        <Focus className="h-3.5 w-3.5" />
                        <span>Focus</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => setCircleMode(true)}
                        className="inline-flex items-center gap-1 rounded-md border border-amber-300 bg-white px-2.5 py-1 text-xs font-medium text-amber-800 hover:bg-amber-50 cursor-pointer"
                      >
                        <Crosshair className="h-3.5 w-3.5" />
                        <span>Re-circle</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => setSelectedRegion(null)}
                        className="ml-auto inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-600 hover:bg-slate-50 cursor-pointer"
                      >
                        <X className="h-3.5 w-3.5" />
                        <span>Clear</span>
                      </button>
                    </div>

                    <p className="text-[11px] text-slate-500 border-t border-amber-200/70 pt-2">
                      Ready for Stage 5 high-res crop Q&amp;A (<code>POST /api/sessions/{'{id}'}/ask</code>) in Day 16.
                    </p>
                  </div>
                ) : (
                  <div className="rounded-xl border border-slate-200 bg-amber-50/50 p-4 space-y-1.5">
                    <p className="text-xs font-semibold uppercase tracking-wide text-amber-700">
                      Circle &amp; Ask
                    </p>
                    <h2 className="text-sm font-semibold text-slate-900">
                      Targeted High-Res Region Q&amp;A
                    </h2>
                    <p className="text-xs text-slate-600 leading-relaxed">
                      Toggle <span className="font-medium">Circle a Spot</span> in the toolbar to
                      drag a glowing box around any symbol, equation, or table cell—or{' '}
                      <span className="font-medium">single-click any detected block</span> directly
                      on the page in normal mode.
                    </p>
                  </div>
                )}
              </div>
            )}

            {sidebarTab === 'debug' && (
              <div className="space-y-3">
                <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4 space-y-2">
                  <div className="flex items-center justify-between">
                    <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">
                      Stage 2 Page Block Registry
                    </p>
                    {activePage && (
                      <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-[11px] font-semibold text-emerald-800">
                        Ink {Math.round((activePage.ink_coverage || 0) * 100)}%
                      </span>
                    )}
                  </div>
                  {activePage?.blocks?.length ? (
                    <ul className="space-y-2">
                      {activePage.blocks.map((block) => (
                        <li
                          key={block.block_id}
                          className="rounded-lg border border-slate-200 bg-white p-2.5 text-xs space-y-1"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-mono font-semibold text-indigo-700">
                              {block.block_id}
                            </span>
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                              {block.type} · {block.spatial_anchor}
                            </span>
                          </div>
                          <p className="text-slate-700 line-clamp-2">{block.brief_content}</p>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="text-xs text-slate-500">
                      No page blocks loaded yet. Detected regions (
                      <code className="font-mono text-slate-700">P1_B1</code>, types, ink coverage
                      %) appear here for live pipeline inspection.
                    </p>
                  )}
                </div>
              </div>
            )}
          </div>
        </aside>
      </div>

      <QuotaAndKeyModal
        isOpen={isSettingsOpen}
        onClose={() => setIsSettingsOpen(false)}
        quota={quota}
        onQuotaUpdated={() => loadWorkspaceData(activeSession?.session_id || null)}
      />
    </div>
  );
}
