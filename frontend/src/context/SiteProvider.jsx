import { useEffect, useMemo, useState } from 'react';
import { fetchConfig } from '../api/client.js';
import { DEFAULT_CONFIG, SiteContext } from './siteContext.js';

export function SiteProvider({ children }) {
  const [config, setConfig] = useState(DEFAULT_CONFIG);

  useEffect(() => {
    const controller = new AbortController();
    fetchConfig({ signal: controller.signal })
      .then((loaded) => setConfig({ ...DEFAULT_CONFIG, ...loaded, loaded: true }))
      .catch(() => {
        // The public pages and demo still work with the defaults.
      });
    return () => controller.abort();
  }, []);

  const value = useMemo(() => ({ config }), [config]);
  return <SiteContext.Provider value={value}>{children}</SiteContext.Provider>;
}
