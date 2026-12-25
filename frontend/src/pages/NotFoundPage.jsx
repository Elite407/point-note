import { Link } from 'react-router-dom';
import { primaryButton } from '../components/site/buttons.js';
import usePageMeta from '../hooks/usePageMeta.js';

export default function NotFoundPage() {
  usePageMeta('Page not found');
  return (
    <div className="graph-paper grid min-h-[60vh] place-items-center px-5 py-20 text-center">
      <div>
        <h1 className="font-display text-4xl font-extrabold tracking-tight">
          Nothing written on this page
        </h1>
        <p className="mt-4 text-ink-soft">The link may be old or mistyped.</p>
        <Link to="/" className={`${primaryButton} mt-8`}>
          Go to the home page
        </Link>
      </div>
    </div>
  );
}
