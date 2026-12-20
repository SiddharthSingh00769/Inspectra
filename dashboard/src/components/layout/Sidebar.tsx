import { Cpu } from "lucide-react";
import { NavLinks } from "@/components/layout/NavLinks";
import { BackendCard } from "@/components/layout/BackendCard";
import { SessionControl } from "@/components/layout/SessionControl";

export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <div className={`flex min-w-0 items-center ${compact ? "gap-2 sm:gap-3" : "gap-3"}`}>
      <div className="relative flex size-9 shrink-0 items-center justify-center rounded-xl bg-gradient-to-br from-primary to-chart-2 shadow-lg shadow-primary/25">
        <Cpu className="size-5 text-primary-foreground" />
      </div>
      <div className="leading-tight">
        <span className="block whitespace-nowrap text-lg font-semibold tracking-tight">Inspectra</span>
        <span className={`${compact ? "hidden sm:block" : "block"} whitespace-nowrap text-[10px] tracking-[0.16em] text-muted-foreground uppercase`}>
          PCB Optical AOI
        </span>
      </div>
    </div>
  );
}

/** Desktop sidebar. On small screens the Header shows a menu button instead. */
export function Sidebar({ showBackend = true }: { showBackend?: boolean }) {
  return (
    <aside className="fixed inset-y-0 left-0 z-40 hidden w-64 flex-col border-r border-sidebar-border bg-sidebar/95 backdrop-blur-xl md:flex">
      <div className="flex h-16 items-center px-5">
        <Brand />
      </div>

      <div className="flex-1 overflow-y-auto">
        <NavLinks />
      </div>

      <div className="space-y-3 p-4">
        <SessionControl />
        {showBackend && <BackendCard />}
      </div>
    </aside>
  );
}
