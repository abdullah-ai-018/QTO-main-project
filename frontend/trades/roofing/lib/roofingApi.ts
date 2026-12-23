"use client";

import { useEffect, useState } from "react";
import { api, downloadFile } from "@/lib/api";
import type { Point } from "@/lib/types";
import type {
  RoofingAssembly,
  RoofingAuditEvent,
  RoofingBoqResponse,
  RoofingCalculation,
  RoofingConditionTypesResponse,
  RoofingItemConfig,
  RoofingLevel,
  RoofingMarkingProposal,
  RoofingProduct,
  RoofingReviewIssue,
  RoofingRuleProfile,
  RoofingSheetMeta,
  RoofingWorkspaceBundle,
} from "./types";

let cachedSetup: RoofingConditionTypesResponse | null = null;

export function useRoofingConditionTypes(): RoofingConditionTypesResponse | null {
  const [setup, setSetup] = useState<RoofingConditionTypesResponse | null>(cachedSetup);
  useEffect(() => {
    let live = true;
    if (cachedSetup) {
      setSetup(cachedSetup);
      return;
    }
    api<RoofingConditionTypesResponse>("/trades/roofing/condition-types")
      .then((res) => {
        cachedSetup = res;
        if (live) setSetup(res);
      })
      .catch(() => undefined);
    return () => {
      live = false;
    };
  }, []);
  return setup;
}

export const roofingApi = {
  workspace: (projectId: string) =>
    api<RoofingWorkspaceBundle>(`/trades/roofing/projects/${projectId}/workspace`),

  updateSheetMeta: (sheetId: string, body: Partial<RoofingSheetMeta>) =>
    api<RoofingSheetMeta>(`/trades/roofing/sheets/${sheetId}/meta`, { method: "PATCH", body }),

  analyzeSheet: (sheetId: string, useAi = true) =>
    api<{ sheet_id: string; ai_status: string; ai_error: string | null; deterministic_entities: number; ai_entities: number }>(
      `/trades/roofing/sheets/${sheetId}/analyze`,
      { method: "POST", body: { use_ai: useAi } },
    ),

  interpretMarking: (sheetId: string, body: { points: Point[]; kind: string; tool: string }) =>
    api<RoofingMarkingProposal>(`/trades/roofing/sheets/${sheetId}/interpret-marking`, { method: "POST", body }),

  updateItemConfig: (itemId: string, body: Partial<RoofingItemConfig>) =>
    api<{ config: RoofingItemConfig; calculations: RoofingCalculation[] }>(
      `/trades/roofing/items/${itemId}/config`,
      { method: "PATCH", body },
    ),

  approveItem: (itemId: string) =>
    api<{ config: RoofingItemConfig; calculations: RoofingCalculation[] }>(
      `/trades/roofing/items/${itemId}/approve`,
      { method: "POST" },
    ),

  unlockItem: (itemId: string) =>
    api<{ config: RoofingItemConfig }>(`/trades/roofing/items/${itemId}/unlock`, { method: "POST" }),

  rejectItem: (itemId: string, reason = "") =>
    api<{ config: RoofingItemConfig }>(`/trades/roofing/items/${itemId}/reject`, {
      method: "POST",
      body: { reason },
    }),

  recalculate: (projectId: string, sheetId?: string) =>
    api<{ recalculated_items: number; open_issues_count: number }>(
      `/trades/roofing/projects/${projectId}/recalculate${sheetId ? `?sheet_id=${sheetId}` : ""}`,
      { method: "POST" },
    ),

  updateRules: (
    projectId: string,
    scope: "project" | "company",
    updates: Record<string, { value?: unknown; unit?: string | null; note?: string; confirm?: boolean; status?: string }>,
    reason = "",
  ) =>
    api<{ active: RoofingRuleProfile }>(`/trades/roofing/projects/${projectId}/rules`, {
      method: "POST",
      body: { scope, updates, reason },
    }),

  createLevel: (projectId: string, body: Partial<RoofingLevel>) =>
    api<RoofingLevel>(`/trades/roofing/projects/${projectId}/levels`, { method: "POST", body }),

  updateLevel: (levelId: string, body: Partial<RoofingLevel>) =>
    api<RoofingLevel>(`/trades/roofing/levels/${levelId}`, { method: "PATCH", body }),

  deleteLevel: (levelId: string) =>
    api<{ deleted: string }>(`/trades/roofing/levels/${levelId}`, { method: "DELETE" }),

  createProduct: (body: Partial<RoofingProduct>) =>
    api<RoofingProduct>("/trades/roofing/products", { method: "POST", body }),

  updateProduct: (productId: string, body: Partial<RoofingProduct>) =>
    api<RoofingProduct>(`/trades/roofing/products/${productId}`, { method: "PATCH", body }),

  deleteProduct: (productId: string) =>
    api<{ deleted: string }>(`/trades/roofing/products/${productId}`, { method: "DELETE" }),

  createAssembly: (projectId: string, body: Partial<RoofingAssembly>) =>
    api<RoofingAssembly>(`/trades/roofing/projects/${projectId}/assemblies`, { method: "POST", body }),

  updateAssembly: (assemblyId: string, body: Partial<RoofingAssembly>) =>
    api<RoofingAssembly>(`/trades/roofing/assemblies/${assemblyId}`, { method: "PATCH", body }),

  deleteAssembly: (assemblyId: string) =>
    api<{ deleted: string }>(`/trades/roofing/assemblies/${assemblyId}`, { method: "DELETE" }),

  resolveIssue: (issueId: string, status: "resolved" | "dismissed" = "resolved", resolution_note = "") =>
    api<RoofingReviewIssue>(`/trades/roofing/issues/${issueId}/resolve`, {
      method: "POST",
      body: { status, resolution_note },
    }),

  audit: (projectId: string) =>
    api<{ events: RoofingAuditEvent[] }>(`/trades/roofing/projects/${projectId}/audit`),

  boq: (projectId: string) =>
    api<RoofingBoqResponse>(`/trades/roofing/projects/${projectId}/boq`),

  exportBoq: (projectId: string, fmt: "xlsx" | "csv") =>
    downloadFile(`/trades/roofing/projects/${projectId}/export.${fmt}`, `roofing_boq.${fmt}`),
};
