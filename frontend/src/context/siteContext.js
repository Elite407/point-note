import { createContext, useContext } from 'react';

// Used until /api/config answers, and if it never does. Matches backend/app/config.py defaults.
export const DEFAULT_CONFIG = {
  loaded: false,
  accounts_available: false,
  google_client_id: '',
  platform_ai_available: false,
  slides_supported: false,
  max_upload_bytes: 4_500_000,
  free_plan: { daily_credits: 15, weekly_credits: 60, session_credits: 18, max_pages: 5 },
  byok_max_pages: 20,
};

export const SiteContext = createContext({
  config: DEFAULT_CONFIG,
  user: null,
  userLoaded: false,
  loadUser: async () => null,
  setUser: () => {},
  logOut: async () => {},
});

export function useSite() {
  return useContext(SiteContext);
}
