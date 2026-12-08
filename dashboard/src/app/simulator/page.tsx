"use client";

import { Suspense, useEffect, useMemo, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Box, Boxes, Camera, CheckCircle2, Eye, Fingerprint, Pause, Play, Tags, XCircle } from "lucide-react";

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
  type SimIdentification,
  type SimLayout,
  type SimSnapshot,
} from "@/lib/simulator";
import { getInspections } from "@/lib/api";
import { usePhotoPlayback, type PlaybackJob } from "@/lib/photo-playback";

const FactoryScene = dynamic(
  () => import("@/components/simulator/FactoryScene").then((m) => m.FactoryScene),
  {
    ssr: false,
    loading: () => (
      <div className="flex h-[460px] items-center justify-center rounded-xl bg-muted/50 text-sm text-muted-foreground sm:h-[560px]">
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

/** Where a board is in the line, including the identification stage. */
function stageLabel(board: SimBoard): string {
  if (board.note) return board.note;
  if (board.held) return "Held: not identified";
  if (board.inspecting) return "Inspecting…";
  if (board.state === "SCANNING" && board.camera?.stage === "overview") {
    return board.identification?.status === "identifying" ? "Identifying…" : "Overview sweep";
  }
  if (board.state === "SCANNING") return "Scanning regions";
  return STAGE_LABELS[board.state];
}

const RESULT_STYLES: Record<NonNullable<SimIdentification["result"]>, string> = {
  MATCH: "border-decision-pass/30 bg-decision-pass/12 text-decision-pass",
  UNCERTAIN: "border-decision-review/30 bg-decision-review/12 text-decision-review",
  UNKNOWN: "border-violet-400/30 bg-violet-400/12 text-violet-300",
};

/** The station's latest identification: sweeping, identifying, or its result. */
function IdentificationCard({ board }: { board: SimBoard | null }) {
  const identification = board?.identification ?? null;

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Fingerprint className="size-4" /> Identification
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        {!board || !identification ? (
          <p className="text-muted-foreground">
            Each board arrives without its design. The camera sweeps it, then the
            backend matches it against the registered designs.
          </p>
        ) : (
          <>
            <div className="flex items-center justify-between gap-2">
              <span className="font-medium">{board.sample_id}</span>
              {identification.result ? (
                <span
                  className={`inline-flex h-6 items-center rounded-full border px-2.5 text-[11px] font-semibold tracking-wide ${RESULT_STYLES[identification.result]}`}
                >
                  {identification.result}
                </span>
              ) : (
                <Badge variant="outline">
                  {identification.status === "identifying" ? "Identifying…" : "Sweeping…"}
                </Badge>
              )}
            </div>
            {identification.status === "sweeping" && board.camera && (
              <p className="text-xs text-muted-foreground">
                Overview frame {board.camera.overview_frames.length + 1}: the sweep stops
                at the board&apos;s far edge.
              </p>
            )}
            {identification.width_mm != null && identification.height_mm != null && (
              <p className="text-xs text-muted-foreground tabular-nums">
                Measured {identification.width_mm.toFixed(2)} × {identification.height_mm.toFixed(2)} mm
                {identification.confidence != null &&
                  ` · score ${(identification.confidence * 100).toFixed(0)}%`}
              </p>
            )}
            {identification.board_id && (
              <p>
                Design <span className="font-medium">{identification.board_id}</span>: its
                golden references and scan plan are used.
              </p>
            )}
            {identification.result && identification.result !== "MATCH" && (
              <p className="text-xs text-decision-review">
                Not inspected: no golden reference is guessed. The board goes to
                the FAIL tray for an operator.
              </p>
            )}
            {identification.reasons.slice(0, 2).map((reason) => (
              <p key={reason} className="text-xs text-muted-foreground">
                {reason}
              </p>
            ))}
          </>
        )}
      </CardContent>
    </Card>
  );
}

function NotRunning({ simUrl }: { simUrl: string }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>No simulator running: showing photo inspections</CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          Each photo inspected on the Inspect page plays here automatically:
          its board, its design&apos;s scan regions and the backend&apos;s real
          decision. To run the full simulated line instead, start the simulator
          in 3D mode; this page switches to it automatically ({simUrl}).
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
        description="Live model of the MVP prototype: one board at a time is detected, swept by the X-axis camera to identify its design, scanned region by region, inspected by the real backend and sorted."
      />
      {/* Reads ?sim= from the URL, so it renders in the browser. */}
      <Suspense fallback={<p className="text-sm text-muted-foreground">Connecting…</p>}>
        <SimulatorContent />
      </Suspense>
    </div>
  );
}

function SimulatorContent() {
  const params = useSearchParams();
  const simUrl = simulatorUrl(params.get("sim"));
  const live = useSimulatorFeed(simUrl);
  // Give the simulator a moment to answer before falling back.
  const [waited, setWaited] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setWaited(true), 1500);
    return () => clearTimeout(timer);
  }, []);

  if (live.connected || live.snapshot) {
    return <SimulatorFeedView feed={live} simUrl={simUrl} source="simulator" />;
  }
  if (!waited) {
    return <p className="text-sm text-muted-foreground">Connecting…</p>;
  }
  return <PhotoPlaybackContent simUrl={simUrl} inspectionId={params.get("inspection")} />;
}

/**
 * Without a simulator: plays ?inspection=<id>, else the latest
 * inspection, then every inspection created while the page is open.
 */
function PhotoPlaybackContent({ simUrl, inspectionId }: { simUrl: string; inspectionId: string | null }) {
  const [jobs, setJobs] = useState<PlaybackJob[]>(
    inspectionId ? [{ kind: "replay", key: inspectionId, inspectionId }] : []
  );

  useEffect(() => {
    let cancelled = false;
    const openedAt = Date.now();
    let first = true;

    async function poll() {
      try {
        const history = await getInspections();
        if (cancelled) return;
        const list = [...history.inspections].sort((a, b) => a.created_at.localeCompare(b.created_at));
        const fresh = list.filter((item) => Date.parse(item.created_at) >= openedAt - 2000);
        const latest = list[list.length - 1];
        const picked = first && !inspectionId && fresh.length === 0 && latest ? [latest] : fresh;
        first = false;
        if (picked.length === 0) return;
        setJobs((current) => {
          const known = new Set(current.map((job) => job.key));
          const added = picked
            .filter((item) => !known.has(item.inspection_id))
            .map((item): PlaybackJob => ({
              kind: "replay",
              key: item.inspection_id,
              inspectionId: item.inspection_id,
            }));
          return added.length ? [...current, ...added] : current;
        });
      } catch {
        // Backend not reachable: try again.
      }
    }

    poll();
    const timer = setInterval(poll, 3000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [inspectionId]);

  const playback = usePhotoPlayback(jobs);

  if (jobs.length === 0 || !playback.snapshot) return <NotRunning simUrl={simUrl} />;
  return (
    <>
      <p className="text-sm text-muted-foreground">
        Replay: no simulator is running, so inspections that already ran are
        shown again on the line, step by step (sweep, identification, golden
        references, region scan, decision). Photos inspected on the Inspect
        page go through these steps live there. The belt and camera motion is a
        visualisation, not a hardware run.
      </p>
      <SimulatorFeedView
        feed={playback}
        simUrl={simUrl}
        source="photo"
        previewUrl={playback.previewUrl}
        onAction={(action) => playback.control(action)}
      />
    </>
  );
}

function SimulatorFeedView({
  feed,
  simUrl,
  source,
  previewUrl,
  onAction,
}: {
  feed: ReturnType<typeof useSimulatorFeed>;
  simUrl: string;
  source: "simulator" | "photo";
  previewUrl?: string | null;
  onAction?: (action: "start" | "pause") => void;
}) {
  const { snapshot, liveRef, connected } = feed;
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
      const action = current.paused ? "start" : "pause";
      if (onAction) onAction(action);
      else await sendSimulatorAction(action, simUrl);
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
          source={source}
          previewUrl={previewUrl ?? (snapshot.capture_count > 0 ? `${simUrl}/preview.png?c=${snapshot.capture_count}` : null)}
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
  source,
  previewUrl,
}: {
  simUrl: string;
  source: "simulator" | "photo";
  previewUrl: string | null;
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
  // The board whose identification to show: the one at the station, else
  // the most recent one on the belt that has been identified.
  const identifiedBoard =
    (scanning?.identification ? scanning : null) ??
    [...snapshot.boards].reverse().find((b) => b.identification) ??
    null;
  const sweeping = scanning?.camera?.stage === "overview";
  const finished = snapshot.state === "COMPLETE" || snapshot.state === "ERROR";
  const recent = [...snapshot.sorted].reverse().slice(0, 8);

  return (
    <>
      <div className={`grid grid-cols-2 gap-3 sm:gap-4 ${snapshot.identify ? "xl:grid-cols-5" : "xl:grid-cols-4"}`}>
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
        <KpiCard title="Review" value={snapshot.review_count} icon={Eye} tone="review" description="Inspected, sent for an operator" />
        {snapshot.identify && (
          <KpiCard
            title="Identified"
            value={snapshot.identified_count}
            icon={Fingerprint}
            tone="violet"
            description={`${snapshot.held_count} held: design not identified`}
          />
        )}
      </div>

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_320px]">
        <Card className="overflow-hidden">
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="flex flex-wrap items-center gap-2">
              <StatusPill tone={connected ? "online" : "offline"}>
                {source === "photo" ? "Replay" : connected ? "Live" : "Disconnected"}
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
              violet = identification sweep or held (not identified), blue =
              region scan, green = PASS, amber = REVIEW, red = FAIL.
            </p>
            {(actionError || snapshot.error) && (
              <p className="text-sm text-decision-fail">{actionError || snapshot.error}</p>
            )}
          </CardContent>
        </Card>

        <div className="space-y-4">
          {snapshot.identify && <IdentificationCard board={identifiedBoard} />}
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <Camera className="size-4" /> Camera
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="flex justify-center rounded-xl border border-foreground/7 bg-muted/70 p-2">
                {previewUrl ? (
                  // Latest frame: the simulator's (a changing query string
                  // fetches the new one after each capture) or the region
                  // image cut from the photo.
                  // eslint-disable-next-line @next/next/no-img-element
                  <img
                    src={previewUrl}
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
                      {sweeping
                        ? `sweep frame ${scanning.camera.overview_frames.length}`
                        : `region ${scanning.camera.captured} / ${scanning.camera.total ?? "?"}`}
                    </span>
                  </div>
                  {sweeping ? (
                    <p className="text-xs text-violet-300">
                      Overview sweep: the machine does not know this board&apos;s design yet.
                    </p>
                  ) : (
                    <Progress
                      value={(scanning.camera.captured / (scanning.camera.total || 1)) * 100}
                      aria-label="Regions captured"
                    />
                  )}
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
                        <span className="font-medium">
                          {board.sample_id}
                          {board.identification?.board_id && (
                            <span className="ml-1.5 text-xs font-normal text-muted-foreground">
                              → {board.identification.board_id}
                            </span>
                          )}
                        </span>
                        <span className="flex items-center gap-2 text-xs text-muted-foreground">
                          {stageLabel(board)}
                          {board.decision && !board.held && <DecisionBadge decision={board.decision} />}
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
                      {item.inspection_id ? (
                        <Link
                          href={`/results/${item.inspection_id}`}
                          className="font-medium text-primary hover:underline"
                        >
                          {item.sample_id}
                          {item.identified_as && (
                            <span className="ml-1.5 text-xs font-normal text-muted-foreground">
                              {item.identified_as}
                            </span>
                          )}
                        </Link>
                      ) : (
                        <span className="font-medium">{item.sample_id}</span>
                      )}
                      <span className="flex items-center gap-2 text-xs text-muted-foreground">
                        {item.tray} tray
                        {item.held ? (
                          <span className="inline-flex h-6 items-center rounded-full border border-violet-400/30 bg-violet-400/12 px-2.5 text-[11px] font-semibold tracking-wide text-violet-300">
                            HELD
                          </span>
                        ) : (
                          <DecisionBadge decision={item.decision} />
                        )}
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
