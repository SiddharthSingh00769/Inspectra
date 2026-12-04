import { Circle } from "lucide-react";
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
    <div className="flex items-center gap-2" title={label}>
      <Circle
        className={`h-2.5 w-2.5 shrink-0 fill-current ${
          online ? "text-green-500" : "text-red-500"
        }`}
      />
      <span className="text-sm font-medium">
        {compact ? (
          <>
            <span className="sm:hidden">{online ? "Online" : "Offline"}</span>
            <span className="hidden sm:inline">{label}</span>
          </>
        ) : (
          label
        )}
      </span>
    </div>
  );
}
