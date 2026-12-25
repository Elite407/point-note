import { Check } from 'lucide-react';
import { Link } from 'react-router-dom';
import { primaryButton, secondaryButton } from '../components/site/buttons.js';
import { useSite } from '../context/siteContext.js';
import usePageMeta from '../hooks/usePageMeta.js';

function Plan({ name, price, summary, features, action }) {
  return (
    <section className="flex flex-col rounded-xl border border-ink/15 bg-white p-7">
      <h2 className="font-display text-2xl font-bold">{name}</h2>
      <p className="mt-1 text-ink-soft">{price}</p>
      <p className="mt-4 leading-relaxed">{summary}</p>
      <ul className="mt-6 flex-1 space-y-3 text-[0.95rem]">
        {features.map((feature) => (
          <li key={feature} className="flex gap-3">
            <Check aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 text-pen" />
            <span>{feature}</span>
          </li>
        ))}
      </ul>
      <div className="mt-8">{action}</div>
    </section>
  );
}

export default function PlansPage() {
  usePageMeta('Plans', 'What you can do for free on PointNote, and with your own Gemini key.');
  const { config } = useSite();
  const { free_plan: free } = config;

  return (
    <div className="graph-paper">
      <div className="mx-auto max-w-5xl px-5 py-16">
        <h1 className="font-display text-4xl font-extrabold tracking-tight sm:text-5xl">
          Free, two ways
        </h1>
        <p className="mt-4 max-w-2xl text-lg leading-relaxed text-ink-soft">
          Use the credits included with PointNote, or bring your own Google Gemini key and skip the
          limits. There is nothing to buy here.
        </p>
        {config.loaded && !config.platform_ai_available && (
          <p
            role="status"
            className="mt-6 max-w-2xl rounded-lg border border-amber-400 bg-amber-50 p-4 text-sm text-amber-950"
          >
            Included credits are not switched on right now. To use PointNote with your own notes
            today, add your own Gemini key. The{' '}
            <Link to="/demo" className="font-semibold underline">
              sample
            </Link>{' '}
            works without one.
          </p>
        )}
        <div className="mt-10 grid gap-6 md:grid-cols-2">
          <Plan
            name="Included credits"
            price="Free"
            summary="For a few pages at a time."
            features={[
              `${free.daily_credits} credits a day, ${free.weekly_credits} a week`,
              `Up to ${free.max_pages} pages per upload`,
              'Friend style, in English',
              'Circle and ask, hide and recall',
            ]}
            action={
              <Link to="/app" className={secondaryButton}>
                Upload your notes
              </Link>
            }
          />
          <Plan
            name="Your own Gemini key"
            price="Free here; Google may charge for usage"
            summary="For whole lectures and every style."
            features={[
              'No PointNote credit limits',
              `Up to ${config.byok_max_pages} pages per upload`,
              'Friend, Prof and Exam cram styles',
              'English and Hinglish',
            ]}
            action={
              <Link to="/app?settings=key" className={primaryButton}>
                Add your key
              </Link>
            }
          />
        </div>
        <div className="site-prose mt-14 max-w-2xl">
          <h2>What is a credit?</h2>
          <p>
            Credits measure how much AI work a request takes. Reading a page costs about 10, a
            new walkthrough about 10 per page, and a question about 4. Busy pages and longer
            answers can cost more. Opening
            something you already made costs nothing.
          </p>
          <h2>How do I get a Gemini key?</h2>
          <p>
            Create one in{' '}
            <a
              href="https://aistudio.google.com/apikey"
              target="_blank"
              rel="noreferrer"
              className="font-semibold text-pen underline"
            >
              Google AI Studio
            </a>
            , then paste it into Settings. By default it stays in this browser tab and is forgotten
            when you close it. You can choose to save it encrypted instead.
          </p>
        </div>
      </div>
    </div>
  );
}
