import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ensureAuthSession,
  fetchConfig,
  fetchMe,
  logOut as requestLogOut,
  setSessionByokKey,
} from '../api/client.js';
import { DEFAULT_CONFIG, SiteContext } from './siteContext.js';

// Public pages only ask the server who you are if this browser has logged in before.
// That way simply reading the site doesn't create a guest account or set a cookie.
const SIGNED_IN_FLAG = 'pointnote_signed_in';

function readFlag() {
  try {
    return window.localStorage.getItem(SIGNED_IN_FLAG) === '1';
  } catch {
    return false;
  }
}

function writeFlag(signedIn) {
  try {
    if (signedIn) window.localStorage.setItem(SIGNED_IN_FLAG, '1');
    else window.localStorage.removeItem(SIGNED_IN_FLAG);
  } catch {
    // Storage can be blocked; the header then shows "Log in" until a page loads the user.
  }
}

export function SiteProvider({ children }) {
  const [config, setConfig] = useState(DEFAULT_CONFIG);
  const [user, setUserState] = useState(null);
  const [userLoaded, setUserLoaded] = useState(() => !readFlag());

  const setUser = useCallback((profile) => {
    setUserState(profile);
    setUserLoaded(true);
    writeFlag(Boolean(profile && !profile.is_guest));
  }, []);

  /** Load the signed-in user, or start a guest session if there is none. */
  const loadUser = useCallback(async () => {
    await ensureAuthSession();
    const profile = await fetchMe();
    setUser(profile);
    return profile;
  }, [setUser]);

  const logOut = useCallback(async () => {
    await requestLogOut();
    setSessionByokKey('');
    setUser(null);
  }, [setUser]);

  useEffect(() => {
    const controller = new AbortController();
    fetchConfig({ signal: controller.signal })
      .then((loaded) => setConfig({ ...DEFAULT_CONFIG, ...loaded, loaded: true }))
      .catch(() => {
        // The public pages and demo still work with the defaults.
      });
    if (readFlag()) {
      fetchMe({ signal: controller.signal })
        .then(setUser)
        .catch((err) => {
          if (err?.name !== 'AbortError') setUserLoaded(true);
        });
    }
    return () => controller.abort();
  }, [setUser]);

  const value = useMemo(
    () => ({ config, user, userLoaded, loadUser, setUser, logOut }),
    [config, user, userLoaded, loadUser, setUser, logOut],
  );
  return <SiteContext.Provider value={value}>{children}</SiteContext.Provider>;
}
