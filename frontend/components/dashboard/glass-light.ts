"use client";

/** Moves the light on every glass panel to the pointer (CSS vars --mx / --my on the panel). Attached once. */
export function attachGlassLight(root: Document = document) {
  const onMove = (event: PointerEvent) => {
    const target = (event.target as HTMLElement | null)?.closest?.(".cl-glass, .dx-glass") as HTMLElement | null;
    if (!target) return;
    const r = target.getBoundingClientRect();
    target.style.setProperty("--mx", `${event.clientX - r.left}px`);
    target.style.setProperty("--my", `${event.clientY - r.top}px`);
  };
  root.addEventListener("pointermove", onMove, { passive: true });
  return () => root.removeEventListener("pointermove", onMove);
}
