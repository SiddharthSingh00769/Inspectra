"use client";

/** Demonstration-only roles and browser-session login. This is not server security. */

import { useSyncExternalStore } from "react";

export type Role = "operator" | "manager" | "owner";

export interface RoleView {
  id: Role;
  label: string;
  /** One line shown under the switch. */
  description: string;
  /** Opened when the role is chosen and at the dashboard root. */
  home: string;
  /** The tabs this role sees, by page path. */
  pages: string[];
}

export const ROLES: RoleView[] = [
  {
    id: "operator",
    label: "Operator",
    description: "The machine right now and recent results.",
    home: "/live",
    pages: ["/live", "/history"],
  },
  {
    id: "manager",
    label: "Production Manager",
    description: "Yield, throughput, defect analysis and PCB setup.",
    home: "/overview",
    pages: ["/overview", "/live", "/history", "/analytics", "/opencv", "/registration"],
  },
  {
    id: "owner",
    label: "Owner",
    description: "Performance at a glance and quality by PCB type.",
    home: "/overview",
    pages: ["/overview", "/analytics"],
  },
];

export const DEFAULT_ROLE: Role = "manager";
const STORAGE_KEY = "inspectra.demo-session";

/** Demo credentials are public frontend code; never use them to protect real data. */
export const DEMO_PASSWORDS: Record<Role, string> = {
  operator: "operator123",
  manager: "manager123",
  owner: "owner123",
};

const listeners = new Set<() => void>();

function isRole(value: unknown): value is Role {
  return ROLES.some((role) => role.id === value);
}

export function getRole(): Role | null {
  try {
    const stored = window.sessionStorage.getItem(STORAGE_KEY);
    return isRole(stored) ? stored : null;
  } catch {
    return null;
  }
}

export function login(role: Role, password: string): boolean {
  if (!isRole(role) || DEMO_PASSWORDS[role] !== password || getRole()) return false;
  try {
    window.sessionStorage.setItem(STORAGE_KEY, role);
    if (window.sessionStorage.getItem(STORAGE_KEY) !== role) return false;
  } catch {
    return false;
  }
  listeners.forEach((listener) => listener());
  return true;
}

export function logout() {
  try { window.sessionStorage.removeItem(STORAGE_KEY); } catch { /* Storage may be unavailable. */ }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  // sessionStorage changes are scoped to this tab (including its same-origin frames).
  const onStorage = (event: StorageEvent) => {
    if (event.key !== STORAGE_KEY) return;
    listener();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

export function useRole(): Role {
  return useSessionRole() ?? DEFAULT_ROLE;
}

export function useSessionRole(): Role | null {
  return useSyncExternalStore(subscribe, getRole, () => null);
}

export function roleView(role: Role): RoleView {
  return ROLES.find((item) => item.id === role) ?? ROLES[1];
}

/** Result pages are part of History; the manager retains the hidden photo workflow. */
export function canVisit(role: Role, pathname: string): boolean {
  if (pathname === "/") return true;
  if (pathname === "/inspect" || pathname.startsWith("/inspect/")) return role === "manager";
  const page = pathname === "/results" || pathname.startsWith("/results/") ? "/history" : pathname;
  return roleView(role).pages.some((allowed) => page === allowed || page.startsWith(`${allowed}/`));
}
