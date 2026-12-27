"use client";

import { useState } from "react";
import { findings } from "@/lib/text";

const SHOWN = 4;

/** A check can give many reasons in one sentence; one to a line reads faster. */
export function Reason({ text }: { text: string }) {
  const [all, setAll] = useState(false);
  const parts = findings(text);
  const shown = all ? parts : parts.slice(0, SHOWN);
  return (
    <span className="reasons">
      {shown.map((part, i) => (
        <span key={i}>{part}</span>
      ))}
      {parts.length > SHOWN && (
        <button type="button" className="more" onClick={() => setAll(!all)}>
          {all ? "Show fewer" : `Show ${parts.length - SHOWN} more`}
        </button>
      )}
    </span>
  );
}
