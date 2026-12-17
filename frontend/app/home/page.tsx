"use client";

import { useCallback, useEffect, useState } from "react";
import type { DashboardData } from "@/components/dashboard/data";
import HomeShell, { EmptyState } from "@/components/dashboard/HomeShell";
import { api } from "@/lib/api";
import { useRouter } from "next/navigation";

/** The front page: start a project and upload its drawings. */
export default function HomePage() {
  const router = useRouter();
  const [stats, setStats] = useState<DashboardData | null>(null);
  const load = useCallback(() => { api<DashboardData>("/dashboard").then(setStats).catch(() => undefined); }, []);
  useEffect(() => { load(); }, [load]);
  const processing = stats ? stats.projects.reduce((n, p) => n + p.processing, 0) : 0;
  const none = stats !== null && stats.totals.projects === 0;

  return (
    <HomeShell active="home" title="Home" processing={processing} onCreated={() => router.push("/projects")}>
      {({ canCreate, openForm }) => (
        <EmptyState
          title={none ? "No projects yet" : "Start a new project"}
          text={none ? "Create your first project and upload drawings to get started with AI Takeoff."
            : "Create a project and upload its drawings to get quantities with AI Takeoff."}
          onNew={canCreate ? () => openForm() : undefined} hint="or drop a plan PDF anywhere on this page" />
      )}
    </HomeShell>
  );
}
