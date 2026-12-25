import usePageMeta from '../hooks/usePageMeta.js';

export default function PrivacyPage() {
  usePageMeta('Privacy', 'What PointNote stores, who processes it, and how to delete it.');
  return (
    <article className="site-prose mx-auto max-w-2xl px-5 py-16">
      <h1 className="font-display text-4xl font-extrabold tracking-tight">Privacy</h1>
      <p>Last updated 25 December 2026.</p>

      <h2>What is stored</h2>
      <ul>
        <li>The pages you upload, as images, and the walkthroughs made from them.</li>
        <li>How many credits each request used.</li>
        <li>If you make an account: your email, your name if you give one, and a scrambled (hashed) version of your password.</li>
        <li>If you choose to save a Gemini key: the key, encrypted. Otherwise it stays in your browser tab.</li>
        <li>One cookie that keeps you signed in, or remembers you as a guest. There are no advertising or analytics cookies.</li>
      </ul>

      <h2>Who else handles it</h2>
      <ul>
        <li>Google Gemini receives your pages and questions to read and explain them. When they are sent on Google’s free tier, Google may use them to improve its products, so don’t upload anything private or confidential. If you use your own key, that happens under your own agreement with Google.</li>
        <li>Vercel hosts this site, and Neon hosts its database.</li>
        <li>Google also handles sign-in if you choose “Sign in with Google”.</li>
      </ul>
      <p>Your notes are not sold or shown to other users.</p>

      <h2>Deleting your data</h2>
      <p>
        Deleting a study session removes its pages and walkthroughs. Deleting your account removes
        the account, every session in it, its credit history and any saved key. A text-only copy of
        what was read from a page can stay in a temporary cache for up to 24 hours.
      </p>
      <p>
        Guest notes belong to the browser you used. If you clear its cookies, you can no longer
        reach them, so make an account if you want to keep them.
      </p>

      <h2>Questions</h2>
      <p>
        Open an issue on{' '}
        <a
          href="https://github.com/Elite407/point-note/issues"
          className="font-semibold text-pen underline"
        >
          GitHub
        </a>
        . Issues are public, so leave out anything personal.
      </p>
    </article>
  );
}
