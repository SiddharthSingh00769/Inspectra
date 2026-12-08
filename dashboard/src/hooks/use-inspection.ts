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
    refetchInterval: 10_000,
  });
}

export function useInspections(filters: InspectionFilters = {}) {
  return useQuery({
    queryKey: ["inspections", filters],
    queryFn: () => getInspections(filters),
    refetchInterval: 10_000,
  });
}

/**
 * Polls every 2 s while the inspection is still in progress, and after it
 * is done until its machine logs have been uploaded (machine_logs null).
 */
export function useInspection(id: string) {
  return useQuery({
    queryKey: ["inspection", id],
    queryFn: () => getInspectionById(id),
    enabled: Boolean(id),
    refetchInterval: (query) => {
      const data = query.state.data;
      if (data?.status === "receiving" || data?.status === "inspecting") return 2_000;
      return data?.status === "done" && data.machine_logs === null ? 2_000 : false;
    },
  });
}

export function useBoards() {
  return useQuery({
    queryKey: ["boards"],
    queryFn: getBoards,
  });
}

export function useLiveStatus() {
  return useQuery({
    queryKey: ["live-status"],
    queryFn: getLiveStatus,
    refetchInterval: 2_000,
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
