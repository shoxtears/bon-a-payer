"use client";

import Link from "next/link";
import { useEffect, useRef } from "react";

export type QueueRow = {
  id: string;
  href: string;
  supplier: string;
  number: string;
  total: string;
  reason: string;
  age: string;
  holder: string | null;
};

/** j and k (or the arrows) move from row to row; Enter opens, as on any link. */
export function QueueList({ rows, last }: { rows: QueueRow[]; last: string }) {
  const list = useRef<HTMLUListElement>(null);

  useEffect(() => {
    const move = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if ((event.target as HTMLElement).closest("input, textarea, select")) return;
      const step = { j: 1, ArrowDown: 1, k: -1, ArrowUp: -1 }[event.key];
      if (!step) return;
      const links = [...(list.current?.querySelectorAll("a") ?? [])];
      const at = links.indexOf(document.activeElement as HTMLAnchorElement);
      const next = at < 0 ? 0 : Math.min(links.length - 1, Math.max(0, at + step));
      event.preventDefault();
      links[next]?.focus();
    };
    window.addEventListener("keydown", move);
    return () => window.removeEventListener("keydown", move);
  }, []);

  return (
    <>
      <div className="queue-head queue-grid" aria-hidden="true">
        <span>Supplier</span>
        <span>Invoice</span>
        <span className="figure">Total incl. VAT</span>
        <span>{last}</span>
        <span className="figure">Age</span>
      </div>
      <ul className="queue" ref={list}>
        {rows.map((row) => (
          <li key={row.id}>
            <Link href={row.href} className="queue-grid" prefetch={false}>
              <span className="supplier">{row.supplier}</span>
              <span className="number">{row.number}</span>
              <span className="figure total">{row.total}</span>
              <span className="reason">
                {row.holder && <span className="holder">With {row.holder}. </span>}
                {row.reason}
              </span>
              <span className="figure age">{row.age}</span>
            </Link>
          </li>
        ))}
      </ul>
      <p className="hint">
        <kbd>j</kbd> and <kbd>k</kbd> move, <kbd>Enter</kbd> opens.
      </p>
    </>
  );
}
