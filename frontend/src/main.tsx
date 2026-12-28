import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './styles/order'
import { App } from './App'
import { languageReady } from './i18n/config'
import { preloadPage } from './pages/pages'
import './styles/globals.css'
import './styles/fonts.css'

const root = document.getElementById('root')!;
const app = (
  <StrictMode>
    <App />
  </StrictMode>
);

// Always createRoot, never hydrateRoot. The prerendered HTML (homepage and
// public routes) is for crawlers/SEO -- they read the served markup and do
// not need hydration. Hydrating it on the client mismatched on every load
// (i18n language detection, auth-conditional rendering, dynamic content) and
// threw React #418, which then aborted the deep-link effects on app routes.
// createRoot renders the real route fresh from the served HTML; SEO content
// is unchanged, and there is no hydration mismatch to throw.
// The page's own code and the visitor's language come first, so the served page stays visible until React can draw the same one.
Promise.allSettled([languageReady, preloadPage(window.location.pathname)]).then(() => createRoot(root).render(app));

// A page's code can be gone after a new release: load the site afresh, once.
window.addEventListener('vite:preloadError', () => {
  if (sessionStorage.getItem('brubru-reloaded')) return;
  sessionStorage.setItem('brubru-reloaded', '1');
  window.location.reload();
});
