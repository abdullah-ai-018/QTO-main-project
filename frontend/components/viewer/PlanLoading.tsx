/** Shown over the canvas until the plan is on screen, so a slow first load does not look like an empty sheet. */
export default function PlanLoading({ failed = false }: { failed?: boolean }) {
  return failed ? (
    <div className="plan-loading" role="alert">The plan could not be loaded. Reload the page to try again.</div>
  ) : (
    <div className="plan-loading" role="status">
      <span className="po-spinner" aria-hidden="true" />
      Loading plan...
    </div>
  );
}
