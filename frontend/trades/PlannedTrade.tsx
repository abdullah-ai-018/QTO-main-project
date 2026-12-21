"use client";

import Link from "next/link";
import { useParams } from "next/navigation";

/** Shown for a trade whose box exists but whose tools are not built yet. Nothing here touches any other trade. */
export default function PlannedTrade() {
  const { id, trade } = useParams<{ id: string; trade: string }>();
  const label = trade ? trade[0].toUpperCase() + trade.slice(1) : "This trade";
  return (
    <main style={{ maxWidth: 560, margin: "12vh auto", padding: 24, textAlign: "center" }}>
      <h1 style={{ fontSize: 26, marginBottom: 8 }}>{label} takeoff is being built</h1>
      <p style={{ opacity: 0.75, lineHeight: 1.6 }}>
        The plans are already uploaded and processed for every trade. The {label.toLowerCase()} tools will open here.
      </p>
      <p style={{ marginTop: 20 }}><Link href={`/projects/${id}/drywall`}>Back to drywall</Link>{" · "}<Link href={`/projects/${id}`}>Project</Link></p>
    </main>
  );
}
