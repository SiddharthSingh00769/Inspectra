"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";

import {
  analyzeGolden,
  getAnalytics,
  getBoards,
  getDashboardStats,
  getHealth,
  getInspectionById,
  getInspections,
  getLiveStatus,
} from "@/lib/api";
import type { GoldenUpload } from "@/types/board";
import type { InspectionFilters } from "@/types/inspection";
import { visibleHistory } from "@/lib/decisions";

/**
 * Live Monitoring and inspection details use a short refresh. Dashboard
 * summaries use a slower fallback and refresh when the backend sends an event.
 */
export const REFRESH_INTERVAL_MS = 3_000;
const liveRefresh = { staleTime: 0, refetchInterval: REFRESH_INTERVAL_MS, refetchIntervalInBackground: true };
const dashboardRefresh = { staleTime: 0, refetchInterval: 60_000, refetchIntervalInBackground: true };

export function useHealth(enabled = true) {
  return useQuery({
    enabled,
    queryKey: ["health"],
    queryFn: getHealth,
    refetchInterval: 10_000,
  });
}

export function useDashboardStats() {
  return useQuery({
    queryKey: ["stats"],
    queryFn: getDashboardStats,
    ...dashboardRefresh,
  });
}

/** Quality summary per PCB type; refreshed when an inspection completes. */
export function useAnalytics() {
  return useQuery({
    queryKey: ["analytics"],
    queryFn: getAnalytics,
    ...dashboardRefresh,
  });
}

export function useInspections(filters: InspectionFilters = {}) {
  return useQuery({
    queryKey: ["inspections", filters],
    queryFn: () => getInspections(filters),
    select: visibleHistory,
    ...dashboardRefresh,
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
      const data = query.state.data;
      if (refreshAlways) {
        return data?.status === "inspecting" || (data?.status === "done" && !data.stitched_image) ? 1_000 : REFRESH_INTERVAL_MS;
      }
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

export function useLiveStatus(preferredId?: string, { enabled = true } = {}) {
  return useQuery({
    queryKey: ["live-status", preferredId],
    queryFn: () => getLiveStatus(preferredId),
    enabled,
    ...liveRefresh,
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
