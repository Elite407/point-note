import usePageMeta from '../hooks/usePageMeta.js';

export default function TermsPage() {
  usePageMeta('Terms', 'The basic rules for using PointNote.');
  return (
    <article className="site-prose mx-auto max-w-2xl px-5 py-16">
      <h1 className="font-display text-4xl font-extrabold tracking-tight">Terms</h1>
      <p>Last updated 25 December 2026.</p>

      <h2>What this is</h2>
      <p>
        PointNote is a personal, open-source project. It is free and comes as it is, with no promise
        that it will always be available or correct. Keep your own copy of anything important.
      </p>

      <h2>Check what it tells you</h2>
      <p>
        Explanations are written by AI and can be wrong. Use them to study, not as the final word,
        and follow your school’s rules about AI tools.
      </p>

      <h2>What you upload</h2>
      <ul>
        <li>Your notes stay yours. You allow PointNote to store and process them to run the service.</li>
        <li>Only upload material you have the right to use.</li>
        <li>Don’t upload anything illegal, or other people’s private information.</li>
        <li>Don’t try to break the service, get around its limits, or reach other people’s notes.</li>
      </ul>

      <h2>Your account and key</h2>
      <p>
        Keep your password and Gemini key private. Google may charge you for use of your own key.
        You can delete your account at any time, and accounts that abuse the service may be removed.
      </p>
    </article>
  );
}
