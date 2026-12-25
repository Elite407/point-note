import { useState } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { DEMO_PAGES, DEMO_WALKTHROUGHS } from '../../content/demoSession.js';
import MathText from '../MathText.jsx';

const STEPS = DEMO_WALKTHROUGHS.friend_english;

/** The landing page's working sample: step through and watch the marker move on the notes. */
export default function PointingSample() {
  const [index, setIndex] = useState(2);
  const step = STEPS[index];
  const page = DEMO_PAGES[step.page_number - 1];
  const [ymin, xmin, ymax, xmax] = step.primary_boxes[0];
  const arrowClass =
    'grid h-10 w-10 place-items-center rounded-full border border-ink/20 bg-white text-ink hover:border-ink/60 disabled:opacity-35 cursor-pointer disabled:cursor-not-allowed';

  return (
    <figure className="overflow-hidden rounded-xl border border-ink/15 bg-white shadow-[0_18px_40px_-24px_rgba(24,33,63,0.5)]">
      <div className="relative aspect-[1000/900] overflow-hidden border-b border-rule">
        <img
          key={page.page_number}
          src={page.display_url}
          alt={`Sample notes on the dual simplex method, page ${page.page_number}`}
          width="1000"
          height="1300"
          className="absolute inset-x-0 top-0 w-full"
        />
        <div className="absolute inset-x-0 top-0 aspect-[1000/1300]">
          <div
            aria-hidden="true"
            className="absolute rounded-md border-[3px] border-pen bg-marker/35 mix-blend-multiply transition-all duration-500 ease-out motion-reduce:transition-none"
            style={{
              top: `${ymin / 10}%`,
              left: `${xmin / 10}%`,
              width: `${(xmax - xmin) / 10}%`,
              height: `${(ymax - ymin) / 10}%`,
            }}
          />
        </div>
      </div>
      <figcaption className="flex items-start gap-4 p-5">
        <div aria-live="polite" className="min-h-[9.5rem] flex-1 sm:min-h-[8rem]">
          <p className="font-hand text-base text-redpen">{step.spatial_cue}</p>
          <p className="mt-0.5 font-display text-lg font-bold">{step.title}</p>
          <MathText
            text={step.explanation}
            className="mt-1.5 text-sm leading-relaxed text-ink-soft"
          />
        </div>
        <div className="flex flex-col items-center gap-2">
          <button
            type="button"
            aria-label="Next step"
            disabled={index === STEPS.length - 1}
            onClick={() => setIndex(index + 1)}
            className={arrowClass}
          >
            <ChevronRight className="h-5 w-5" />
          </button>
          <button
            type="button"
            aria-label="Previous step"
            disabled={index === 0}
            onClick={() => setIndex(index - 1)}
            className={arrowClass}
          >
            <ChevronLeft className="h-5 w-5" />
          </button>
          <span className="text-xs tabular-nums text-ink-soft">
            {index + 1} of {STEPS.length}
          </span>
        </div>
      </figcaption>
    </figure>
  );
}
