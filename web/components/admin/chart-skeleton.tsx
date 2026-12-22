import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";

/**
 * Shown while a chart's code (recharts) downloads. Same box as ChartCard in its loading state
 * (title line 26px + a 224px chart area), so nothing moves when the chart arrives: CLS stays 0.
 */
export function ChartCardSkeleton({ className }: { className?: string }) {
  return (
    <Card className={className} aria-hidden>
      <CardHeader>
        <Skeleton className="h-6.5 w-40" />
      </CardHeader>
      <CardContent>
        <Skeleton className="h-56 w-full" />
      </CardContent>
    </Card>
  );
}
