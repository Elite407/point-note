import { Link } from 'react-router-dom';
import PointingSample from '../components/site/PointingSample.jsx';
import ToneSample from '../components/site/ToneSample.jsx';
import { primaryButton, secondaryButton } from '../components/site/buttons.js';
import { useSite } from '../context/siteContext.js';
import usePageMeta from '../hooks/usePageMeta.js';

const CHECKS = [
  {
    title: 'It reads the whole page',
    body: 'PointNote measures how much of your ink it has covered. Below 85%, it goes back for what it missed, including margin notes.',
  },
  {
    title: 'It only points at real spots',
    body: 'Every highlight has to match a region found on your page. An explanation that refers to anything else is rejected and redone.',
  },
  {
    title: 'It checks its numbers',
    body: 'Numbers in an explanation are compared with what is written in your notes, and mismatches are flagged.',
  },
];

export default function HomePage() {
  usePageMeta('');
  const { config } = useSite();

  return (
    <>
      <section className="graph-paper border-b border-rule">
        <div className="mx-auto grid max-w-6xl items-center gap-12 px-5 py-14 lg:grid-cols-[1fr_1.05fr] lg:py-20">
          <div>
            <h1 className="font-display text-[2.6rem] font-extrabold leading-[1.05] tracking-tight sm:text-6xl">
              Notes explained by <span className="marker">pointing at them</span>
            </h1>
            <p className="mt-6 max-w-lg text-lg leading-relaxed text-ink-soft">
              Upload your handwritten notes, lecture PDF or slides. PointNote goes through them one
              step at a time and shows you exactly where on the page each step comes from.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <Link to="/app" className={primaryButton}>
                Upload your notes
              </Link>
              <Link to="/demo" className={secondaryButton}>
                Try the sample
              </Link>
            </div>
          </div>
          <PointingSample />
        </div>
      </section>

      <section className="mx-auto max-w-6xl px-5 py-20">
        <div className="grid gap-12 lg:grid-cols-2 lg:gap-16">
          <div>
            <h2 className="font-display text-3xl font-bold tracking-tight">
              You remember where you wrote it
            </h2>
            <p className="mt-4 leading-relaxed text-ink-soft">
              In an exam you often recall the spot first: bottom left, under the table, in yellow. A
              chatbot answer throws that away. PointNote keeps your page in front of you, so the
              explanation and the place stay together.
            </p>
          </div>
          <dl className="space-y-7">
            <div>
              <dt className="font-display text-lg font-bold">Walk through it</dt>
              <dd className="mt-1 leading-relaxed text-ink-soft">
                A long method becomes a few short steps. The page zooms to each one and shows which
                earlier part it depends on, even across pages.
              </dd>
            </div>
            <div>
              <dt className="font-display text-lg font-bold">Circle and ask</dt>
              <dd className="mt-1 leading-relaxed text-ink-soft">
                Draw a box around the line you don’t get and ask about it. The answer is about that
                spot, and you can keep asking.
              </dd>
            </div>
            <div>
              <dt className="font-display text-lg font-bold">Hide and recall</dt>
              <dd className="mt-1 leading-relaxed text-ink-soft">
                Blur the highlighted spots and see if you can remember what was there before you
                reveal them.
              </dd>
            </div>
          </dl>
        </div>
      </section>

      <section className="border-y border-rule bg-sheet">
        <div className="mx-auto grid max-w-6xl items-center gap-10 px-5 py-20 lg:grid-cols-2 lg:gap-16">
          <div>
            <h2 className="font-display text-3xl font-bold tracking-tight">
              Same step, in the voice you need
            </h2>
            <p className="mt-4 max-w-md leading-relaxed text-ink-soft">
              Learn it from a friend, write it up like your professor, or cram the rule the night
              before. All of them also come in Hinglish.
            </p>
          </div>
          <ToneSample />
        </div>
      </section>

      <section className="mx-auto max-w-6xl px-5 py-20">
        <h2 className="max-w-xl font-display text-3xl font-bold tracking-tight">
          Checked against your page before you see it
        </h2>
        <div className="mt-10 grid gap-8 md:grid-cols-3">
          {CHECKS.map((check) => (
            <div key={check.title} className="border-t-2 border-ink pt-4">
              <h3 className="font-display text-lg font-bold">{check.title}</h3>
              <p className="mt-2 text-[0.95rem] leading-relaxed text-ink-soft">{check.body}</p>
            </div>
          ))}
        </div>
        <p className="mt-10 max-w-2xl text-sm leading-relaxed text-ink-soft">
          AI can still misread messy handwriting or explain something badly. Compare important steps
          with your notes or textbook.
        </p>
      </section>

      <section className="bg-ink text-white">
        <div className="mx-auto flex max-w-6xl flex-col gap-8 px-5 py-16 md:flex-row md:items-center md:justify-between">
          <div>
            <h2 className="font-display text-3xl font-bold tracking-tight">
              Start with one confusing page
            </h2>
            <p className="mt-3 max-w-lg text-white/75">
              Works with JPG, PNG, WEBP and PDF
              {config.slides_supported ? ', plus PowerPoint' : '. Export slides as PDF first'}. You
              don’t need an account.
            </p>
          </div>
          <Link
            to="/app"
            className="inline-flex shrink-0 items-center justify-center rounded-lg bg-marker px-6 py-3 text-sm font-bold text-ink hover:bg-white focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-white"
          >
            Upload your notes
          </Link>
        </div>
      </section>
    </>
  );
}
