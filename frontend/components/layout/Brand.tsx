import Link from "next/link";
import "./brand.css";

/** The one brand mark used on every screen: the yellow mascot, CONTRACTORLIST PRO and the product line. */
export default function Brand({ href = "/projects", title = "Projects" }: { href?: string; title?: string }) {
  return (
    <Link href={href} className="cl-brand" title={title} aria-label="Contractorlist Pro, go to projects">
      <img className="cl-brand-mark" src="/assistant-logo-cl.png" alt="" />
      <span className="cl-brand-name">
        <b>CONTRACTORLIST <em>PRO</em></b>
        <small>AI Construction Takeoff</small>
      </span>
    </Link>
  );
}
