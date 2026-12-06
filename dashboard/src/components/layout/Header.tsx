"use client";

import { useState } from "react";
import { Menu } from "lucide-react";

import { Brand } from "@/components/layout/Sidebar";
import { NavLinks } from "@/components/layout/NavLinks";
import { MachineStatus } from "@/components/dashboard/MachineStatus";
import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { useHealth } from "@/hooks/use-inspection";

export function Header() {
  const [menuOpen, setMenuOpen] = useState(false);
  const { data: online, isLoading } = useHealth();

  return (
    <header className="sticky top-0 z-30 flex h-16 items-center justify-between gap-3 border-b border-border/80 bg-background/85 px-4 backdrop-blur-md md:px-6">
      <div className="flex min-w-0 items-center gap-2">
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
            <div className="flex h-16 items-center border-b px-6">
              <SheetTitle render={<div />}>
                <Brand />
              </SheetTitle>
            </div>
            <NavLinks onNavigate={() => setMenuOpen(false)} />
          </SheetContent>
        </Sheet>

        <div className="md:hidden">
          <Brand />
        </div>

        <div className="hidden min-w-0 md:block">
          <p className="truncate text-sm font-medium">Inspection Control Center</p>
          <p className="truncate text-xs text-muted-foreground">
            PCB Optical Inspection System
          </p>
        </div>
      </div>

      {isLoading ? (
        <span className="text-xs text-muted-foreground">Checking…</span>
      ) : (
        <MachineStatus status={online ? "ONLINE" : "OFFLINE"} compact />
      )}
    </header>
  );
}
