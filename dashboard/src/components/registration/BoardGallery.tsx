"use client";

/* eslint-disable @next/next/no-img-element -- runtime URLs served by the inspection API */
import { useRef, useState } from "react";
import { CircuitBoard, Expand, X } from "lucide-react";
import { resolveImageUrl, type BoardAnalytics } from "@/lib/api";
import { DeleteBoardButton, type DeleteNotice } from "./DeleteBoardButton";
import { Term } from "@/components/dashboard/Term";
import { formatDate } from "@/components/dashboard/QueryState";
import type { Board } from "@/types/board";

function BoardCard({ board, stats, loaded, onDeleted }: { onDeleted: DeleteNotice; board: Board; stats?: BoardAnalytics; loaded: boolean }) {
  const modal = useRef<HTMLDialogElement>(null);
  const [failed, setFailed] = useState(false);
  const record = board.golden;
  const url = record?.board_image_url && !failed ? resolveImageUrl(record.board_image_url) : null;
  const ppm = record?.analysis?.px_per_mm;
  const target = board.scan_plan?.camera?.min_px_per_mm ?? 20;
  const count = stats?.inspected ?? (loaded ? 0 : undefined);
  const rate = count && stats ? (100 * stats.pass / count).toFixed(1) + "%" : "—";
  return (
    <li className="flex min-w-0 flex-col rounded-2xl bg-card shadow-sm">
      {url ? (
        <button className="group relative flex aspect-[2/1] w-full cursor-zoom-in items-center justify-center overflow-hidden rounded-t-2xl bg-black/85 p-3"
          aria-label={"Enlarge " + board.board_name} onClick={() => modal.current?.showModal()}>
          <img src={url} loading="lazy" alt={board.board_name} onError={() => setFailed(true)}
            className="absolute inset-3 h-[calc(100%-1.5rem)] w-[calc(100%-1.5rem)] object-contain transition-transform group-hover:scale-105"/>
          <Expand className="absolute right-3 bottom-3 size-8 rounded-lg bg-black/70 p-2 text-white"/>
        </button>
      ) : <div className="flex aspect-[2/1] flex-col items-center justify-center gap-2 rounded-t-2xl bg-muted text-sm text-muted-foreground">
        <CircuitBoard size={30}/>{failed ? "Preview unavailable" : "No whole-board reference"}
      </div>}
      <div className="flex flex-1 flex-col gap-3 p-5">
        <div>
          <p className="font-mono text-sm text-primary">{board.board_id}</p>
          <h2 className="mt-1 text-xl font-semibold break-words">{board.board_name}</h2>
          <p className="mt-1 text-sm text-muted-foreground">{board.width_mm} × {board.height_mm} mm · Registered {new Date(board.created_at).toLocaleDateString()}</p>
          {board.description && <p className="mt-2 line-clamp-2 break-words text-sm">{board.description}</p>}
        </div>
        <div className="relative flex flex-wrap items-center justify-between gap-1 text-sm">
          <span>{record?.detected_px?.join(" × ") ?? "—"} px</span>
          <span className="flex items-center gap-1.5">
            {ppm != null && <span className={ppm < target ? "text-decision-review" : "text-decision-pass"}>
              {ppm < target ? "Low detail" : "Recommended detail"} · {ppm.toFixed(1)}
            </span>}
            {ppm != null && <Term name="px/mm"/>}
          </span>
        </div>
        <dl className="relative mt-auto grid grid-cols-2 gap-3 rounded-xl bg-muted px-4 py-3">
          <div><dt className="flex min-h-7 items-center text-sm text-muted-foreground">Inspected</dt><dd className="text-2xl font-semibold tabular-nums">{count?.toLocaleString() ?? "—"}</dd></div>
          <div><dt><Term name="Pass rate"/></dt><dd className="text-2xl font-semibold tabular-nums">{rate}</dd></div>
        </dl>
        <button disabled={!url} onClick={() => modal.current?.showModal()} className="flex min-h-11 items-center justify-center gap-2 rounded-lg bg-primary/10 text-sm font-semibold text-primary hover:bg-primary/20 disabled:opacity-50">
          <Expand size={16}/>View golden reference
        </button>
        <DeleteBoardButton board={board} onDeleted={onDeleted}/>
      </div>
      <dialog ref={modal} aria-label={"Golden reference for " + board.board_name}
        className="fixed inset-0 m-auto max-h-[95dvh] w-[94vw] max-w-5xl rounded-2xl bg-card p-4 text-foreground backdrop:bg-black/80">
        <div className="mb-4 flex items-center justify-between gap-4">
          <div className="min-w-0 break-words"><h2 className="text-xl font-semibold">{board.board_name}</h2>
            <p className="text-sm text-muted-foreground">{board.board_id} · {formatDate(board.created_at)}</p></div>
          <button className="rounded-lg p-3 hover:bg-muted" aria-label="Close reference" onClick={() => modal.current?.close()}><X/></button>
        </div>
        {url && <img loading="lazy" src={url} alt="Golden reference" className="mx-auto max-h-[75dvh] object-contain"/>}
      </dialog>
    </li>
  );
}

export function BoardGallery({ boards, stats, onDeleted }: { onDeleted: DeleteNotice; boards: Board[]; stats?: BoardAnalytics[] }) {
  const byId = new Map(stats?.map(row => [row.board_id, row]));
  return <ul className="grid gap-5 sm:grid-cols-[repeat(auto-fill,minmax(min(100%,320px),1fr))]">
    {boards.map(board => <BoardCard onDeleted={onDeleted} key={board.board_id + board.created_at} board={board} stats={byId.get(board.board_id)} loaded={!!stats}/>)}
  </ul>;
}
