"use client";

import { Server } from "lucide-react";

import { PulseDot } from "@/components/dashboard/StatusPill";
import { useHealth } from "@/hooks/use-inspection";
import { API_URL, USE_MOCKS } from "@/lib/api";

/** Small card at the bottom of the sidebar: which backend, and is it up. */
export function BackendCard() {
  const { data: online, isLoading } = useHealth();
  const host = API_URL.replace(/^https?:\/\//, "") || "This server";

  return (
    <div className="rounded-xl border border-foreground/7 bg-foreground/3 p-3">
      <div className="flex items-center gap-2.5">
        <div className="flex size-8 items-center justify-center rounded-lg bg-foreground/5 ring-1 ring-foreground/10">
          <Server className="size-4 text-muted-foreground" />
        </div>
        <div className="min-w-0 flex-1">
          <p className="text-xs font-medium">
            {USE_MOCKS ? "Mock data" : "Backend API"}
          </p>
          <p className="truncate font-mono text-[10px] text-muted-foreground">
            {USE_MOCKS ? "contracts/mocks" : host}
          </p>
        </div>
        <PulseDot
          tone={isLoading ? "idle" : online ? "online" : "offline"}
          pulse={Boolean(online)}
        />
      </div>
    </div>
  );
}
