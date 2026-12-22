"use client";

import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { Kind } from "@/lib/types";

/** One kind of flooring condition an estimator can create, as the backend's rules define it. */
export interface ConditionType {
  key: string;
  label: string;
  kind: Kind;      // the shape it is drawn as: area, linear or count
  unit: string;    // how it is billed: SF, LF or EA
  color: string;
  hint: string;
  waste_pct?: number;  // the usual waste of this material, a starting figure the estimator changes
  attic_pct?: number;  // spare stock left with the owner
}

export interface FlooringSetup {
  types: ConditionType[];
  wall_base_height_in: number;
  wall_tile_heights: { ft: number; label: string }[];
}

/**
 * The conditions and sizes flooring offers, read from the backend rather than repeated here: the estimator's rules live
 * in one place (`backend/app/trades/flooring/rules.py`), so changing a size never means changing two files.
 */
export function useFlooringSetup(): FlooringSetup | null {
  const [setup, setSetup] = useState<FlooringSetup | null>(null);
  useEffect(() => {
    let live = true;
    api<FlooringSetup>("/trades/flooring/condition-types")
      .then((s) => { if (live) setSetup(s); })
      .catch(() => undefined);  // the panel stays empty and the viewer still works
    return () => { live = false; };
  }, []);
  return setup;
}
