/** WebGL detection without importing three.js (so three can be loaded lazily). */
export function webglAvailable(): boolean {
  if (typeof window === "undefined" || /jsdom/i.test(navigator.userAgent)) return false;
  try {
    const canvas = document.createElement("canvas");
    return Boolean(canvas.getContext("webgl2") ?? canvas.getContext("webgl"));
  } catch {
    return false;
  }
}
