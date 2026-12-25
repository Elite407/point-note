import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  Bug,
  Crosshair,
  Eye,
  EyeOff,
  Focus,
  Footprints,
  Maximize2,
  MessageCircleQuestion,
  RotateCcw,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  askCircleQuestion,
  ensureAuthSession,
  fetchHealth,
  fetchQuota,
  generateWalkthrough,
  getSession,
  getSessionByokHint,
  getSessionByokKey,
  getSessionTrace,
  listSessions,
} from '../api/client.js';
import AskPanel from '../components/AskPanel.jsx';
import NoteCanvas, { MAX_ZOOM_SCALE, MIN_ZOOM_SCALE } from '../components/NoteCanvas.jsx';
import PageStrip from '../components/PageStrip.jsx';
import PipelineInspector from '../components/PipelineInspector.jsx';
import QuotaAndKeyModal from '../components/QuotaAndKeyModal.jsx';
import TopBar from '../components/TopBar.jsx';
import UploadDropzone from '../components/UploadDropzone.jsx';
import WalkthroughPanel from '../components/WalkthroughPanel.jsx';
import { useSite } from '../context/siteContext.js';
import usePageMeta from '../hooks/usePageMeta.js';
import { formatCrossPageLabel, getDependencyPageNumbers } from '../utils/spotlight.js';

const SIDEBAR_TABS = [
  { id: 'walkthrough', label: 'Walkthrough', icon: Footprints },
  { id: 'ask', label: 'Ask', icon: MessageCircleQuestion },
  { id: 'debug', label: 'Details', icon: Bug },
];

const MIN_ZOOM_PCT = Math.round(MIN_ZOOM_SCALE * 100);
const MAX_ZOOM_PCT = Math.round(MAX_ZOOM_SCALE * 100);

export default function WorkspacePage() {
  const { sessionId: urlSessionId = '' } = useParams();
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const { config, user, loadUser } = useSite();
  const [sessions, setSessions] = useState([]);
  const [activeSession, setActiveSession] = useState(null);
  const [activePageNumber, setActivePageNumber] = useState(1);
  const [sidebarTab, setSidebarTab] = useState('walkthrough');

  const [quota, setQuota] = useState(null);
  const [quotaLoading, setQuotaLoading] = useState(true);
  const [asyncJobsSupported, setAsyncJobsSupported] = useState(true);
  const [pipelineTrace, setPipelineTrace] = useState(null);
  const [walkthroughLoading, setWalkthroughLoading] = useState(false);
  const [walkthroughError, setWalkthroughError] = useState(null);
  const [workspaceError, setWorkspaceError] = useState('');
  const [isSettingsOpen, setIsSettingsOpen] = useState(searchParams.get('settings') === 'key');

  // Canvas view state driven by NoteCanvas (Day 10 pan/zoom, Days 11-14 overlays)
  const canvasRef = useRef(null);
  const [zoomPct, setZoomPct] = useState(100);
  const [canResetView, setCanResetView] = useState(false);
  const [spotlightEnabled, setSpotlightEnabled] = useState(true);
  const [quickRecallEnabled, setQuickRecallEnabled] = useState(false);
  const [revealedSpotsState, setRevealedSpotsState] = useState({ stepKey: '', indices: [] });
  const [activeStepIndex, setActiveStepIndex] = useState(0);
  const [selectedTone, setSelectedTone] = useState('friend');
  const [selectedLanguage, setSelectedLanguage] = useState('english');
  const [inspectorOverlay, setInspectorOverlay] = useState(false);
  const [autoZoom, setAutoZoom] = useState(true);
  const [circleMode, setCircleMode] = useState(false);
  const [selectedRegion, setSelectedRegion] = useState(null);
  const [highlightedRefs, setHighlightedRefs] = useState([]);
  const [askMessages, setAskMessages] = useState([]);
  const [pendingAskQuestion, setPendingAskQuestion] = useState('');
  const [lastAskQuestion, setLastAskQuestion] = useState('');
  const [askLoading, setAskLoading] = useState(false);
  const [askError, setAskError] = useState(null);

  usePageMeta(activeSession?.title || 'Your notes');

  const openSessionIdRef = useRef('');
  const loadAbortRef = useRef(null);
  const selectAbortRef = useRef(null);
  const traceAbortRef = useRef(null);
  const walkthroughAbortRef = useRef(null);
  const askAbortRef = useRef(null);

  const resetAskState = useCallback(() => {
    askAbortRef.current?.abort();
    setAskMessages([]);
    setPendingAskQuestion('');
    setLastAskQuestion('');
    setAskLoading(false);
    setAskError(null);
    setHighlightedRefs([]);
  }, []);

  const loadSessionTrace = useCallback(async (sessionId) => {
    traceAbortRef.current?.abort();
    if (!sessionId) {
      setPipelineTrace(null);
      return;
    }
    const controller = new AbortController();
    traceAbortRef.current = controller;
    try {
      const trace = await getSessionTrace(sessionId, { signal: controller.signal });
      if (!controller.signal.aborted) {
        setPipelineTrace(trace);
      }
    } catch (err) {
      if (err?.name !== 'AbortError' && !controller.signal.aborted) {
        setPipelineTrace(null);
      }
    }
  }, []);

  const loadWorkspaceData = useCallback(async (sessionId = null) => {
    loadAbortRef.current?.abort();
    const controller = new AbortController();
    loadAbortRef.current = controller;

    setQuotaLoading(true);
    try {
      await ensureAuthSession({ signal: controller.signal });
      const [healthRes, quotaRes, sessionsRes] = await Promise.allSettled([
        fetchHealth({ signal: controller.signal }),
        fetchQuota(sessionId, { signal: controller.signal }),
        listSessions({ signal: controller.signal }),
      ]);
      if (controller.signal.aborted) return;

      if (healthRes.status === 'fulfilled' && healthRes.value) {
        setAsyncJobsSupported(healthRes.value.async_jobs_supported !== 'no');
      }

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
    loadUser().catch(() => {
      // The header keeps its signed-out links; uploads report their own errors.
    });
    if (!urlSessionId) loadWorkspaceData(null);
    return () => {
      openSessionIdRef.current = '';
      loadAbortRef.current?.abort();
      selectAbortRef.current?.abort();
      traceAbortRef.current?.abort();
      walkthroughAbortRef.current?.abort();
      askAbortRef.current?.abort();
    };
    // Runs once: later loads are started by the handlers below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleGenerateWalkthrough = useCallback(
    async (tone = selectedTone, language = selectedLanguage, targetSession = activeSession) => {
      if (!targetSession?.session_id) return;
      walkthroughAbortRef.current?.abort();
      const controller = new AbortController();
      walkthroughAbortRef.current = controller;

      const targetSessionId = targetSession.session_id;
      setWalkthroughLoading(true);
      setWalkthroughError(null);
      try {
        const variant = await generateWalkthrough(targetSessionId, tone, language, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;

        const variantKey = `${variant?.tone || tone}_${variant?.language || language}`;
        setActiveSession((curr) => {
          if (!curr || curr.session_id !== targetSessionId) return curr;
          return {
            ...curr,
            walkthroughs: {
              ...(curr.walkthroughs || {}),
              [variantKey]: variant,
            },
          };
        });
        setActiveStepIndex(0);
        setRevealedSpotsState({ stepKey: '', indices: [] });
        const firstPage = variant?.steps?.[0]?.page_number;
        if (firstPage) {
          setActivePageNumber(firstPage);
        }
        void loadWorkspaceData(targetSessionId);
        void loadSessionTrace(targetSessionId);
      } catch (err) {
        if (err?.name !== 'AbortError' && !controller.signal.aborted) {
          setWalkthroughError({
            message: err?.message || 'Failed to generate walkthrough.',
            status: err?.status ?? 500,
            retryAfter: err?.retryAfter ?? null,
          });
        }
      } finally {
        if (!controller.signal.aborted) {
          setWalkthroughLoading(false);
        }
      }
    },
    [selectedTone, selectedLanguage, activeSession, loadWorkspaceData, loadSessionTrace],
  );

  async function openSession(sessionId) {
    openSessionIdRef.current = sessionId;
    selectAbortRef.current?.abort();
    walkthroughAbortRef.current?.abort();
    const controller = new AbortController();
    selectAbortRef.current = controller;

    setWorkspaceError('');
    setWalkthroughLoading(false);
    setWalkthroughError(null);
    try {
      await ensureAuthSession({ signal: controller.signal });
      const loaded = await getSession(sessionId, { signal: controller.signal });
      if (controller.signal.aborted) return;
      setActiveSession(loaded);
      setActivePageNumber(loaded.pages?.[0]?.page_number || 1);
      setActiveStepIndex(0);
      setRevealedSpotsState({ stepKey: '', indices: [] });
      setSelectedTone('friend');
      setSelectedLanguage('english');
      setSelectedRegion(null);
      setCircleMode(false);
      resetAskState();
      await Promise.all([loadWorkspaceData(sessionId), loadSessionTrace(sessionId)]);
    } catch (err) {
      if (err?.name !== 'AbortError') {
        openSessionIdRef.current = '';
        setActiveSession(null);
        setWorkspaceError(
          err?.status === 404 || err?.status === 403
            ? 'These notes could not be found. They may have been deleted, or belong to another account.'
            : err?.message || 'Those notes could not be opened. Please try again.',
        );
        navigate('/app', { replace: true });
        void loadWorkspaceData(null);
      }
    }
  }

  function closeSession() {
    openSessionIdRef.current = '';
    selectAbortRef.current?.abort();
    walkthroughAbortRef.current?.abort();
    traceAbortRef.current?.abort();
    setActiveSession(null);
    setPipelineTrace(null);
    setActivePageNumber(1);
    setActiveStepIndex(0);
    setRevealedSpotsState({ stepKey: '', indices: [] });
    setSelectedTone('friend');
    setSelectedLanguage('english');
    setWalkthroughLoading(false);
    setWalkthroughError(null);
    setSelectedRegion(null);
    setCircleMode(false);
    resetAskState();
    setZoomPct(100);
    setCanResetView(false);
    setWorkspaceError('');
    void loadWorkspaceData(null);
  }

  // The address bar decides which session is open, so links, refresh and Back all work.
  useEffect(() => {
    if (urlSessionId === openSessionIdRef.current) return;
    if (urlSessionId) void openSession(urlSessionId);
    else closeSession();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlSessionId]);

  async function handleSessionReady(createdSession) {
    if (!createdSession) return;
    walkthroughAbortRef.current?.abort();
    openSessionIdRef.current = createdSession.session_id;
    navigate(`/app/${createdSession.session_id}`);
    setActiveSession(createdSession);
    setActivePageNumber(createdSession.pages?.[0]?.page_number || 1);
    setActiveStepIndex(0);
    setRevealedSpotsState({ stepKey: '', indices: [] });
    setSelectedTone('friend');
    setSelectedLanguage('english');
    setWalkthroughError(null);
    setSelectedRegion(null);
    setCircleMode(false);
    resetAskState();
    setSidebarTab('walkthrough');
    setZoomPct(100);
    setWorkspaceError('');
    void loadWorkspaceData(createdSession.session_id);
    void loadSessionTrace(createdSession.session_id);
    if (!createdSession.walkthroughs?.friend_english?.steps?.length) {
      void handleGenerateWalkthrough('friend', 'english', createdSession);
    }
  }

  const handleSelectRegion = useCallback(
    (region) => {
      setSelectedRegion((prev) => {
        const sameRegion =
          prev &&
          region &&
          prev.page_number === region.page_number &&
          prev.box.join(',') === region.box.join(',');
        if (!sameRegion) {
          resetAskState();
        }
        return region;
      });
      setCircleMode(false);
      setSidebarTab('ask');
    },
    [resetAskState],
  );

  const handleAskQuestion = useCallback(
    async (questionText) => {
      const trimmed = (questionText || '').trim();
      if (!trimmed || !activeSession?.session_id || !selectedRegion) return;

      askAbortRef.current?.abort();
      const controller = new AbortController();
      askAbortRef.current = controller;

      const targetSessionId = activeSession.session_id;
      const historyPayload = askMessages.slice(-12).map((m) => ({
        role: m.role,
        content: m.content,
      }));

      setPendingAskQuestion(trimmed);
      setLastAskQuestion(trimmed);
      setAskLoading(true);
      setAskError(null);

      try {
        const res = await askCircleQuestion(
          targetSessionId,
          {
            page_number: selectedRegion.page_number,
            selected_box: selectedRegion.box,
            question: trimmed,
            tone: selectedTone,
            language: selectedLanguage,
            conversation_history: historyPayload,
          },
          { signal: controller.signal },
        );
        if (controller.signal.aborted) return;

        setAskMessages((prev) => [
          ...prev,
          { role: 'user', content: trimmed },
          {
            role: 'assistant',
            content: res.answer,
            spatial_cue: res.spatial_cue,
            reference_block_ids: res.reference_block_ids || [],
            highlight_boxes: res.highlight_boxes || [],
          },
        ]);
        setPendingAskQuestion('');
        if (res.highlight_boxes?.length) {
          setHighlightedRefs([res.highlight_boxes[0]]);
          setActivePageNumber(res.highlight_boxes[0].page_number);
        }
        void loadWorkspaceData(targetSessionId);
        void loadSessionTrace(targetSessionId);
      } catch (err) {
        if (err?.name !== 'AbortError' && !controller.signal.aborted) {
          setPendingAskQuestion('');
          setAskError({
            message: err?.message || 'Unable to answer question for this region.',
            status: err?.status ?? 500,
            retryAfter: err?.retryAfter ?? null,
          });
        }
      } finally {
        if (!controller.signal.aborted) {
          setAskLoading(false);
        }
      }
    },
    [
      activeSession,
      selectedRegion,
      askMessages,
      selectedTone,
      selectedLanguage,
      loadWorkspaceData,
      loadSessionTrace,
    ],
  );

  const handleHighlightRef = useCallback((ref) => {
    if (!ref?.box) return;
    setHighlightedRefs([ref]);
    setActivePageNumber(ref.page_number);
  }, []);

  const activeSteps = useMemo(() => {
    const variants = activeSession?.walkthroughs;
    if (!variants || typeof variants !== 'object') return [];
    const preferredKey = `${selectedTone}_${selectedLanguage}`;
    return variants[preferredKey]?.steps || [];
  }, [activeSession, selectedTone, selectedLanguage]);

  const safeStepIndex = Math.min(activeStepIndex, Math.max(0, activeSteps.length - 1));
  const activeStep = activeSteps[safeStepIndex] || null;
  const activeStepKey = activeStep
    ? `${activeSession?.session_id || ''}::${selectedTone}::${selectedLanguage}::${activeStep.step_number}::${activeStep.page_number}`
    : '';
  const revealedSpotIndices = useMemo(
    () => (revealedSpotsState.stepKey === activeStepKey ? revealedSpotsState.indices : []),
    [revealedSpotsState, activeStepKey],
  );

  const handleToggleQuickRecall = useCallback(() => {
    setQuickRecallEnabled((prev) => !prev);
    setRevealedSpotsState({ stepKey: '', indices: [] });
  }, []);

  const handleRevealSpot = useCallback(
    (spotIndex) => {
      if (!activeStepKey || typeof spotIndex !== 'number') return;
      setRevealedSpotsState((curr) => {
        const base = curr.stepKey === activeStepKey ? curr.indices : [];
        if (base.includes(spotIndex)) return curr;
        return { stepKey: activeStepKey, indices: [...base, spotIndex] };
      });
    },
    [activeStepKey],
  );

  const goToStep = useCallback(
    (nextIndex) => {
      const clamped = Math.max(0, Math.min(activeSteps.length - 1, nextIndex));
      setActiveStepIndex(clamped);
      setRevealedSpotsState({ stepKey: '', indices: [] });
      setHighlightedRefs([]);
      const target = activeSteps[clamped];
      if (target?.page_number) {
        setActivePageNumber(target.page_number);
      }
    },
    [activeSteps],
  );

  const activePage =
    activeSession?.pages?.find((p) => p.page_number === activePageNumber) ||
    activeSession?.pages?.[0] ||
    null;

  const dependencyPageNumbers = useMemo(
    () => getDependencyPageNumbers(activeStep),
    [activeStep],
  );

  const handleInspectDependencyRef = useCallback(
    (ref) => {
      if (!ref?.box || !ref?.page_number) return;
      const label = ref.displayLabel || formatCrossPageLabel(ref, activeSession?.pages || []);
      setHighlightedRefs([{ ...ref, label }]);
      setActivePageNumber(ref.page_number);
    },
    [activeSession],
  );

  const handleReturnToStep = useCallback(() => {
    setHighlightedRefs([]);
    if (activeStep?.page_number) {
      setActivePageNumber(activeStep.page_number);
    }
  }, [activeStep]);

  const displayedAskMessages = pendingAskQuestion
    ? [...askMessages, { role: 'user', content: pendingAskQuestion }]
    : askMessages;

  return (
    <div className="h-dvh flex flex-col bg-slate-50 text-slate-900 overflow-hidden">
      <TopBar
        sessions={sessions}
        activeSession={activeSession}
        onSelectSession={(id) => id && navigate(`/app/${id}`)}
        accountsAvailable={config.accounts_available}
        signedIn={Boolean(user && !user.is_guest)}
        quota={quota}
        quotaLoading={quotaLoading}
        hasLocalByok={Boolean(getSessionByokKey())}
        localByokHint={getSessionByokHint()}
        onOpenSettings={() => setIsSettingsOpen(true)}
        onNewNotes={() => navigate('/app')}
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
        <main
          className={`lg:flex-1 lg:h-auto lg:w-[68%] min-w-0 min-h-0 flex flex-col bg-slate-100/80 ${
            activeSession ? 'h-[50dvh] shrink-0 lg:shrink' : 'flex-1'
          }`}
        >
          <div
            className={`h-11 shrink-0 border-b border-slate-200 bg-white/90 px-3 sm:px-4 items-center justify-between gap-2 ${
              activeSession ? 'flex' : 'hidden lg:flex'
            }`}
          >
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
              <span className="hidden sm:inline w-12 text-center text-xs font-semibold text-slate-700 tabular-nums">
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
                aria-label="Reset view"
                className="ml-1 inline-flex items-center gap-1 rounded-md border border-slate-200 px-2 py-1 text-[11px] font-medium text-slate-600 hover:bg-slate-50 disabled:opacity-45 cursor-pointer disabled:cursor-not-allowed"
              >
                <RotateCcw className="h-3 w-3" />
                <span className="hidden sm:inline">Reset view</span>
              </button>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                aria-pressed={spotlightEnabled}
                aria-label="Spotlight"
                disabled={!activeStep}
                onClick={() => setSpotlightEnabled((v) => !v)}
                title={
                  activeStep
                    ? 'Highlight the current step'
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
                <span className="hidden sm:inline">Spotlight</span>
              </button>

              <button
                type="button"
                aria-pressed={autoZoom}
                aria-label="Auto zoom"
                onClick={() => setAutoZoom((v) => !v)}
                title={
                  autoZoom
                    ? 'Zooms to each step. Click to show the full page.'
                    : 'Showing the full page. Click to zoom to each step.'
                }
                className={`inline-flex shrink-0 items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
                  autoZoom
                    ? 'border-indigo-200 bg-indigo-50 text-indigo-700'
                    : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                }`}
              >
                {autoZoom ? <Focus className="h-3.5 w-3.5" /> : <Maximize2 className="h-3.5 w-3.5" />}
                <span className="hidden sm:inline">Auto zoom</span>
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
                    ? 'Draw a box around a spot to ask about it'
                    : 'Upload notes first to circle a spot'
                }
                className={`inline-flex shrink-0 items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer disabled:opacity-45 disabled:cursor-not-allowed ${
                  circleMode
                    ? 'border-amber-300 bg-amber-50 text-amber-800'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                <Crosshair className="h-3.5 w-3.5" />
                <span>Circle</span>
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
                highlightedRefs={highlightedRefs}
                spotlightEnabled={spotlightEnabled}
                quickRecallEnabled={quickRecallEnabled}
                revealedSpotIndices={revealedSpotIndices}
                autoZoom={autoZoom}
                circleMode={circleMode}
                selectedRegion={selectedRegion}
                showDebugBlocks={inspectorOverlay || sidebarTab === 'debug'}
                onRevealSpot={handleRevealSpot}
                onSelectRegion={handleSelectRegion}
                onCancelCircleMode={() => setCircleMode(false)}
                onReturnToStep={handleReturnToStep}
                onZoomChange={setZoomPct}
                onResetNeededChange={setCanResetView}
              />
            ) : (
              <div className="p-4 w-full flex justify-center overflow-auto max-h-full">
                <UploadDropzone
                  maxPagesPerSession={quota?.max_pages_per_session ?? 5}
                  hasKey={Boolean(getSessionByokKey() || quota?.saved_byok_hint)}
                  asyncJobsSupported={asyncJobsSupported}
                  onSessionReady={handleSessionReady}
                  onOpenSettings={() => setIsSettingsOpen(true)}
                />
              </div>
            )}
          </div>

          <PageStrip
            pages={activeSession?.pages || []}
            activePageNumber={activePage?.page_number || 1}
            activeStepPageNumber={activeStep?.page_number ?? null}
            dependencyPageNumbers={dependencyPageNumbers}
            onSelectPage={setActivePageNumber}
          />
        </main>

        {/* Sidebar 32%: Walkthrough, Circle & Ask, Pipeline Debug */}
        <aside
          className={`flex-1 lg:flex-none lg:w-[32%] lg:min-w-[340px] lg:max-w-[460px] min-h-0 border-t lg:border-t-0 lg:border-l border-slate-200 bg-white flex-col ${
            activeSession ? 'flex' : 'hidden lg:flex'
          }`}
        >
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
              <WalkthroughPanel
                steps={activeSteps}
                pages={activeSession?.pages || []}
                activeStepIndex={safeStepIndex}
                activePage={activePage}
                activePageNumber={activePage?.page_number || 1}
                hasSession={Boolean(activeSession)}
                loading={walkthroughLoading}
                errorInfo={walkthroughError}
                selectedTone={selectedTone}
                selectedLanguage={selectedLanguage}
                allowedTones={quota?.allowed_tones || ['friend']}
                allowedLanguages={quota?.allowed_languages || ['english']}
                spotlightEnabled={spotlightEnabled}
                quickRecallEnabled={quickRecallEnabled}
                revealedSpotIndices={revealedSpotIndices}
                shortcutsDisabled={isSettingsOpen}
                onSelectTone={(tone) => {
                  setSelectedTone(tone);
                  setActiveStepIndex(0);
                  setRevealedSpotsState({ stepKey: '', indices: [] });
                  setHighlightedRefs([]);
                  setWalkthroughError(null);
                }}
                onSelectLanguage={(lang) => {
                  setSelectedLanguage(lang);
                  setActiveStepIndex(0);
                  setRevealedSpotsState({ stepKey: '', indices: [] });
                  setHighlightedRefs([]);
                  setWalkthroughError(null);
                }}
                onToggleQuickRecall={handleToggleQuickRecall}
                onGoToStep={goToStep}
                onJumpToPage={setActivePageNumber}
                onInspectDependencyRef={handleInspectDependencyRef}
                onReturnToStep={handleReturnToStep}
                onGenerateWalkthrough={handleGenerateWalkthrough}
                onOpenSettings={() => setIsSettingsOpen(true)}
                onOpenInspector={() => setSidebarTab('debug')}
              />
            )}

            {sidebarTab === 'ask' && (
              <AskPanel
                selectedRegion={selectedRegion}
                messages={displayedAskMessages}
                loading={askLoading}
                errorInfo={askError}
                activeHighlightRef={highlightedRefs[0] || null}
                selectedTone={selectedTone}
                selectedLanguage={selectedLanguage}
                onAskQuestion={handleAskQuestion}
                onRetryLast={lastAskQuestion ? () => handleAskQuestion(lastAskQuestion) : null}
                onClearThread={resetAskState}
                onHighlightRef={handleHighlightRef}
                onClearHighlight={() => setHighlightedRefs([])}
                onFocusRegion={() => {
                  if (!selectedRegion) return;
                  if (activePage?.page_number === selectedRegion.page_number) {
                    canvasRef.current?.focusOnBoxes([selectedRegion.box], []);
                  } else {
                    setActivePageNumber(selectedRegion.page_number);
                  }
                }}
                onStartRecircle={() => setCircleMode(true)}
                onClearRegion={() => {
                  setSelectedRegion(null);
                  resetAskState();
                }}
                onOpenSettings={() => setIsSettingsOpen(true)}
              />
            )}

            {sidebarTab === 'debug' && (
              <PipelineInspector
                page={activePage}
                trace={pipelineTrace}
                overlayPinned={inspectorOverlay}
                onToggleOverlay={() => setInspectorOverlay((v) => !v)}
                onInspectBlock={(block) => {
                  if (block?.box) {
                    canvasRef.current?.focusOnBoxes([block.box], []);
                  }
                }}
              />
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
