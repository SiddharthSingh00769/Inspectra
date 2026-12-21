"use client";

import { LogOut, UserRound } from "lucide-react";
import { useRouter } from "next/navigation";
import { logout, roleView, useRole } from "@/lib/roles";
import { Button } from "@/components/ui/button";

export function SessionControl({ onLogout, compact }: { onLogout?: () => void; compact?: boolean }) {
  const role = useRole();
  const router = useRouter();
  if (compact) return <Button variant="ghost" aria-label="Log out" title={roleView(role).label + " · Log out"} className="w-full" onClick={() => { logout(); router.replace("/login"); }}><LogOut /></Button>;
  return (
    <div className="rounded-xl border border-foreground/7 bg-foreground/3 p-3">
      <div className="flex items-center gap-2 text-xs text-muted-foreground">
        <UserRound className="size-4" aria-hidden="true" />
        <span>Signed in as</span>
      </div>
      <p className="mt-1 text-sm font-medium">{roleView(role).label}</p>
      <Button variant="outline" size="sm" className="mt-3 w-full justify-start gap-2" onClick={() => {
        logout();
        onLogout?.();
        router.replace("/login");
      }}><LogOut className="size-4" aria-hidden="true" /> Log out</Button>
    </div>
  );
}
