import { Circle } from "lucide-react";

interface MachineStatusProps {
  status: "ONLINE" | "OFFLINE";
}

export function MachineStatus({ status }: MachineStatusProps) {
  const online = status === "ONLINE";

  return (
    <div className="flex items-center gap-2">
      <Circle
        className={`h-2.5 w-2.5 fill-current ${
          online ? "text-green-500" : "text-red-500"
        }`}
      />
      <span className="text-sm font-medium">
        {online ? "Machine Online" : "Machine Offline"}
      </span>
    </div>
  );
}