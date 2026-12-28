import { PanelLeftClose, PanelLeftOpen } from "lucide-react";
import { NavLinks } from "@/components/layout/NavLinks";
import { SessionControl } from "@/components/layout/SessionControl";

export function Brand({ compact = false, large = false }: { compact?: boolean; large?: boolean }) {
  // Frame the original transparent PNG around the emblem or the full wordmark.
  return (
    <div
      role="img"
      aria-label="Inspectra"
      className={`bg-transparent bg-[url('/inspectra.png')] bg-no-repeat ${
        compact ? "size-10" : large ? "aspect-[7/2] w-80 max-w-full" : "aspect-[7/2] w-46 min-w-0"
      }`}
      style={{
        backgroundSize: compact ? "465.12% auto" : "119.05% auto",
        backgroundPosition: compact ? "11.46% center" : "54% center",
      }}
    />
  );
}

/** Desktop sidebar. On small screens the Header shows a menu button instead. */
export function Sidebar({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) {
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

      <div className={collapsed ? "p-2" : "p-4"}>
        <SessionControl compact={collapsed} />
      </div>
    </aside>
  );
}
