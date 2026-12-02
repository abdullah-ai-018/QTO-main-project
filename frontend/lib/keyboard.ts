/** What owns the keyboard while it is open: a modal box, a right-click or drop-down menu, and any popup marked
 * `data-modal` (naming a traced wall, splitting its heights, the plan gallery). */
const BLOCKING = '[aria-modal="true"], [role="menu"], [data-modal]';

/**
 * True when the viewer's own keys (Delete, Backspace, tool letters, undo...) must be left alone: a modal popup is open,
 * or the key was pressed inside any popup. The side popups that open by selecting a wall (materials) only take the keys
 * while the focus is in them, so Delete still removes the wall just clicked on the plan.
 */
export function keysBelongToPopup(e: KeyboardEvent): boolean {
  if (document.querySelector(BLOCKING)) return true;
  return [e.target, document.activeElement].some((el) => el instanceof Element && !!el.closest('[role="dialog"], [role="menu"]'));
}
