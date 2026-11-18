"use client";

import { useEffect } from "react";
import { api } from "@/lib/api";

export default function Home() {
  useEffect(() => {
    api("/auth/me").then(() => window.location.replace("/projects"), () => window.location.replace("/login"));
  }, []);
  return null;
}
