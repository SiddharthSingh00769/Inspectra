"use client";

/**
 * Who is using the dashboard. A view preference only (saved in this
 * browser), not access control: every page still opens by its link.
 */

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
    pages: ["/overview", "/live", "/history", "/analytics", "/registration"],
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
const STORAGE_KEY = "inspectra.role";

const listeners = new Set<() => void>();

function isRole(value: unknown): value is Role {
  return ROLES.some((role) => role.id === value);
}

export function getRole(): Role {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    return isRole(stored) ? stored : DEFAULT_ROLE;
  } catch {
    return DEFAULT_ROLE; // storage unavailable (private mode, server)
  }
}

export function setRole(role: Role) {
  try {
    window.localStorage.setItem(STORAGE_KEY, role);
  } catch {
    // Not saved, but the view still changes for this page load.
  }
  current = role;
  listeners.forEach((listener) => listener());
}

let current: Role | null = null;
function snapshot(): Role {
  current ??= getRole();
  return current;
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  // Another tab changed the role.
  const onStorage = (event: StorageEvent) => {
    if (event.key !== STORAGE_KEY) return;
    current = getRole();
    listener();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

export function useRole(): Role {
  return useSyncExternalStore(subscribe, snapshot, () => DEFAULT_ROLE);
}

export function roleView(role: Role): RoleView {
  return ROLES.find((item) => item.id === role) ?? ROLES[1];
}
