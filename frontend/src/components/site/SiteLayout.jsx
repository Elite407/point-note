import { Link, Outlet } from 'react-router-dom';
import Logo from './Logo.jsx';
import SiteHeader from './SiteHeader.jsx';

const FOOTER_LINKS = [
  { to: '/demo', label: 'Demo' },
  { to: '/plans', label: 'Plans' },
  { to: '/privacy', label: 'Privacy' },
  { to: '/terms', label: 'Terms' },
];

export default function SiteLayout() {
  return (
    <div className="flex min-h-screen flex-col bg-white text-ink">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:bg-white focus:p-3"
      >
        Skip to content
      </a>
      <SiteHeader />
      <main id="main" className="flex-1">
        <Outlet />
      </main>
      <footer className="border-t border-rule">
        <div className="mx-auto flex max-w-6xl flex-col gap-5 px-5 py-8 sm:flex-row sm:items-center sm:justify-between">
          <Logo />
          <nav aria-label="Footer" className="flex flex-wrap gap-x-6 gap-y-2 text-sm text-ink-soft">
            {FOOTER_LINKS.map((link) => (
              <Link key={link.to} to={link.to} className="hover:text-pen">
                {link.label}
              </Link>
            ))}
            <a href="https://github.com/Elite407/point-note" className="hover:text-pen">
              Source code
            </a>
          </nav>
        </div>
      </footer>
    </div>
  );
}
