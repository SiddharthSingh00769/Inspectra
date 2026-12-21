"use client";

/* eslint-disable @next/next/no-img-element -- temporary local blob and data URLs */
import { useEffect, useRef, useState } from "react";
import { FlaskConical, ImagePlus, LoaderCircle, RotateCcw, ScanLine, ZoomIn, X } from "lucide-react";
import { PageHeader } from "@/components/dashboard/QueryState";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { SHOW_REVIEW } from "@/lib/decisions";
import { ACCEPTED_EXTENSIONS, validateImageFile } from "@/lib/image-validation";

const LAB = "http://127.0.0.1:8011";
const offline = "Start the local lab with python -m backend.opencv_lab and retry.";
const fields = [
  ["width", "Width (mm)", 1, 300, 0.01],
  ["height", "Height (mm)", 1, 300, 0.01],
  ["min_difference", "Minimum difference", 1, 255, 1],
  ["min_blob_area", "Minimum area (px²)", 1, 10000, 0.1],
  ["edge_tolerance_px", "Edge tolerance (px)", 0, 10, 1],
  ["local_alignment_px", "Local alignment (px)", 0, 5, 0.1],
] as const;
type Options = Record<typeof fields[number][0] | "resolution", number> & {
  match_lighting: boolean;
  enhanced: boolean;
};
type Stage = { name: string; ms: number | null; images: string[]; labels: string[] };
type Report = {
  status: string; message: string; elapsed: number; stages: Stage[];
  metrics: Record<string, string | number>; warnings: string[];
};

function Upload({ title, file, onChange }: {
  title: string; file?: File; onChange: (file: File) => void;
}) {
  const image = useRef<HTMLImageElement>(null);
  useEffect(() => {
    if (!file || !image.current) return;
    const url = URL.createObjectURL(file);
    image.current.src = url;
    return () => URL.revokeObjectURL(url);
  }, [file]);
  return (
    <label className="relative flex min-w-0 cursor-pointer items-center gap-4 rounded-xl border border-dashed border-primary/35 bg-primary/4 p-4 hover:bg-primary/10 focus-within:ring-2 focus-within:ring-primary">
      <input className="sr-only" type="file" aria-label={title} accept={ACCEPTED_EXTENSIONS.join(",")}
        onChange={e => { const f = e.target.files?.[0]; if (f) onChange(f); e.target.value = ""; }} />
      {file ? <img ref={image} alt={title} className="h-20 w-24 rounded-lg bg-black/30 object-contain" />
        : <ImagePlus className="size-10 shrink-0 text-primary" />}
      <span className="min-w-0">
        <span className="block text-sm font-semibold">{title}</span>
        <span className="mt-1 block truncate text-muted-foreground">{file?.name ?? "JPG, PNG or WebP · up to 15 MB"}</span>
        <span className="mt-2 block font-medium text-primary">{file ? "Replace photo" : "Choose photo"}</span>
      </span>
    </label>
  );
}

function Results({ report }: { report: Report }) {
  const [index, setIndex] = useState(report.stages.length - 1);
  const [zoom, setZoom] = useState(1);
  const [side, setSide] = useState(0);
  const modal = useRef<HTMLDialogElement>(null);
  const stage = report.stages[index];
  const verdict = report.status === "No differences found" ? "PASS" :
    report.status === "Differences found" ? "FAIL" : SHOW_REVIEW ? "REVIEW" : null;
  const color = verdict === "PASS" ? "text-decision-pass" :
    verdict === "FAIL" ? "text-decision-fail" : "text-decision-review";
  return (
    <Card className="px-5">
      <div className="flex flex-wrap items-center justify-between gap-2" role="status">
        <h2 className={`text-lg font-semibold ${color}`}>OpenCV{verdict && ` · ${verdict}`}</h2>
        <span className="font-mono text-muted-foreground">{report.elapsed} ms including previews</span>
      </div>
      {report.message && <p className="rounded-lg bg-decision-review/10 p-3 text-sm text-decision-review">
        {report.status === "Stopped" && <strong>Comparison stopped. </strong>}
        {report.message}
      </p>}
      {report.warnings.map(w => <p key={w} className="text-decision-review">{w}</p>)}
      {Object.keys(report.metrics).length > 0 && (
        <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {Object.entries(report.metrics).map(([name, value]) => (
            <div key={name} className="rounded-xl bg-foreground/5 p-3">
              <dt className="text-muted-foreground">{name === "Colour review limit" ? "Colour tolerance" : name}</dt>
              <dd className="mt-1 font-mono text-sm font-semibold">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {stage && <>
        <div className="flex flex-wrap gap-1.5" aria-label="Processing stages">
          {report.stages.map((s,i) => (
            <Button key={s.name} variant={i === index ? "default" : "outline"} aria-pressed={index === i}
              onClick={() => setIndex(i)}>
              {s.name} {s.ms !== null && <span className="opacity-75">{s.ms} ms</span>}
            </Button>
          ))}
        </div>
        {stage.name === "Result" && report.metrics["Persistent changes"] !== undefined && (
          <p className="rounded-lg bg-foreground/5 p-3 text-sm">
            Yellow boxes highlight changes that remain after checking for blur and small shifts.
            {report.metrics["Persistent changes"] !== report.metrics.Candidates &&
              " Check All candidates for other possible defects, including fine details."}
            {" "}Shape hints are estimates. Check unconfirmed changes manually in enhanced mode.
          </p>
        )}
        <div className="grid gap-4 md:grid-cols-2">
          {stage.images.map((src,i) => (
            <button key={i} className="group overflow-hidden rounded-xl border bg-black/20 text-left"
              onClick={() => { setZoom(1); setSide(i); modal.current?.showModal(); }}>
              <span className="flex items-center justify-between gap-2 bg-card p-3 font-medium">
                {stage.labels[i]} <ZoomIn className="size-4 shrink-0 text-primary" />
              </span>
              <img src={src} alt={stage.labels[i]} className="aspect-[4/3] w-full object-contain" />
            </button>
          ))}
        </div>
        {report.metrics["Colour review limit"] && <p className="text-muted-foreground">
          The colour tolerance adapts to noise outside suspected changes. The defect threshold stays independent.
        </p>}
        <p className="text-muted-foreground">Click a preview to zoom. Cropping and rectification run together. Stage times exclude preview encoding. SSIM measures structural similarity after pre-processing, where 1 is identical.</p>
        <dialog ref={modal} className="fixed m-auto w-[95vw] max-w-none rounded-xl border bg-card text-foreground backdrop:bg-black/80">
          <div className="flex flex-wrap items-center gap-2 p-3">
            <Button variant="outline" onClick={() => setSide(1-side)}>Switch image</Button>
            <span className="mr-auto">{stage.labels[side]}</span>
            {[1,2,4].map(n => <Button key={n} variant={zoom === n ? "default" : "outline"} onClick={() => setZoom(n)}>{n}×</Button>)}
            <Button aria-label="Close zoom" variant="ghost" onClick={() => modal.current?.close()}><X /></Button>
          </div>
          <div className="h-[72vh] overflow-auto bg-black">
            <img src={stage.images[side]} alt={stage.labels[side]} className="max-w-none object-contain"
              style={{ width: zoom*100+"%", height: zoom*100+"%" }} />
          </div>
        </dialog>
      </>}
    </Card>
  );
}

export default function OpenCVLab() {
  const [files, setFiles] = useState<File[]>([]);
  const [options, setOptions] = useState<Options>();
  const [defaults, setDefaults] = useState<Options>();
  const [report, setReport] = useState<Report>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState(0);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    fetch(LAB + "/defaults", { signal: abort.signal, cache: "no-store" })
      .then(r => { if (!r.ok) throw Error(); return r.json(); })
      .then(data => { setDefaults(data); setOptions(data); })
      .catch(() => { if (!abort.signal.aborted) setError(offline); });
    return () => { abort.abort(); controller.current?.abort(); };
  }, [retry]);

  function change(next: Options | undefined) {
    setReport(undefined);
    setError("");
    setOptions(next);
  }

  async function run() {
    if (!options || !files[0] || !files[1] || busy) return;
    const abort = new AbortController();
    controller.current = abort;
    setBusy(true);
    setReport(undefined);
    setError("");
    try {
      const query = new URLSearchParams({ split: String(files[0].size), options: JSON.stringify(options) });
      const res = await fetch(LAB + "/compare?" + query, {
        method: "POST", body: new Blob(files, { type: "application/octet-stream" }),
        signal: abort.signal, cache: "no-store",
      });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        setError(typeof body?.detail === "string" ? body.detail : "Comparison failed. Check the lab terminal.");
      } else setReport(await res.json());
    } catch {
      if (!abort.signal.aborted) setError(offline);
    } finally { setBusy(false); }
  }

  return (
    <div className="space-y-5">
      <PageHeader title="OpenCV Testing" icon={FlaskConical}
        description="Compare two PCB photos in memory. No AI, cloud uploads, inspection records or machine commands."
        actions={<Button variant="outline" disabled={busy || !defaults} onClick={() => { setFiles([]); change(defaults); }}><RotateCcw />Clear test</Button>} />
      {error && <p role="alert" className="rounded-xl border border-decision-review/30 bg-decision-review/10 p-4 text-sm">
        {error} {!defaults && <Button variant="outline" onClick={() => { setError(""); setRetry(retry+1); }}>Retry</Button>}
      </p>}
      {!options && !error && <p>Connecting to the local lab…</p>}
      {options && <Card className="px-5">
        <form onSubmit={e => { e.preventDefault(); void run(); }}>
          <fieldset disabled={busy} className="min-w-0 space-y-4">
            <div className="grid gap-4 sm:grid-cols-2">
              {["Golden reference", "Inspection photo"].map((title,i) => (
                <Upload key={title} title={title} file={files[i]} onChange={file => {
                  const next = files.slice();
                  const issue = validateImageFile(file);
                  if (issue) delete next[i]; else next[i] = file;
                  setFiles(next); change(options); setError(issue ?? "");
                }} />
              ))}
            </div>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              {fields.map(([name,label,min,max,step],i) => i < 2 && (
                <label key={name} className="space-y-1">{label}
                  <Input required type="number" min={min} max={max} step={step} value={options[name] || ""}
                    onChange={e => change({...options, [name]: Number(e.target.value)})} />
                </label>
              ))}
              <label className="col-span-2 space-y-1">Resolution for both photos
                <select className="block h-9 w-full rounded-md border bg-card px-3 text-sm"
                  value={options.resolution} onChange={e => change({...options, resolution:Number(e.target.value)})}>
                  <option value={0}>Original photos</option>
                  {[640,800,1024,1600,2048].map(w => <option key={w} value={w}>{w} × {w*.75}{w===800 ? " · ESP32-CAM" : ""}</option>)}
                </select>
              </label>
            </div>
            <p className="text-muted-foreground">Use the actual PCB dimensions. Presets resize both photos before cropping, preserving their proportions. They simulate resolution only.</p>
            <p className="text-muted-foreground">The colour tolerance adapts at every resolution, including original size. The lab keeps the base limit when it cannot reliably estimate noise.</p>
            <label className="flex items-start gap-3 rounded-xl border p-3">
              <input type="checkbox" className="mt-1" checked={options.enhanced}
                onChange={e => change({...options, enhanced:e.target.checked})} />
              <span><strong className="block text-sm">Enhanced comparison</strong>
                <span className="text-muted-foreground">Check detected changes for alignment, focus, exposure, background, reflections and JPEG artifacts. Turn off to compare with the baseline.</span>
              </span>
            </label>
            <details className="rounded-xl border p-3">
              <summary className="cursor-pointer text-sm font-medium">Comparison settings</summary>
              <p className="mt-2 text-muted-foreground">Pixel settings use the standard comparison scale. The lab adjusts distances and areas when the scale changes.</p>
              <div className="my-3 grid grid-cols-2 gap-3 lg:grid-cols-4">
                {fields.slice(2).map(([name,label,min,max,step]) => (
                  <label key={name} className="space-y-1">{label}
                    <Input required type="number" min={min} max={max} step={step} value={Number.isNaN(options[name]) ? "" : options[name]}
                      onChange={e => change({...options, [name]: e.target.valueAsNumber})} />
                  </label>
                ))}
              </div>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <label className="flex items-center gap-2"><input type="checkbox" checked={options.match_lighting}
                  onChange={e => change({...options, match_lighting:e.target.checked})} />Match lighting</label>
                <Button type="button" variant="outline" onClick={() => change({...options, ...defaults, width:options.width, height:options.height, resolution:options.resolution})}>Restore defaults</Button>
              </div>
            </details>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <span className="text-muted-foreground">Low resolution triggers a warning. Testing continues automatically.</span>
              <Button type="submit" size="lg" disabled={busy || !files[0] || !files[1]}>
                {busy ? <LoaderCircle className="animate-spin" /> : <ScanLine />}{busy ? "Comparing…" : "Run inspection"}
              </Button>
            </div>
          </fieldset>
        </form>
      </Card>}
      {report && <Results report={report} />}
    </div>
  );
}
