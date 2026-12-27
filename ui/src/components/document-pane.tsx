"use client";

import { useEffect, useRef } from "react";
import type { components } from "@/api/schema";
import { xmlRows } from "@/lib/evidence";

type S = components["schemas"];

/** The pages with a box around what is selected; for an XML file, its values and XPaths. */
export function DocumentPane({ detail, seen }: { detail: S["Detail"]; seen: S["Evidence"][] }) {
  const pane = useRef<HTMLDivElement>(null);
  const boxes = seen.filter((e) => e.bbox && e.page);
  const paths = new Set(seen.map((e) => e.xpath));
  const where = boxes.map((e) => `${e.page}:${e.bbox?.y0}`).join() + [...paths].join();

  // Brings the first box into view inside the pane, without moving the window.
  useEffect(() => {
    const box = pane.current?.querySelector<HTMLElement>("[data-first]");
    if (!box || !pane.current) return;
    const offset = box.getBoundingClientRect().top - pane.current.getBoundingClientRect().top;
    pane.current.scrollTop += offset - pane.current.clientHeight / 3;
  }, [where]);

  if (detail.pages.length === 0) {
    return (
      <div className="document xml" ref={pane} tabIndex={0} role="region" aria-label="XML values">
        <p className="note">This file is XML and has no page. Each value is shown with its path.</p>
        <dl>
          {detail.xml &&
            xmlRows(detail.xml).map((row) => (
              <div
                key={row.key}
                className={paths.has(row.xpath) ? "marked" : undefined}
                data-first={seen[0]?.xpath === row.xpath ? "" : undefined}
              >
                <dt>{row.label}</dt>
                <dd>{row.value}</dd>
                <dd className="xpath">{row.xpath}</dd>
              </div>
            ))}
        </dl>
      </div>
    );
  }
  return (
    <div className="document" ref={pane} tabIndex={0} role="region" aria-label="Invoice pages">
      {detail.pages.map((size, i) => (
        <div className="sheet" key={i} style={{ aspectRatio: `${size.width} / ${size.height}` }}>
          {/* eslint-disable-next-line @next/next/no-img-element -- drawn by the API as it is */}
          <img src={`/media/${detail.summary.id}/${i + 1}`} alt={`Page ${i + 1} of the invoice`} />
          {boxes
            .filter((e) => e.page === i + 1)
            .map((e, n) => (
              <span
                key={n}
                className="box"
                data-first={e === boxes[0] ? "" : undefined}
                aria-hidden="true"
                style={{
                  left: `${(e.bbox!.x0 / size.width) * 100}%`,
                  top: `${(e.bbox!.y0 / size.height) * 100}%`,
                  width: `${((e.bbox!.x1 - e.bbox!.x0) / size.width) * 100}%`,
                  height: `${((e.bbox!.y1 - e.bbox!.y0) / size.height) * 100}%`,
                }}
              />
            ))}
        </div>
      ))}
    </div>
  );
}
