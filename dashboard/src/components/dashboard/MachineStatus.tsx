import { StatusPill } from "@/components/dashboard/StatusPill";
import type { MachineState } from "@/types/dashboard";

interface MachineStatusProps {
  status: MachineState;
  /** Shorter label for small screens. */
  compact?: boolean;
}

export function MachineStatus({ status, compact = false }: MachineStatusProps) {
  const online = status === "ONLINE";
  const label = online ? "Machine Online" : "Machine Offline";

  return (
    <StatusPill tone={online ? "online" : "offline"}>
      {compact ? (
        <>
          <span className="sm:hidden">{online ? "Online" : "Offline"}</span>
          <span className="hidden sm:inline">{label}</span>
        </>
      ) : (
        label
      )}
    </StatusPill>
  );
}
