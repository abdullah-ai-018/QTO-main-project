"use client";

import { useEffect, useRef } from "react";

/**
 * What every popup on the viewer shares. It takes the focus when it opens and gives it back to what had it when it
 * closes, so the keyboard is not lost. Escape closes it wherever the focus is. Escape is taken in the capture phase and
 * stopped there, so the plan underneath does not also deselect. Closing a popup never saves anything: the popup only
 * calls onClose, and the owner drops its pending state.
 */
export function usePopup<T extends HTMLElement = HTMLDivElement>(onClose: () => void) {
  const box = useRef<T>(null);
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const el = box.current;
    if (el && !el.contains(document.activeElement)) el.focus({ preventScroll: true });
    const esc = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopImmediatePropagation();
      close.current();
    };
    window.addEventListener("keydown", esc, true);
    return () => {
      window.removeEventListener("keydown", esc, true);
      if (opener && opener !== document.body && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, []);

  return box;
}
