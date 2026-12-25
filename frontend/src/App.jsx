import { lazy, Suspense, useEffect } from 'react';
import { Route, Routes, useLocation } from 'react-router-dom';
import SiteLayout from './components/site/SiteLayout.jsx';
import { SiteProvider } from './context/SiteProvider.jsx';
import HomePage from './pages/HomePage.jsx';

const AccountPage = lazy(() => import('./pages/AccountPage.jsx'));
const AuthPage = lazy(() => import('./pages/AuthPage.jsx'));
const DemoPage = lazy(() => import('./pages/DemoPage.jsx'));
const LibraryPage = lazy(() => import('./pages/LibraryPage.jsx'));
const PlansPage = lazy(() => import('./pages/PlansPage.jsx'));
const PrivacyPage = lazy(() => import('./pages/PrivacyPage.jsx'));
const TermsPage = lazy(() => import('./pages/TermsPage.jsx'));
const WorkspacePage = lazy(() => import('./pages/WorkspacePage.jsx'));
const NotFoundPage = lazy(() => import('./pages/NotFoundPage.jsx'));

function ScrollToTop() {
  const { pathname, hash } = useLocation();
  useEffect(() => {
    if (hash) document.getElementById(hash.slice(1))?.scrollIntoView();
    else window.scrollTo(0, 0);
  }, [pathname, hash]);
  return null;
}

export default function App() {
  return (
    <SiteProvider>
      <ScrollToTop />
      <Suspense
        fallback={
          <p role="status" className="p-10 text-center text-sm text-ink-soft">
            Loading…
          </p>
        }
      >
        <Routes>
          <Route element={<SiteLayout />}>
            <Route index element={<HomePage />} />
            <Route path="plans" element={<PlansPage />} />
            <Route path="privacy" element={<PrivacyPage />} />
            <Route path="terms" element={<TermsPage />} />
            <Route path="login" element={<AuthPage key="login" mode="login" />} />
            <Route path="signup" element={<AuthPage key="signup" mode="signup" />} />
            <Route path="library" element={<LibraryPage />} />
            <Route path="account" element={<AccountPage />} />
            <Route path="*" element={<NotFoundPage />} />
          </Route>
          <Route path="demo" element={<DemoPage />} />
          <Route path="app/:sessionId?" element={<WorkspacePage />} />
        </Routes>
      </Suspense>
    </SiteProvider>
  );
}
