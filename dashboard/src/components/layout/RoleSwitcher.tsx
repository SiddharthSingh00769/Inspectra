"use client";

import { usePathname, useRouter } from "next/navigation";
import { Crown, HardHat, LineChart, type LucideIcon } from "lucide-react";

import { Select, SelectContent, SelectItem, SelectTrigger } from "@/components/ui/select";
import { ROLES, roleView, setRole, useRole, type Role } from "@/lib/roles";

const ICONS: Record<Role, LucideIcon> = { operator: HardHat, manager: LineChart, owner: Crown };

/** "View as" dropdown: switches the tabs and home page to what this person needs. */
export function RoleSwitcher() {
  const role = useRole();
  const router = useRouter();
  const pathname = usePathname();
  const view = roleView(role);
  const Icon = ICONS[role];

  const choose = (value: unknown) => {
    const next = ROLES.find((item) => item.id === value)?.id;
    if (!next || next === role) return;
    setRole(next);
    const target = roleView(next);
    // Open the role's home page unless this page is already one of its tabs.
    if (!target.pages.some((page) => pathname === page || pathname.startsWith(`${page}/`))) {
      router.push(target.home);
    }
  };

  return (
    <Select value={role} onValueChange={choose}>
      <SelectTrigger size="sm" aria-label={`Dashboard view: ${view.label}`} title={`View as: ${view.label}`}
        className="gap-1.5 border-foreground/10 text-muted-foreground hover:text-foreground">
        <Icon className="size-4" aria-hidden="true" />
        <span className="hidden text-xs sm:inline">{view.label}</span>
      </SelectTrigger>
      <SelectContent align="end" alignItemWithTrigger={false} className="min-w-60">
        {ROLES.map((item) => {
          const ItemIcon = ICONS[item.id];
          return (
            <SelectItem key={item.id} value={item.id}>
              <span className="flex items-start gap-2 py-0.5">
                <ItemIcon className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
                <span>
                  <span className="block text-sm font-medium">{item.label}</span>
                  <span className="block text-[11px] text-muted-foreground">{item.description}</span>
                </span>
              </span>
            </SelectItem>
          );
        })}
      </SelectContent>
    </Select>
  );
}
