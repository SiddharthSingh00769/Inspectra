"use client";

import { useQuery } from "@tanstack/react-query";

import {
  getBoards,
  getDashboardStats,
  getHealth,
  getInspectionById,
  getInspections,
  getLiveStatus,
} from "@/lib/api";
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

/** Polls every 2 s while the inspection is still in progress. */
export function useInspection(id: string) {
  return useQuery({
    queryKey: ["inspection", id],
    queryFn: () => getInspectionById(id),
    enabled: Boolean(id),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === "receiving" || status === "inspecting" ? 2_000 : false;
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
