import { Badge } from "@/components/ui/badge";
import type { Decision } from "@/types/inspection";

const styles: Record<Decision, string> = {
  PASS: "bg-green-100 text-green-700 hover:bg-green-100",
  FAIL: "bg-red-100 text-red-700 hover:bg-red-100",
  REVIEW: "bg-amber-100 text-amber-700 hover:bg-amber-100",
};

export function DecisionBadge({ decision }: { decision: Decision }) {
  return (
    <Badge className={styles[decision]}>
      {decision}
    </Badge>
  );
}