"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import {
  analyzeGolden,
  getBoards,
  getDashboardStats,
  getHealth,
  getInspectionById,
  getInspections,
  getLiveStatus,
  getScanPlanPreview,
} from "@/lib/api";
import type { GoldenUpload } from "@/types/board";
import type { InspectionFilters } from "@/types/inspection";

/**
 * How often the data pages (Overview, Live Monitoring,
 * History, Analytics and an inspection's detail page) fetch fresh data.
 * Inspect Photos does not poll on this schedule. PCB Registration polls its
 * cloud-backed board list separately.
 */
export const REFRESH_INTERVAL_MS = 3_000;
const liveRefresh = { staleTime: 0, refetchInterval: REFRESH_INTERVAL_MS, refetchIntervalInBackground: true };

export function useHealth() {
  return useQuery({
    queryKey: ["health"],
    queryFn: getHealth,
    refetchInterval: 10_000,
  });
}

export function useDashboardStats() {
  return useQuery({
    queryKey: ["stats"],
    queryFn: getDashboardStats,
    ...liveRefresh,
  });
}

export function useInspections(filters: InspectionFilters = {}) {
  return useQuery({
    queryKey: ["inspections", filters],
    queryFn: () => getInspections(filters),
    ...liveRefresh,
  });
}

/**
 * One inspection. With refreshAlways (the detail page) it is fetched
 * every REFRESH_INTERVAL_MS. Otherwise (the Inspect Photos cards) it is
 * polled every 2 s while still in progress, and after it is done until
 * its annotated stitched image has been uploaded (stitched_image null).
 */
export function useInspection(id: string, { refreshAlways = false } = {}) {
  return useQuery({
    queryKey: ["inspection", id],
    queryFn: () => getInspectionById(id),
    enabled: Boolean(id),
    staleTime: refreshAlways ? 0 : undefined,
    refetchIntervalInBackground: refreshAlways,
    refetchInterval: (query) => {
      if (refreshAlways) return REFRESH_INTERVAL_MS;
      const data = query.state.data;
      if (data?.status === "receiving" || data?.status === "inspecting") return 2_000;
      return data?.status === "done" && data.stitched_image == null ? 2_000 : false;
    },
  });
}

/** Registered boards; with refresh, fetched every REFRESH_INTERVAL_MS. */
export function useBoards({ refresh = false, cloud = false } = {}) {
  return useQuery({
    queryKey: ["boards", { cloud }],
    queryFn: () => getBoards({ cloud }),
    refetchInterval: refresh ? REFRESH_INTERVAL_MS : false,
    refetchIntervalInBackground: refresh,
    staleTime: refresh ? 0 : undefined,
  });
}

export function useLiveStatus(preferredId?: string) {
  return useQuery({
    queryKey: ["live-status", preferredId],
    queryFn: () => getLiveStatus(preferredId),
    ...liveRefresh,
  });
}

/**
 * Scan plan for a board size that is still being typed in. Only runs
 * for positive sizes; keeps the last plan on screen while refetching.
 */
export function useScanPlanPreview(widthMm: number, heightMm: number) {
  return useQuery({
    queryKey: ["scan-plan", widthMm, heightMm],
    queryFn: () => getScanPlanPreview(widthMm, heightMm),
    enabled: widthMm > 0 && heightMm > 0,
    placeholderData: keepPreviousData,
    retry: false,
    staleTime: Infinity,
  });
}

/**
 * Analysis of a whole-board golden image (POST /boards/golden/analyze)
 * for the size fields as typed now. fileKey identifies the file (name,
 * size, date), so a new file or new values analyse again.
 */
export function useGoldenAnalysis(upload: GoldenUpload | null, fileKey: string) {
  return useQuery({
    queryKey: [
      "golden-analysis",
      fileKey,
      upload?.width_mm ?? null,
      upload?.height_mm ?? null,
    ],
    queryFn: () => analyzeGolden(upload as GoldenUpload),
    enabled: upload !== null,
    retry: false,
    staleTime: Infinity,
    placeholderData: keepPreviousData,
  });
}
