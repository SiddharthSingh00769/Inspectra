import type { Inspection } from "@/types/inspection";
import type { DashboardStats } from "@/types/inspection";
import type { LiveStatus } from "@/types/dashboard";
import type { Board } from "@/types/board";

async function fetchMock<T>(path: string): Promise<T> {
  const response = await fetch(path);

  if (!response.ok) {
    throw new Error(`Failed to fetch ${path}`);
  }

  return response.json();
}

export const getDashboardStats = () =>
  fetchMock<DashboardStats>("/mock/dashboard_stats.json");

export const getInspections = () =>
  fetchMock<Inspection[]>("/mock/inspection_history.json");

export const getLiveStatus = () =>
  fetchMock<LiveStatus>("/mock/live_status.json");

export const getBoards = () =>
  fetchMock<Board[]>("/mock/boards.json");

export async function getInspectionById(
  id: string
): Promise<Inspection | undefined> {
  const inspections = await getInspections();

  return inspections.find(
    (inspection) => inspection.inspection_id === id
  );
}