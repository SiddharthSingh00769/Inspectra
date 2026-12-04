import { Card, CardContent } from "@/components/ui/card";
import type { LucideIcon } from "lucide-react";

interface KpiCardProps {
  title: string;
  value: number;
  icon: LucideIcon;
  description: string;
  iconColor: string;
}

export function KpiCard({
  title,
  value,
  icon: Icon,
  description,
  iconColor,
}: KpiCardProps) {
  return (
    <Card>
      <CardContent className="p-4 sm:p-5">
        <div className="flex items-center justify-between">
          <p className="text-sm text-muted-foreground">{title}</p>
          <Icon className={`h-5 w-5 ${iconColor}`} />
        </div>

        <p className="mt-3 text-2xl font-bold sm:text-3xl">{value}</p>

        <p className="mt-1 text-xs text-muted-foreground">
          {description}
        </p>
      </CardContent>
    </Card>
  );
}