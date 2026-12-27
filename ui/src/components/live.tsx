"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

/**
 * Reads the page again when the audit trail grows. While something is under way it also reads
 * every few seconds, because the ERP can book without an event. Shows nothing it was not told.
 */
export function Live({ id, after, busy }: { id: string; after: number; busy: boolean }) {
  const router = useRouter();
  const [connected, setConnected] = useState(true);
  const [from] = useState(after);

  useEffect(() => {
    let pending: ReturnType<typeof setTimeout> | undefined;
    const source = new EventSource(`/stream/${id}?after=${from}`);
    source.onopen = () => setConnected(true);
    source.onerror = () => setConnected(false);
    source.addEventListener("audit", () => {
      clearTimeout(pending);
      pending = setTimeout(() => router.refresh(), 150);
    });
    return () => {
      clearTimeout(pending);
      source.close();
    };
  }, [id, from, router]);

  useEffect(() => {
    if (!busy && connected) return;
    const every = setInterval(() => router.refresh(), 2500);
    return () => clearInterval(every);
  }, [busy, connected, router]);

  return (
    <p className="live" role="status">
      {connected ? "Following the audit trail" : "Connection lost, reading again"}
    </p>
  );
}
