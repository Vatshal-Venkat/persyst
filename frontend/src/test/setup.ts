import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

afterEach(() => cleanup());

// jsdom has no matchMedia; default to "no reduced motion preference".
if (!window.matchMedia) {
  Object.defineProperty(window, "matchMedia", {
    writable: true,
    value: vi.fn().mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      addListener: vi.fn(),
      removeListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })),
  });
}

// jsdom lacks these; motion and our orbs only need them to exist.
window.requestAnimationFrame ??= (cb: FrameRequestCallback) => window.setTimeout(() => cb(performance.now()), 16);
window.cancelAnimationFrame ??= (id: number) => window.clearTimeout(id);
Element.prototype.scrollIntoView ??= vi.fn();
window.scrollTo = vi.fn() as unknown as typeof window.scrollTo;

// jsdom has no IntersectionObserver (our orbs use one to pause animation off-screen).
class FakeIntersectionObserver implements IntersectionObserver {
  readonly root = null;
  readonly rootMargin = "";
  readonly thresholds: ReadonlyArray<number> = [];
  observe = vi.fn();
  unobserve = vi.fn();
  disconnect = vi.fn();
  takeRecords = (): IntersectionObserverEntry[] => [];
}
window.IntersectionObserver ??= FakeIntersectionObserver as unknown as typeof IntersectionObserver;
