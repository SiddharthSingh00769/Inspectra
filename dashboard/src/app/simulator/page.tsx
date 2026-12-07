"use client";

import { Suspense, useMemo, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Box, Boxes, Camera, CheckCircle2, Eye, Pause, Play, Tags, XCircle } from "lucide-react";

import { PageHeader } from "@/components/dashboard/QueryState";
import { KpiCard } from "@/components/dashboard/KpiCard";
import { StatusPill } from "@/components/dashboard/StatusPill";
import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import type { ScenePreset } from "@/components/simulator/FactoryScene";
import {
  sendSimulatorAction,
  simulatorUrl,
  useSimulatorFeed,
  type SimBoard,
  type SimLayout,
  type SimSnapshot,
} from "@/lib/simulator";

const FactoryScene = dynamic(
  () => import("@/components/simulator/FactoryScene").then((m) => m.FactoryScene),
  {
    ssr: false,
    loading: () => (
      <div className="flex h-[460px] items-center justify-center rounded-xl bg-black/30 text-sm text-muted-foreground sm:h-[560px]">
        Loading 3D view…
      </div>
    ),
  }
);

const PRESETS: { value: ScenePreset; label: string }[] = [
  { value: "overview", label: "Whole line" },
  { value: "station", label: "Inspection station" },
  { value: "sorter", label: "Sorter" },
];

const STAGE_LABELS: Record<SimBoard["state"], string> = {
  TO_STATION: "Moving to station",
  SCANNING: "Scanning",
  TO_SORTER: "To sorter",
  AT_SORTER: "Waiting for decision",
  PASS_EXIT: "Passing",
  REJECTING: "Rejecting",
  REJECTED: "In FAIL tray",
  CONFIRMING: "Confirming",
};

function NotRunning({ simUrl }: { simUrl: string }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>The simulator is not running</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          Start the backend, then run the simulator in 3D mode from the project
          folder. This page connects to it automatically at {simUrl}.
        </p>
        <pre className="overflow-x-auto rounded-md bg-muted p-3 font-mono text-xs">
          .\.venv\Scripts\python -m sim visual --view 3d --boards 6
        </pre>
      </CardContent>
    </Card>
  );
}

export default function SimulatorPage() {
  return (
    <div className="space-y-6">
      <PageHeader
        icon={Box}
        title="Simulator 3D"
        description="Live model of the MVP prototype: one board at a time is detected, scanned by the X-axis camera, inspected by the real backend and sorted."
      />
      {/* Reads ?sim= from the URL, so it renders in the browser. */}
      <Suspense fallback={<p className="text-sm text-muted-foreground">Connecting…</p>}>
        <SimulatorContent />
      </Suspense>
    </div>
  );
}

function SimulatorContent() {
  const simUrl = simulatorUrl(useSearchParams().get("sim"));
  const { snapshot, liveRef, connected } = useSimulatorFeed(simUrl);
  const [preset, setPreset] = useState<ScenePreset>("overview");
  const [presetNonce, setPresetNonce] = useState(0);
  const [actionError, setActionError] = useState<string | null>(null);
  const [showLabels, setShowLabels] = useState(true);

  // Rebuild the scene only when the machine layout really changes.
  const layoutKey = snapshot ? JSON.stringify(snapshot.layout) : null;
  const layout = useMemo<SimLayout | null>(
    () => (layoutKey ? (JSON.parse(layoutKey) as SimLayout) : null),
    [layoutKey]
  );

  async function toggleRun(current: SimSnapshot) {
    setActionError(null);
    try {
      await sendSimulatorAction(current.paused ? "start" : "pause", simUrl);
    } catch (error) {
      setActionError(error instanceof Error ? error.message : "Simulator did not respond");
    }
  }

  function choosePreset(value: ScenePreset) {
    setPreset(value);
    setPresetNonce((n) => n + 1);
  }

  return (
    <>
      {!snapshot || !layout ? (
        connected ? (
          <p className="text-sm text-muted-foreground">Waiting for the simulator…</p>
        ) : (
          <NotRunning simUrl={simUrl} />
        )
      ) : (
        <SimulatorView
          snapshot={snapshot}
          layout={layout}
          liveRef={liveRef}
          connected={connected}
          preset={preset}
          presetNonce={presetNonce}
          onPreset={choosePreset}
          onToggle={() => toggleRun(snapshot)}
          actionError={actionError}
          showLabels={showLabels}
          onToggleLabels={() => setShowLabels((value) => !value)}
          simUrl={simUrl}
        />
      )}
    </>
  );
}

function SimulatorView({
  snapshot,
  layout,
  liveRef,
  connected,
  preset,
  presetNonce,
  onPreset,
  onToggle,
  actionError,
  showLabels,
  onToggleLabels,
  simUrl,
}: {
  simUrl: string;
  snapshot: SimSnapshot;
  layout: SimLayout;
  liveRef: ReturnType<typeof useSimulatorFeed>["liveRef"];
  connected: boolean;
  preset: ScenePreset;
  presetNonce: number;
  onPreset: (value: ScenePreset) => void;
  onToggle: () => void;
  actionError: string | null;
  showLabels: boolean;
  onToggleLabels: () => void;
}) {
  const scanning = snapshot.boards.find((b) => b.state === "SCANNING") ?? null;
  const finished = snapshot.state === "COMPLETE" || snapshot.state === "ERROR";
  const recent = [...snapshot.sorted].reverse().slice(0, 8);

  return (
    <>
      <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
        <KpiCard
          title="Processed"
          value={snapshot.completed}
          icon={Boxes}
          tone="primary"
          share={snapshot.total_boards > 0 ? (snapshot.completed / snapshot.total_boards) * 100 : 0}
          description={`of ${snapshot.total_boards} boards in this run`}
        />
        <KpiCard title="PASS tray" value={snapshot.pass_count} icon={CheckCircle2} tone="pass" description="Sorted as good" />
        <KpiCard title="FAIL tray" value={snapshot.fail_count} icon={XCircle} tone="fail" description="Rejected by the servo" />
        <KpiCard title="Review" value={snapshot.review_count} icon={Eye} tone="review" description="Sent for an operator" />
      </div>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_320px]">
        <Card className="overflow-hidden">
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex flex-wrap items-center gap-2">
              <StatusPill tone={connected ? "online" : "offline"}>
                {connected ? "Live" : "Disconnected"}
              </StatusPill>
              <Badge variant="outline">
                Belt {snapshot.belt_running && !snapshot.paused ? "moving" : "stopped"}
              </Badge>
              <Badge variant="outline" className="tabular-nums">
                t = {snapshot.clock_s.toFixed(1)} s
              </Badge>
              {snapshot.state === "COMPLETE" && <Badge>Run complete</Badge>}
              {snapshot.state === "ERROR" && (
                <Badge className="bg-decision-fail text-background">Error</Badge>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex gap-1" role="group" aria-label="Camera view">
                {PRESETS.map((item) => (
                  <Button
                    key={item.value}
                    type="button"
                    size="sm"
                    variant={preset === item.value ? "default" : "outline"}
                    aria-pressed={preset === item.value}
                    onClick={() => onPreset(item.value)}
                  >
                    {item.label}
                  </Button>
                ))}
              </div>
              <Button
                type="button"
                size="sm"
                variant={showLabels ? "default" : "outline"}
                aria-pressed={showLabels}
                onClick={onToggleLabels}
              >
                <Tags className="mr-1 size-4" /> Labels
              </Button>
              <Button
                type="button"
                size="sm"
                onClick={onToggle}
                disabled={!connected || finished}
              >
                {snapshot.paused ? (
                  <>
                    <Play className="mr-1 size-4" /> {snapshot.clock_s > 0 ? "Resume" : "Start"}
                  </>
                ) : (
                  <>
                    <Pause className="mr-1 size-4" /> Pause
                  </>
                )}
              </Button>
            </div>
          </CardHeader>
          <CardContent className="space-y-2">
            <FactoryScene
              layout={layout}
              liveRef={liveRef}
              preset={preset}
              presetNonce={presetNonce}
              showLabels={showLabels}
              simUrl={simUrl}
            />
            <p className="text-xs text-muted-foreground">
              Drag to orbit, scroll to zoom, right-drag to pan. Board outlines:
              blue = being scanned, green = PASS, amber = REVIEW, red = FAIL.
            </p>
            {(actionError || snapshot.error) && (
              <p className="text-sm text-decision-fail">{actionError || snapshot.error}</p>
            )}
          </CardContent>
        </Card>

        <div className="space-y-4">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Camera className="size-4" /> Camera
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="flex justify-center rounded-xl border border-white/7 bg-black/40 p-2">
                {snapshot.capture_count > 0 ? (
                  // Latest frame from the simulator; a changing query string
                  // fetches the new one after each capture.
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={`${simUrl}/preview.png?c=${snapshot.capture_count}`}
                    alt="Latest camera frame"
                    className="h-44 w-auto rounded"
                  />
                ) : (
                  <p className="py-16 text-xs text-muted-foreground">No frame yet</p>
                )}
              </div>
              {scanning?.camera ? (
                <div className="space-y-1.5">
                  <div className="flex justify-between text-sm">
                    <span className="font-medium">{scanning.sample_id}</span>
                    <span className="tabular-nums text-muted-foreground">
                      region {scanning.camera.captured} / {scanning.camera.total}
                    </span>
                  </div>
                  <Progress
                    value={(scanning.camera.captured / scanning.camera.total) * 100}
                    aria-label="Regions captured"
                  />
                  <p className="text-xs text-muted-foreground">
                    Belt overshoot {scanning.overshoot_mm.toFixed(2)} mm
                  </p>
                </div>
              ) : (
                <p className="text-sm text-muted-foreground">Camera idle</p>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="text-base">On the belt</CardTitle>
            </CardHeader>
            <CardContent>
              {snapshot.boards.length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  {finished ? "All boards sorted." : "No boards yet."}
                </p>
              ) : (
                <ul className="space-y-2">
                  {[...snapshot.boards]
                    .sort((a, b) => b.x_mm - a.x_mm)
                    .map((board) => (
                      <li key={board.sample_id} className="flex items-center justify-between gap-2 text-sm">
                        <span className="font-medium">{board.sample_id}</span>
                        <span className="flex items-center gap-2 text-xs text-muted-foreground">
                          {board.inspecting ? "Inspecting…" : STAGE_LABELS[board.state]}
                          {board.decision && <DecisionBadge decision={board.decision} />}
                        </span>
                      </li>
                    ))}
                </ul>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="text-base">Latest results</CardTitle>
            </CardHeader>
            <CardContent>
              {recent.length === 0 ? (
                <p className="text-sm text-muted-foreground">No board sorted yet.</p>
              ) : (
                <ul className="space-y-2">
                  {recent.map((item) => (
                    <li key={item.sample_id} className="flex items-center justify-between gap-2 text-sm">
                      <Link
                        href={`/results/${item.inspection_id}`}
                        className="font-medium text-primary hover:underline"
                      >
                        {item.sample_id}
                      </Link>
                      <span className="flex items-center gap-2 text-xs text-muted-foreground">
                        {item.tray} tray
                        <DecisionBadge decision={item.decision} />
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </>
  );
}
