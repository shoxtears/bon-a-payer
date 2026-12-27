"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const PAGES = [
  ["/", "Queue"],
  ["/exceptions", "Exceptions"],
  ["/reconciliation", "Reconciliation"],
  ["/control", "Control"],
] as const;

export function Nav() {
  const path = usePathname();
  const current = (href: string) =>
    href === "/" ? path === "/" || path.startsWith("/invoices") : path.startsWith(href);
  return (
    <nav aria-label="Main">
      {PAGES.map(([href, label]) => (
        <Link key={href} href={href} aria-current={current(href) ? "page" : undefined}>
          {label}
        </Link>
      ))}
    </nav>
  );
}
