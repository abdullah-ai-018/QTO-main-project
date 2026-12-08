"use client";

import { useEffect } from "react";
import { attachGlassLight } from "./glass-light";

/** Mounts the pointer light on the glass panels for the whole app. Renders nothing. */
export default function GlassLight() {
  useEffect(() => attachGlassLight(document), []);
  return null;
}
