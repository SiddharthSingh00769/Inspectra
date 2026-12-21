"use client";

import { useState, useEffect, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Header } from "@/components/layout/Header";
import { Sidebar } from "@/components/layout/Sidebar";
import { QueryProvider } from "@/lib/query-provider";
import { canVisit, getRole, roleView, useSessionRole } from "@/lib/roles";

/** This client-side gate is for demonstration only, not backend authorization. */
export function AppShell({ children }: { children: ReactNode }) {
  const [collapsed, setCollapsed] = useState(false);
  const pathname = usePathname();
  const router = useRouter();
  const role = useSessionRole();
  const loginPage = pathname === "/login";
  const allowed = role !== null && canVisit(role, pathname);

  useEffect(() => {
    // The server snapshot is deliberately null; check the actual browser session.
    const currentRole = getRole();
    if (loginPage) {
      if (currentRole) router.replace(roleView(currentRole).home);
    } else if (!currentRole) {
      router.replace("/login");
    } else if (!canVisit(currentRole, pathname)) {
      router.replace(roleView(currentRole).home);
    }
  }, [loginPage, pathname, role, router]);

  if (loginPage) return role ? null : children;
  // Do not mount the dashboard or issue its queries while redirecting.
  if (!role || !allowed) return null;
  return (
    <QueryProvider>
      <Sidebar collapsed={collapsed} onToggle={() => setCollapsed(!collapsed)} showBackend={pathname !== "/opencv"} />
      <div className={collapsed ? "min-h-screen lg:pl-16" : "min-h-screen lg:pl-64"}>
        <Header />
        <main className="mx-auto w-full max-w-[1400px] p-4 animate-in fade-in slide-in-from-bottom-2 duration-500 sm:p-6 lg:p-8">
          {children}
        </main>
      </div>
    </QueryProvider>
  );
}
