"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import NewProject from "@/components/dashboard/NewProject";
import { api } from "@/lib/api";
import type { Project, User } from "@/lib/types";

/** The new project workspace is the main page. */
export default function Home() {
  const router = useRouter();
  const [ready, setReady] = useState(false);

  useEffect(() => {
    api<User>("/auth/me")
      .then(() => setReady(true))
      .catch(() => window.location.replace("/login"));
  }, []);

  if (!ready) {
    return (
      <main style={{ minHeight: "100vh", display: "grid", placeItems: "center" }}>
        <div role="status" aria-label="Loading" style={{ width: 40, height: 40, border: "4px solid #e5e7eb", borderTopColor: "#f2c230", borderRadius: "50%", animation: "spin 1s linear infinite" }} />
        <style>{"@keyframes spin { to { transform: rotate(360deg); } }"}</style>
      </main>
    );
  }

  return (
    <NewProject
      fullPage
      onClose={() => {}}
      onOpen={(project: Project) => router.push(`/projects/${project.id}`)}
    />
  );
}
