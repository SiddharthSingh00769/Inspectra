"use client";

import { useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { Box, ExternalLink, Pause, Play } from "lucide-react";

import { DecisionBadge } from "@/components/dashboard/DecisionBadge";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  PHOTO_LAYOUT,
  usePhotoPlayback,
  type PhotoProgress,
  type PlaybackJob,
} from "@/lib/photo-playback";
import { SIM_URL } from "@/lib/simulator";

const FactoryScene = dynamic(
  () => import("@/components/simulator/FactoryScene").then((m) => m.FactoryScene),
  {
    ssr: false,
    loading: () => (
      <div className="flex h-[360px] items-center justify-center rounded-xl bg-muted/50 text-sm text-muted-foreground">
        Loading 3D view…
      </div>
    ),
  }
);

/** What the board on the line is doing, in words. */
function stage(state: string, note: string | undefined, inspecting: boolean, held: boolean): string {
  if (note) return note;
  if (held) return "Not identified: going to the FAIL tray for an operator";
  if (inspecting) return "Comparing with the golden references: waiting for the decision…";
  if (state === "TO_STATION") return "Moving to the inspection station";
  if (state === "TO_SORTER" || state === "AT_SORTER") return "At the sorter";
  if (state === "PASS_EXIT") return "Going to the PASS tray";
  return "Going to the FAIL tray";
}

/**
 * The 3D line that puts each photo through the machine's steps as soon as
 * it is queued: sweep, identification, golden references, region scan,
 * inspection, sorting. No simulator command needed.
 */
export function PhotoLine3D({
  jobs,
  onProgress,
}: {
  jobs: PlaybackJob[];
  onProgress?: (key: string, update: PhotoProgress) => void;
}) {
  const playback = usePhotoPlayback(jobs, onProgress);
  const [paused, setPaused] = useState(false);
  const snapshot = playback.snapshot;
  const board = snapshot?.boards[0] ?? null;
  const last = snapshot?.sorted[snapshot.sorted.length - 1] ?? null;

  function toggle() {
    const next = !paused;
    playback.control(next ? "pause" : "start");
    setPaused(next);
  }

  return (
    <Card className="w-full max-w-4xl overflow-hidden">
      <CardHeader className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
        <CardTitle className="flex items-center gap-2 text-base">
          <Box className="size-4" /> 3D simulation
        </CardTitle>
        <div className="flex items-center gap-2">
          {snapshot && (
            <Badge variant="outline" className="tabular-nums">
              {snapshot.completed} / {snapshot.total_boards} sorted
            </Badge>
          )}
          <Button type="button" size="sm" variant="outline" onClick={toggle}>
            {paused ? <Play className="mr-1 size-4" /> : <Pause className="mr-1 size-4" />}
            {paused ? "Resume" : "Pause"}
          </Button>
          <Link
            href="/simulator"
            className="inline-flex items-center gap-1 text-xs text-primary hover:underline"
          >
            Full view <ExternalLink className="size-3" />
          </Link>
        </div>
      </CardHeader>
      <CardContent className="space-y-2">
        <div className="h-[360px] [&>div]:!h-full">
          <FactoryScene
            layout={PHOTO_LAYOUT}
            liveRef={playback.liveRef}
            preset="overview"
            presetNonce={1}
            showLabels={false}
            simUrl={SIM_URL}
          />
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
          <span>
            {board
              ? `${board.sample_id}: ${stage(board.state, board.note, board.inspecting, board.held)}`
              : last
                ? `${last.sample_id} sorted into the ${last.tray} tray`
                : "Identifying the photo…"}
          </span>
          {board?.decision && <DecisionBadge decision={board.decision} />}
          {!board && last && !last.held && <DecisionBadge decision={last.decision} />}
        </div>
        <p className="text-xs text-muted-foreground">
          Starts by itself for each photo, in the machine&apos;s order: overview
          sweep, identification, the design&apos;s golden references, one capture
          per scan-plan region, inspection, sorting. Each step is a backend call
          made when the line reaches it. The photo stands in for the camera
          (identification and regions come from it); the belt, camera and sorter
          motion is a visualisation, not a hardware run.
        </p>
        {snapshot?.error && <p className="text-xs text-decision-fail">{snapshot.error}</p>}
      </CardContent>
    </Card>
  );
}
