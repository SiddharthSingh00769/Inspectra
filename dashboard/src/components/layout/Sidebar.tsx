import { Cpu, PanelLeftClose, PanelLeftOpen } from "lucide-react";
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
        <span className={`${compact ? "hidden sm:block" : "block"} whitespace-nowrap text-xs tracking-[0.16em] text-muted-foreground uppercase`}>
          PCB Optical AOI
        </span>
      </div>
    </div>
  );
}

/** Desktop sidebar. On small screens the Header shows a menu button instead. */
export function Sidebar({ showBackend = true, collapsed, onToggle }: { showBackend?: boolean; collapsed: boolean; onToggle: () => void }) {
  const Toggle = collapsed ? PanelLeftOpen : PanelLeftClose;
  return (
    <aside className="fixed inset-y-0 left-0 z-40 hidden flex-col border-r border-sidebar-border bg-sidebar/95 backdrop-blur-xl lg:flex" style={{ width: collapsed ? "4rem" : "16rem" }}>
      <div className="flex h-16 items-center justify-between px-3">
        {!collapsed && <Brand />}
        <button aria-expanded={!collapsed} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} onClick={onToggle} className="grid size-10 shrink-0 place-items-center rounded-lg text-muted-foreground hover:bg-accent hover:text-foreground"><Toggle size={20}/></button>
      </div>

      <div className="flex-1 overflow-y-auto">
        <NavLinks collapsed={collapsed} />
      </div>

      <div className={collapsed ? "p-2" : "space-y-3 p-4"}>
        <SessionControl compact={collapsed} />
        {!collapsed && showBackend && <BackendCard />}
      </div>
    </aside>
  );
}
