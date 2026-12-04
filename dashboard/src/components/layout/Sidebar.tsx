"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  BarChart3,
  ClipboardList,
  Cpu,
  History,
  LayoutDashboard,
  PlusCircle,
} from "lucide-react";

const navigation = [
  { name: "Overview", href: "/overview", icon: LayoutDashboard },
  { name: "Live Monitoring", href: "/live", icon: Activity },
  { name: "Inspection Results", href: "/results", icon: ClipboardList },
  { name: "History", href: "/history", icon: History },
  { name: "Analytics", href: "/analytics", icon: BarChart3 },
  { name: "PCB Registration", href: "/registration", icon: PlusCircle },
];

export function Sidebar() {
  const pathname = usePathname();

  return (
    <aside className="fixed inset-y-0 left-0 z-40 hidden w-64 border-r bg-white md:block">
      <div className="flex h-16 items-center gap-3 border-b px-6">
        <Cpu className="h-7 w-7 text-blue-600" />
        <span className="text-xl font-bold tracking-tight">
          Inspectra
        </span>
      </div>

      <nav className="space-y-1 p-4">
        {navigation.map((item) => {
          const Icon = item.icon;
          const active =
            pathname === item.href ||
            pathname.startsWith(`${item.href}/`);

          return (
            <Link
              key={item.href}
              href={item.href}
              className={`flex items-center gap-3 rounded-lg px-3 py-3 text-sm font-medium transition ${
                active
                  ? "bg-blue-50 text-blue-700"
                  : "text-gray-600 hover:bg-gray-100"
              }`}
            >
              <Icon className="h-5 w-5" />
              {item.name}
            </Link>
          );
        })}
      </nav>

      <div className="absolute bottom-5 px-6 text-xs text-muted-foreground">
        Inspectra · Handle. Inspect. Trust.
      </div>
    </aside>
  );
}