import { useState } from 'react';
import { DEMO_WALKTHROUGHS } from '../../content/demoSession.js';
import MathText from '../MathText.jsx';

const VOICES = [
  { id: 'friend_english', label: 'Friend' },
  { id: 'prof_english', label: 'Prof' },
  { id: 'exam_cram_english', label: 'Exam cram' },
  { id: 'friend_hinglish', label: 'Hinglish' },
];

/** One step of the sample, told four ways. */
export default function ToneSample() {
  const [voice, setVoice] = useState('friend_hinglish');
  const step = DEMO_WALKTHROUGHS[voice][3];
  return (
    <div className="rounded-xl border border-ink/15 bg-white p-6">
      <div role="group" aria-label="Explanation style" className="flex flex-wrap gap-2">
        {VOICES.map((option) => (
          <button
            key={option.id}
            type="button"
            aria-pressed={voice === option.id}
            onClick={() => setVoice(option.id)}
            className={`rounded-full border px-4 py-1.5 text-sm font-semibold cursor-pointer ${
              voice === option.id
                ? 'border-ink bg-ink text-white'
                : 'border-ink/20 text-ink hover:border-ink/60'
            }`}
          >
            {option.label}
          </button>
        ))}
      </div>
      <div aria-live="polite" className="mt-5 min-h-44 sm:min-h-36">
        <p className="font-display text-lg font-bold">{step.title}</p>
        <MathText text={step.explanation} className="mt-2 leading-relaxed text-ink-soft" />
      </div>
    </div>
  );
}
