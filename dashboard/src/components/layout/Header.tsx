"use client";

import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import { ChevronRight, Clock, Menu } from "lucide-react";

import { Brand } from "@/components/layout/Sidebar";
import { NavLinks, navigation } from "@/components/layout/NavLinks";
import { MachineStatus } from "@/components/dashboard/MachineStatus";
import { StatusPill } from "@/components/dashboard/StatusPill";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { ThemeToggle } from "@/components/layout/ThemeToggle";
import { SessionControl } from "@/components/layout/SessionControl";
import { useHealth } from "@/hooks/use-inspection";

/** Local time, updated every second. Empty on the server to avoid a hydration mismatch. */
function LiveClock() {
  const [now, setNow] = useState<Date | null>(null);

  useEffect(() => {
    const update = () => setNow(new Date());
    const first = setTimeout(update, 0);
    const timer = setInterval(update, 1000);
    return () => {
      clearTimeout(first);
      clearInterval(timer);
    };
  }, []);

  return (
    <span className="hidden items-center gap-1.5 rounded-full border border-foreground/7 bg-foreground/3 px-2.5 py-1 font-mono text-xs text-muted-foreground tabular-nums lg:inline-flex">
      <Clock className="size-3.5" />
      {now ? now.toLocaleTimeString([], { hour12: false }) : "--:--:--"}
    </span>
  );
}

export function Header() {
  const [menuOpen, setMenuOpen] = useState(false);
  const pathname = usePathname();
  const { data: online, isLoading } = useHealth(pathname !== "/opencv");
  const page = navigation.find(
    (item) => pathname === item.href || pathname.startsWith(`${item.href}/`) ||
      (item.href === "/history" && (pathname === "/results" || pathname.startsWith("/results/")))
  );
  const isDetail = page && pathname !== page.href && pathname !== "/results";

  return (
    <header className="sticky top-0 z-30 flex h-16 items-center justify-between gap-1 border-b border-foreground/6 bg-background/70 px-2 backdrop-blur-xl sm:gap-3 sm:px-4 md:px-8">
      <div className="flex min-w-0 items-center gap-1 sm:gap-2">
        {/* Mobile navigation */}
        <Sheet open={menuOpen} onOpenChange={setMenuOpen}>
          <SheetTrigger
            render={
              <Button
                variant="ghost"
                size="icon-lg"
                className="md:hidden"
                aria-label="Open menu"
              />
            }
          >
            <Menu className="h-5 w-5" />
          </SheetTrigger>

          <SheetContent side="left" className="w-72 max-w-[85vw] bg-sidebar p-0">
            <div className="flex h-16 items-center px-5">
              <SheetTitle render={<div />}>
                <Brand />
              </SheetTitle>
            </div>
            <NavLinks onNavigate={() => setMenuOpen(false)} />
            <div className="px-4"><SessionControl onLogout={() => setMenuOpen(false)} /></div>
          </SheetContent>
        </Sheet>

        <div className="md:hidden">
          <Brand compact />
        </div>

        <nav aria-label="Breadcrumb" className="hidden min-w-0 items-center gap-1.5 text-sm md:flex">
          <span className="text-muted-foreground">Control Center</span>
          {page && (
            <>
              <ChevronRight className="size-3.5 text-muted-foreground/60" />
              <span className={isDetail ? "text-muted-foreground" : "font-medium"}>
                {page.name}
              </span>
            </>
          )}
          {isDetail && (
            <>
              <ChevronRight className="size-3.5 text-muted-foreground/60" />
              <span className="truncate font-medium">
                {decodeURIComponent(pathname.split("/").pop() ?? "")}
              </span>
            </>
          )}
        </nav>
      </div>

      <div className="flex shrink-0 items-center gap-1 sm:gap-2.5">
        <ThemeToggle />
        <LiveClock />
        {pathname === "/opencv" ? (
          <StatusPill tone="idle">Local lab</StatusPill>
        ) : isLoading ? (
          <StatusPill tone="idle">Checking…</StatusPill>
        ) : (
          <MachineStatus status={online ? "ONLINE" : "OFFLINE"} compact />
        )}
      </div>
    </header>
  );
}
