import { useCallback, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import MathText from '../components/MathText.jsx';
import NoteCanvas from '../components/NoteCanvas.jsx';
import PageStrip from '../components/PageStrip.jsx';
import WalkthroughPanel from '../components/WalkthroughPanel.jsx';
import Logo from '../components/site/Logo.jsx';
import { primaryButton } from '../components/site/buttons.js';
import { DEMO_ANSWERS, DEMO_PAGES, DEMO_WALKTHROUGHS, demoBlock } from '../content/demoSession.js';
import usePageMeta from '../hooks/usePageMeta.js';
import { getDependencyPageNumbers } from '../utils/spotlight.js';

const TONES = ['friend', 'prof', 'exam_cram'];

function AskSample({ blockId, onShow, onClose }) {
  const entry = DEMO_ANSWERS[blockId];
  if (!entry) {
    return (
      <p className="text-sm leading-relaxed text-ink-soft">
        Click any part of the page to see a sample question about it.
      </p>
    );
  }
  const see = entry.see ? demoBlock(entry.see) : null;
  return (
    <div data-testid="demo-answer" className="space-y-3">
      <p className="ml-6 rounded-xl bg-pen px-3.5 py-2.5 text-sm text-white">{entry.question}</p>
      <div className="rounded-xl border border-rule bg-white p-3.5">
        <MathText text={entry.answer} className="text-sm leading-relaxed text-ink" />
        {see && (
          <button
            type="button"
            onClick={() => onShow(see)}
            className="mt-3 rounded-full border border-pen/40 px-3 py-1 text-xs font-semibold text-pen hover:bg-sheet cursor-pointer"
          >
            Show me: {see.brief_content}, page {see.page_number}
          </button>
        )}
      </div>
      <button
        type="button"
        onClick={onClose}
        className="text-sm font-semibold text-pen underline cursor-pointer"
      >
        Back to the walkthrough
      </button>
    </div>
  );
}

/** A prepared session on the real canvas and walkthrough panel. Makes no API calls. */
export default function DemoPage() {
  usePageMeta('Demo', 'Step through a sample page of notes. No account or upload needed.');
  const canvasRef = useRef(null);
  const [tone, setTone] = useState('friend');
  const [language, setLanguage] = useState('english');
  const [stepIndex, setStepIndex] = useState(0);
  const [pageNumber, setPageNumber] = useState(1);
  const [recall, setRecall] = useState(false);
  const [revealed, setRevealed] = useState([]);
  const [highlightedRefs, setHighlightedRefs] = useState([]);
  const [region, setRegion] = useState(null);

  const steps = DEMO_WALKTHROUGHS[`${tone}_${language}`];
  const step = steps[stepIndex];
  const page = DEMO_PAGES[pageNumber - 1];
  const dependencyPages = useMemo(() => getDependencyPageNumbers(step), [step]);

  const goToStep = useCallback(
    (index) => {
      setStepIndex(index);
      setRevealed([]);
      setHighlightedRefs([]);
      setPageNumber(steps[index].page_number);
    },
    [steps],
  );

  const showRef = useCallback((ref) => {
    setHighlightedRefs([{ ...ref, label: ref.displayLabel || ref.brief_content || ref.label }]);
    setPageNumber(ref.page_number);
  }, []);

  const returnToStep = useCallback(() => {
    setHighlightedRefs([]);
    setRegion(null);
    setPageNumber(step.page_number);
  }, [step]);

  return (
    <div className="flex min-h-dvh flex-col bg-white text-ink lg:h-dvh lg:overflow-hidden">
      <header className="flex h-16 shrink-0 items-center justify-between gap-4 border-b border-rule px-4">
        <div className="flex min-w-0 items-center gap-4">
          <Logo compact />
          <p className="truncate text-sm text-ink-soft">
            Prepared sample<span className="hidden md:inline">, written by hand rather than AI</span>
          </p>
        </div>
        <Link to="/app" className={`${primaryButton} shrink-0`}>
          Use your notes
        </Link>
      </header>
      <h1 className="sr-only">Sample walkthrough: the dual simplex method</h1>

      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <div className="flex h-[52dvh] shrink-0 flex-col bg-sheet lg:h-auto lg:min-w-0 lg:flex-1 lg:shrink">
          <div className="min-h-0 flex-1 overflow-hidden">
            <NoteCanvas
              ref={canvasRef}
              page={page}
              sessionKey="demo"
              activeStep={step}
              highlightedRefs={highlightedRefs}
              spotlightEnabled
              quickRecallEnabled={recall}
              revealedSpotIndices={revealed}
              autoZoom
              selectedRegion={region}
              onRevealSpot={(index) => setRevealed((prev) => [...new Set([...prev, index])])}
              onSelectRegion={(next) => {
                setHighlightedRefs([]);
                setRegion(next);
              }}
              onReturnToStep={returnToStep}
            />
          </div>
          <PageStrip
            pages={DEMO_PAGES}
            activePageNumber={pageNumber}
            activeStepPageNumber={step.page_number}
            dependencyPageNumbers={dependencyPages}
            onSelectPage={setPageNumber}
          />
        </div>

        <aside
          aria-label="Explanation"
          className="border-t border-rule p-4 lg:w-[400px] lg:shrink-0 lg:overflow-y-auto lg:border-l lg:border-t-0"
        >
          {region ? (
            <AskSample
              blockId={region.block?.block_id}
              onShow={showRef}
              onClose={returnToStep}
            />
          ) : (
            <>
              <WalkthroughPanel
                steps={steps}
                pages={DEMO_PAGES}
                activeStepIndex={stepIndex}
                activePageNumber={pageNumber}
                hasSession
                selectedTone={tone}
                selectedLanguage={language}
                allowedTones={language === 'hinglish' ? ['friend'] : TONES}
                allowedLanguages={tone === 'friend' ? ['english', 'hinglish'] : ['english']}
                lockedHint="Not part of this sample"
                quickRecallEnabled={recall}
                revealedSpotIndices={revealed}
                onSelectTone={setTone}
                onSelectLanguage={setLanguage}
                onToggleQuickRecall={() => {
                  setRecall((on) => !on);
                  setRevealed([]);
                }}
                onGoToStep={goToStep}
                onJumpToPage={setPageNumber}
                onInspectDependencyRef={showRef}
                onReturnToStep={returnToStep}
              />
              <p className="mt-4 text-sm text-ink-soft">
                Click any part of the page to see a sample question about it.
              </p>
            </>
          )}
        </aside>
      </div>
    </div>
  );
}
