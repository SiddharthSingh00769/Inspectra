import { Bell } from "lucide-react";
import { MachineStatus } from "@/components/dashboard/MachineStatus";

export function Header() {
  return (
    <header className="flex h-16 items-center justify-between border-b bg-white px-6">
      <div>
        <p className="text-sm font-medium">Inspection Control Center</p>
        <p className="text-xs text-muted-foreground">
          PCB Optical Inspection System
        </p>
      </div>

      <div className="flex items-center gap-5">
        <MachineStatus status="ONLINE" />
        <Bell className="h-5 w-5 text-gray-500" />
        <div className="flex h-9 w-9 items-center justify-center rounded-full bg-blue-100 font-semibold text-blue-700">
          OP
        </div>
      </div>
    </header>
  );
}