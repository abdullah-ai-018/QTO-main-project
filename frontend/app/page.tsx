"use client";

import { useEffect } from "react";
import { api } from "@/lib/api";

/** The front door: straight into the projects dashboard, as the open-access account. */
export default function Home() {
  useEffect(() => {
    api("/auth/me")
      .then(() => window.location.replace("/projects"))
      .catch(() => api("/auth/open", { method: "POST" })
        .then(() => window.location.replace("/projects"))
        .catch(() => window.location.replace("/projects")));
  }, []);
  return null;
}
