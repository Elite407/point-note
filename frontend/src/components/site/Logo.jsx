import { Link } from 'react-router-dom';

export default function Logo({ to = '/', compact = false }) {
  return (
    <Link to={to} aria-label="PointNote home" className="inline-flex shrink-0 items-center gap-2">
      <img src="/favicon.svg" alt="" width="32" height="32" className="h-8 w-8" />
      <span
        className={`font-display text-lg font-bold tracking-tight text-ink ${compact ? 'hidden sm:inline' : ''}`}
      >
        PointNote
      </span>
    </Link>
  );
}
