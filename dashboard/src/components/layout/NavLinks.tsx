"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  BarChart3,
  FlaskConical,
  History,
  LayoutDashboard,
  ClipboardList,
  // ScanSearch, // Inspect Photos tab hidden
  type LucideIcon,
} from "lucide-react";
import { cn } from "cn";

import { roleView, useRole } from "@/lib/roles";

interface NavItem {
  name: string;
  href: string;
  icon: LucideIcon;
  /** Shown as a small "live" marker. */
  live?: boolean;
}

export const navigationGroups: { title: string; items: NavItem[] }[] = [
  {
    title: "Monitor",
    items: [
      { name: "Overview", href: "/overview", icon: LayoutDashboard },
      { name: "Live Monitoring", href: "/live", icon: Activity, live: true },
    ],
  },
  {
    title: "Inspect",
    items: [
      // Inspect Photos is hidden from the dashboard; the /inspect page code is kept.
      // { name: "Inspect Photos", href: "/inspect", icon: ScanSearch },
      { name: "History", href: "/history", icon: History },
      { name: "Analytics", href: "/analytics", icon: BarChart3 },
      { name: "OpenCV Lab", href: "/opencv", icon: FlaskConical },
    ],
  },
  {
    title: "Setup",
    items: [{ name: "Registered PCBs", href: "/registration", icon: ClipboardList }],
  },
];

export const navigation = navigationGroups.flatMap((group) => group.items);

export function NavLinks({ onNavigate, collapsed }: { onNavigate?: () => void; collapsed?: boolean }) {
  const pathname = usePathname();
  const pages = roleView(useRole()).pages;
  // Only the tabs the authenticated role needs.
  const groups = navigationGroups
    .map((group) => ({ ...group, items: group.items.filter((item) => pages.includes(item.href)) }))
    .filter((group) => group.items.length > 0);

  return (
    <nav className={collapsed ? "space-y-6 p-2" : "space-y-6 p-4"}>
      {groups.map((group) => (
        <div key={group.title}>
          <p className={collapsed ? "sr-only" : "mb-2 px-3 text-xs font-semibold tracking-widest text-muted-foreground uppercase"}>
            {group.title}
          </p>
          <div className="space-y-1">
            {group.items.map((item) => {
              const Icon = item.icon;
              const active =
                pathname === item.href || pathname.startsWith(`${item.href}/`) ||
                (item.href === "/history" && (pathname === "/results" || pathname.startsWith("/results/")));

              return (
                <Link
                  key={item.href}
                  href={item.href}
                  onClick={onNavigate}
                  title={collapsed ? item.name : undefined}
                  aria-current={active ? "page" : undefined}
                  className={cn(
                    "group relative flex min-h-11 items-center justify-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition-all outline-none focus-visible:ring-2 focus-visible:ring-ring",
                    active
                      ? "bg-gradient-to-r from-primary/18 to-primary/3 text-foreground ring-1 ring-primary/20"
                      : "text-muted-foreground hover:bg-foreground/5 hover:text-foreground"
                  )}
                >
                  {active && (
                    <span
                      aria-hidden="true"
                      className="absolute top-2 bottom-2 left-0 w-[3px] rounded-r-full bg-primary shadow-[0_0_12px] shadow-primary"
                    />
                  )}
                  <Icon
                    className={cn(
                      "size-[18px] shrink-0 transition-transform group-hover:scale-110",
                      active ? "text-primary" : ""
                    )}
                  />
                  <span className={collapsed ? "sr-only" : "flex-1"}>{item.name}</span>
                  {!collapsed && item.live && (
                    <span className="rounded-md bg-decision-pass/12 px-1.5 py-px text-xs font-semibold text-decision-pass">
                      LIVE
                    </span>
                  )}
                </Link>
              );
            })}
          </div>
        </div>
      ))}
    </nav>
  );
}
