// frontend/src/utils/lazy_page.tsx
import { lazy, Suspense, useState } from 'react';
import type { ComponentType } from 'react';

/**
 * A page whose code is fetched when it is needed. main.tsx fetches the page of the address being opened before React
 * starts, so the prerendered page stays on screen meanwhile; a page that is already here renders without a blank step.
 */
export function lazyPage<P extends object>(load: () => Promise<ComponentType<P>>) {
  let ready: ComponentType<P> | null = null;
  const preload = async () => (ready = await load());
  const Later = lazy(async () => ({ default: await preload() }));
  const Page = (props: P) => {
    // Decided once per visit: switching component half-way would remount the page and lose what was typed in it.
    const [Now] = useState<ComponentType<P> | null>(() => ready);
    if (Now) return <Now {...props} />;
    return (
      <Suspense fallback={<div aria-busy="true" style={{ minHeight: '100vh' }} />}>
        <Later {...props} />
      </Suspense>
    );
  };
  return Object.assign(Page, { preload });
}
