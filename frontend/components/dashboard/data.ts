import type { Trade } from "@/lib/types";

/** The shape of GET /dashboard (backend app/routers/dashboard.py). */
export interface DashProject {
  id: string;
  name: string;
  trade?: Trade;
  sheets: number;
  floor_plans: number;
  verified: number;
  marks: number;
  walls: number;
  length_ft: number;
  pdfs: number;
  failed_pdfs: number;
  processing: number;
  analysis_failed: number;
  to_review: number;
}

export interface Attention {
  project_id: string;
  name: string;
  kind: "failed" | "due" | "processing" | "scale" | "review";
  label: string;
  rank: number;
}

export interface Day {
  date: string;
  sheets: number;
  marks: number;
  walls: number;
}

export interface DashboardData {
  totals: {
    projects: number;
    open_bids: number;
    sheets: number;
    floor_plans: number;
    verified: number;
    marks: number;
    walls: number;
    length_ft: number;
    pdfs: number;
  };
  week: { projects: number; sheets: number; marks: number; walls: number };
  activity: Day[];
  projects: DashProject[];
  attention: Attention[];
}
