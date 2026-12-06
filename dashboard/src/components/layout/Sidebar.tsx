import { Cpu } from "lucide-react";
import { NavLinks } from "@/components/layout/NavLinks";

export function Brand() {
  return (
    <div className="flex items-center gap-3">
      <Cpu className="h-7 w-7 text-primary" />
      <span className="text-xl font-bold tracking-tight">Inspectra</span>
    </div>
  );
}

/** Desktop sidebar. On small screens the Header shows a menu button instead. */
export function Sidebar() {
  return (
    <aside className="fixed inset-y-0 left-0 z-40 hidden w-64 flex-col border-r border-sidebar-border bg-sidebar md:flex">
      <div className="flex h-16 items-center border-b border-sidebar-border px-6">
        <Brand />
      </div>

      <div className="flex-1 overflow-y-auto">
        <NavLinks />
      </div>

      <div className="border-t border-sidebar-border px-6 py-5 text-xs text-muted-foreground">
        Inspectra · Handle. Inspect. Trust.
      </div>
    </aside>
  );
}
