import { useState } from 'react';
import { Menu, X } from 'lucide-react';
import { Link, NavLink } from 'react-router-dom';
import Logo from './Logo.jsx';
import { useSite } from '../../context/siteContext.js';
import { primaryButton } from './buttons.js';

const PUBLIC_LINKS = [
  { to: '/demo', label: 'Demo' },
  { to: '/plans', label: 'Plans' },
];

function useLinks() {
  const { config, user, userLoaded } = useSite();
  if (user && !user.is_guest) {
    return [
      ...PUBLIC_LINKS,
      { to: '/library', label: 'Library' },
      { to: '/account', label: 'Account' },
    ];
  }
  return userLoaded && config.accounts_available
    ? [...PUBLIC_LINKS, { to: '/login', label: 'Log in' }]
    : PUBLIC_LINKS;
}

export default function SiteHeader() {
  const links = useLinks();
  const [open, setOpen] = useState(false);
  const close = () => setOpen(false);
  const linkClass = ({ isActive }) =>
    `rounded-md px-3 py-2 text-sm font-medium hover:text-pen ${isActive ? 'text-pen' : 'text-ink'}`;

  return (
    <header className="sticky top-0 z-40 border-b border-rule bg-white">
      <div className="mx-auto flex h-16 max-w-6xl items-center justify-between gap-4 px-5">
        <Logo />
        <nav aria-label="Main" className="hidden items-center gap-1 sm:flex">
          {links.map((link) => (
            <NavLink key={link.to} to={link.to} className={linkClass}>
              {link.label}
            </NavLink>
          ))}
          <Link to="/app" className={`${primaryButton} ml-2`}>
            Open PointNote
          </Link>
        </nav>
        <button
          type="button"
          aria-expanded={open}
          aria-controls="mobile-menu"
          aria-label={open ? 'Close menu' : 'Open menu'}
          onClick={() => setOpen((value) => !value)}
          className="rounded-md p-2 text-ink sm:hidden"
        >
          {open ? <X className="h-5 w-5" /> : <Menu className="h-5 w-5" />}
        </button>
      </div>
      {open && (
        <nav
          id="mobile-menu"
          aria-label="Main"
          className="flex flex-col gap-1 border-t border-rule px-5 py-4 sm:hidden"
        >
          {links.map((link) => (
            <NavLink key={link.to} to={link.to} onClick={close} className={linkClass}>
              {link.label}
            </NavLink>
          ))}
          <Link to="/app" onClick={close} className={`${primaryButton} mt-2`}>
            Open PointNote
          </Link>
        </nav>
      )}
    </header>
  );
}
