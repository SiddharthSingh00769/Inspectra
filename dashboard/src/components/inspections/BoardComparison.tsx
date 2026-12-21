"use client";

/* eslint-disable @next/next/no-img-element -- runtime URLs served by the inspection API */
import { useEffect, useRef, useState } from "react";
import { Columns2, Flame, GripVertical, Layers, RotateCcw } from "lucide-react";
import { Term } from "@/components/dashboard/Term";
import { formatLabel } from "@/components/dashboard/QueryState";
import { useBoards } from "@/hooks/use-inspection";
import { resolveImageUrl } from "@/lib/api";
import type { InspectionDetail } from "@/types/inspection";
import { zoomStyle } from "./zoom";

const modes = [
  ["Side by side", Columns2], ["Slider", GripVertical],
  ["Overlay", Layers], ["Heatmap", Flame],
] as const;
type Mode = typeof modes[number][0];

function HeatLayer({ png, width, height, step }: {
  png: string; width: number; height: number; step: number;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext("2d");
    if (!canvas || !ctx) return;
    const image = new Image();
    image.onload = () => {
      canvas.width = image.width;
      canvas.height = image.height;
      canvas.style.width = image.width * step / width * 100 + "%";
      canvas.style.height = image.height * step / height * 100 + "%";
      ctx.drawImage(image, 0, 0);
      const pixels = ctx.getImageData(0, 0, image.width, image.height);
      for (let i = 0; i < pixels.data.length; i += 4) {
        const value = pixels.data[i];
        pixels.data[i] = 255;
        pixels.data[i + 1] = 245 - value;
        pixels.data[i + 2] = 0;
        pixels.data[i + 3] = value ? 230 : 0;
      }
      ctx.putImageData(pixels, 0, 0);
    };
    image.onerror = () => setFailed(true);
    image.src = "data:image/png;base64," + png;
    return () => { image.onload = image.onerror = null; };
  }, [png, width, height, step]);
  return failed ? <span className="absolute inset-0 grid place-items-center bg-black/80 text-white">Heatmap unavailable</span>
    : <canvas ref={ref} aria-label="OpenCV difference strength" className="absolute top-0 left-0 max-w-none"/>;
}

export function BoardComparison({ inspection, imageUrl }: { inspection: InspectionDetail; imageUrl: string }) {
  const boards = useBoards({ cloud: true });
  const [mode, setMode] = useState<Mode>("Side by side");
  const [position, setPosition] = useState(50);
  const [opacity, setOpacity] = useState(50);
  const [selected, select] = useState<number | null>(null);
  const [failed, setFailed] = useState<string[]>([]);
  const board = boards.data?.boards.find(b => b.board_id === inspection.board_id &&
    Date.parse(b.created_at) <= Date.parse(inspection.created_at));
  const url = board?.golden?.board_image_url;
  const golden = url && !failed.includes(url) ? url : undefined;
  const preview = inspection.comparison_preview;
  const cv = inspection.cv_candidates ?? [];
  const heat = preview?.heatmap_png;
  const canBlend = !!golden && preview?.aligned !== false;
  const available = (name: Mode) => name === "Side by side" ||
    (name === "Heatmap" ? !!heat || cv.length > 0 : canBlend);
  const view = available(mode) ? mode : "Side by side";
  const width = inspection.stitched_image?.width_px || inspection.regions[0]?.width_px;
  const height = inspection.stitched_image?.height_px || inspection.regions[0]?.height_px;
  if (failed.includes(imageUrl)) return <p role="alert">Inspection image unavailable.</p>;
  if (!width || !height) return <img className="mx-auto max-h-[75vh]" src={resolveImageUrl(imageUrl)} alt="Inspected board"/>;

  const markers = [
    ...inspection.defects.map((item, i) => ({
      box: preview?.ai_boxes?.[i] ?? item.bbox, source: "AI",
      detail: formatLabel(item.class) + " · " + Math.round(item.confidence * 100) + "% confidence",
    })),
    ...cv.map(item => ({
      box: item.bbox_px, source: "CV",
      detail: "Visual difference · " + item.area_px + " px²",
    })),
  ];
  const active = selected == null ? null : markers[selected];
  const zoom = zoomStyle(active?.box, width, height);
  const isSlider = view === "Slider";
  const isHeat = view === "Heatmap";
  const split = view === "Side by side" && !!golden;
  function bounds([x, y, r, b]: number[]) {
    return { left: x / width * 100 + "%", top: y / height * 100 + "%",
      width: (r - x) / width * 100 + "%", height: (b - y) / height * 100 + "%" };
  }
  function layer(src: string, reference: boolean) {
    return <div className="absolute inset-0" style={zoom}>
      <img src={resolveImageUrl(src)} alt={reference ? "Golden reference" : "Annotated inspection"}
        onError={() => setFailed(old => [...old, src])}
        className={"absolute inset-0 h-full w-full " + (isHeat ? "opacity-50 grayscale" : "")}/>
      {isHeat && (heat
        ? <HeatLayer png={heat} width={width} height={height} step={preview?.step ?? 1}/>
        : cv.map((item, i) => <div key={i} className="absolute" style={{ ...bounds(item.bbox_px),
          backgroundColor: "rgba(255," + Math.round(245 - item.confidence * 245) + ",0,.75)" }}/>))}
      {!reference && !isSlider && markers.map(({ box, detail, source }, i) => (
        <button key={i} title={detail} aria-label={"Locate " + source + " " + (i+1) + " " + detail}
          aria-pressed={selected === i} onClick={() => select(selected === i ? null : i)}
          className={"absolute min-h-2 min-w-2 cursor-zoom-in rounded-sm focus-visible:ring-2 focus-visible:ring-white " +
            (selected === i ? "z-10 border-2 border-white ring-2 ring-cyan-400" : isHeat ? "" :
              source === "CV" ? "border-2 border-yellow-300" : "border-2 border-red-500")}
          style={bounds(box)}>
          {!isHeat && (!active || selected === i) && markers.length <= 25 &&
            <span className="absolute -top-1 -left-1 grid size-5 place-items-center rounded-full bg-black text-xs font-bold text-white ring-1">{i+1}</span>}
        </button>
      ))}
    </div>;
  }
  const frame = "relative overflow-hidden rounded-xl bg-black";
  const size = { aspectRatio: width + "/" + height, maxWidth: 75 * width / height + "vh" };
  return <div className="space-y-4">
    <div className="relative flex flex-wrap items-center justify-between gap-2">
      <div className="flex flex-wrap gap-1 rounded-xl bg-muted p-1" role="group" aria-label="Comparison view">
        {modes.map(([name, Icon]) => <button key={name} disabled={!available(name)} aria-pressed={view === name}
          onClick={() => setMode(name)}
          className="flex min-h-10 items-center gap-2 rounded-lg px-3 text-sm font-medium hover:bg-card disabled:opacity-50 aria-pressed:bg-card aria-pressed:text-primary aria-pressed:shadow-sm">
          <Icon size={16}/>{name}
        </button>)}
      </div>
      <div className="flex flex-wrap items-center gap-3"><Term name="Alignment"/><Term name="SSIM"/></div>
    </div>
    {!golden && <p role="status" className="text-sm text-muted-foreground">{boards.isLoading ? "Loading reference…" : "No matching golden reference available for this inspection."}</p>}
    {preview?.aligned === false && <p className="text-sm text-decision-review">Alignment failed. Compare the two photos separately.</p>}
    <div className={split ? "grid gap-4 sm:grid-cols-2" : ""}>
      {split && <figure><figcaption className="mb-2 font-semibold">Golden reference</figcaption>
        <div className={frame + " mx-auto"} style={size}>{layer(golden, true)}</div></figure>}
      <figure>
        <figcaption className="mb-2 flex justify-between font-semibold">
          {isSlider ? <><span>Golden</span><span>Inspected</span></> :
            isHeat ? "OpenCV differences" : view === "Overlay" ? "Golden over inspected" : "Inspected"}
        </figcaption>
        <div className={frame + " mx-auto focus-within:ring-2 focus-within:ring-primary"} style={size}>
          {layer(imageUrl, false)}
          {golden && (isSlider || view === "Overlay") &&
            <div className="pointer-events-none absolute inset-0" style={isSlider ?
              { clipPath: "inset(0 " + (100-position) + "% 0 0)" } : { opacity: opacity / 100 }}>
              {layer(golden, true)}
            </div>}
          {isSlider && <>
            <div className="absolute inset-y-0 w-0.5 bg-white shadow-md" style={{left: position+"%"}}>
              <GripVertical className="absolute top-1/2 size-9 -translate-x-1/2 -translate-y-1/2 rounded-full bg-white p-2 text-black"/>
            </div>
            <input type="range" aria-label="Golden divider" min={0} max={100} value={position}
              onChange={e => setPosition(+e.target.value)} className="absolute inset-0 h-full w-full cursor-ew-resize opacity-0"/>
          </>}
        </div>
      </figure>
    </div>
    {view === "Overlay" && <label className="flex items-center gap-3 text-sm">
      Golden opacity {opacity}%<input type="range" value={opacity} min={0} max={100} className="min-w-0 flex-1 accent-primary" onChange={e => setOpacity(+e.target.value)}/>
    </label>}
    {isHeat && <p className="flex flex-wrap items-center gap-2 text-sm">
      <span className="h-3 w-20 rounded bg-gradient-to-r from-yellow-300 to-red-600"/>
      Yellow to red indicates stronger differences. {heat ? "Peak changes before candidate filtering." : "Estimate from saved CV boxes. No pixel map was saved."}
    </p>}
    {!!markers.length && <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <p aria-live="polite">{active ? active.detail : "Select a finding to zoom in."}</p>
        {active && <button onClick={() => select(null)} className="flex min-h-10 items-center gap-2 font-medium text-primary"><RotateCcw size={16}/>Reset zoom</button>}
      </div>
      <div className="flex max-h-32 flex-wrap gap-2 overflow-y-auto p-1">
        {markers.map(({source, detail}, i) => <button key={i} aria-pressed={selected === i} title={detail}
          onClick={() => select(selected === i ? null : i)}
          className="flex min-h-10 items-center gap-2 rounded-lg bg-muted px-3 text-sm font-semibold hover:bg-primary/10 aria-pressed:ring-2 aria-pressed:ring-primary">
          <span className={"size-2.5 rounded-full " + (source === "CV" ? "bg-yellow-400" : "bg-red-500")}/>
          {source} {i+1}
        </button>)}
      </div>
      {!!inspection.defects.length && !preview?.ai_boxes && <p className="text-sm text-muted-foreground">AI marker positions are approximate on this older inspection.</p>}
    </div>}
  </div>;
}
