"use client";

import { useEffect } from "react";
import { api } from "@/lib/api";

/** The front door: straight into the projects dashboard. With no open-access account the login page is shown. */
export default function Home() {
  useEffect(() => {
    api("/auth/me")
      .then(() => window.location.replace("/projects"))
      .catch(() => api("/auth/open", { method: "POST" })
        .then(() => window.location.replace("/projects"))
        .catch(() => window.location.replace("/login")));
  }, []);
  return null;
}
