"use client";

import { useId, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { deleteBoard } from "@/lib/api";
import type { Board, BoardList } from "@/types/board";

export type DeleteNotice = (message: string) => void;

export function DeleteBoardButton({ board, onDeleted }: { board: Board; onDeleted: DeleteNotice }) {
  const client = useQueryClient();
  const dialog = useRef<HTMLDialogElement>(null);
  const title = useId();
  const [target, setTarget] = useState(board);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function remove() {
    if (busy || name !== target.board_name) return;
    setBusy(true);
    setError("");
    try {
      const result = await deleteBoard(target, name);
      dialog.current?.close();
      onDeleted(result.files_failed
        ? target.board_id + " was deleted, but " + result.files_failed + " file(s) could not be removed. Check the backend logs for remaining files."
        : target.board_name + " (" + target.board_id + ") and all its inspections and images were deleted.");
      await client.cancelQueries({ queryKey: ["boards"] });
      client.setQueriesData<BoardList>({ queryKey: ["boards"] }, old => {
        if (!old) return old;
        const boards = old.boards.filter(item => item.board_id !== target.board_id || item.created_at !== target.created_at);
        return { ...old, boards, total: old.total - (old.boards.length - boards.length) };
      });
      client.removeQueries({
        queryKey: ["inspection"],
        predicate: query => (query.state.data as { board_id?: string } | undefined)?.board_id === target.board_id,
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not confirm deletion. Refresh the board list.");
    } finally {
      setBusy(false);
      for (const key of ["boards", "inspections", "stats", "analytics", "live-status"]) {
        void client.invalidateQueries({ queryKey: [key] });
      }
    }
  }

  return <>
    <button type="button" aria-label={"Delete PCB " + board.board_id}
      className="inline-flex min-h-11 shrink-0 items-center justify-center gap-2 rounded-lg px-3 text-sm font-semibold text-decision-fail hover:bg-decision-fail/10"
      onClick={() => {
        setTarget(board);
        setName("");
        setError("");
        onDeleted("");
        dialog.current?.showModal();
      }}>
      <Trash2 size={16}/>Delete PCB
    </button>
    <dialog ref={dialog} aria-labelledby={title} onCancel={e => { if (busy) e.preventDefault(); }}
      className="fixed inset-0 m-auto max-h-[92dvh] w-[92vw] max-w-md rounded-2xl bg-card p-6 text-foreground shadow-xl backdrop:bg-black/75">
      <h2 id={title} className="text-xl font-semibold">Permanently delete PCB?</h2>
      <p className="mt-3 text-base font-semibold break-words">{target.board_name} · {target.board_id}</p>
      <p className="my-4 text-sm leading-relaxed">
        This permanently deletes this PCB registration, its golden references, all related
        inspections and their annotated images from AWS and the local cache.
        These inspections will also disappear from History and Analytics.
        This cannot be undone.
      </p>
      <label className="block text-sm break-words">
        Type <strong className="whitespace-pre-wrap">{target.board_name}</strong> to confirm
        <input value={name} disabled={busy} autoComplete="off" spellCheck={false}
          onChange={e => setName(e.target.value)}
          className="mt-2 block min-h-11 w-full rounded-lg border border-input bg-background px-3 text-base focus:ring-2 focus:ring-primary"/>
      </label>
      {error && <p role="alert" className="mt-3 text-sm text-decision-fail">{error}</p>}
      <div className="mt-6 flex flex-wrap justify-end gap-2">
        <button type="button" disabled={busy} onClick={() => dialog.current?.close()}
          className="min-h-11 rounded-lg bg-muted px-4 text-sm font-semibold">Cancel</button>
        <button type="button" disabled={busy || name !== target.board_name} onClick={remove}
          className="min-h-11 rounded-lg bg-red-700 px-4 text-sm font-semibold text-white hover:bg-red-800 disabled:cursor-not-allowed disabled:opacity-45">
          {busy ? "Deleting…" : "Delete permanently"}
        </button>
      </div>
    </dialog>
  </>;
}
