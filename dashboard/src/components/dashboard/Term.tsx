"use client";

import { useId, useState } from "react";
import { CircleHelp } from "lucide-react";

const definitions = {
  "px/mm": "Pixels per millimetre of the board. Higher values capture finer detail. Low resolution can hide small defects.",
  Alignment: "OpenCV lines up the inspection photo with the golden reference before comparing pixels. A small shift can make edges look different.",
  SSIM: "Structural similarity compares patterns, edges and contrast. A score of 1 means identical structure. It is only one signal used in inspection.",
  "Pass rate": "Passed inspections divided by all completed inspections, including those marked for review.",
};

export function Term({ name }: { name: keyof typeof definitions }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <span className="inline-flex align-middle">
      <button type="button" aria-describedby={id} aria-expanded={open}
        className="inline-flex min-h-7 items-center gap-1 rounded text-sm font-medium text-muted-foreground hover:text-foreground focus-visible:ring-2"
        onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}
        onFocus={() => setOpen(true)} onBlur={() => setOpen(false)}
        onClick={() => setOpen(true)} onKeyDown={e => { if (e.key === "Escape") setOpen(false); }}>
        {name}<CircleHelp size={15}/>
      </button>
      <span role="tooltip" id={id} hidden={!open}
        className="absolute inset-x-2 top-full z-20 mx-auto max-w-sm rounded-xl border bg-popover p-3 text-left text-sm font-normal text-popover-foreground shadow-xl">
        {definitions[name]}
      </span>
    </span>
  );
}
