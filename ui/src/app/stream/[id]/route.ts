import { apiUrl, isId } from "@/lib/api";

/** The API's event stream, for the browser. */
export async function GET(request: Request, context: RouteContext<"/stream/[id]">) {
  const { id } = await context.params;
  if (!isId(id)) return new Response(null, { status: 404 });
  // The browser sends Last-Event-ID when it reconnects; the first time it names it in the query.
  const last =
    request.headers.get("last-event-id") ?? new URL(request.url).searchParams.get("after") ?? "0";
  try {
    const found = await fetch(apiUrl(`/api/invoices/${id}/stream`), {
      cache: "no-store",
      headers: { "last-event-id": /^\d+$/.test(last) ? last : "0" },
      signal: request.signal,
    });
    return new Response(found.body, {
      status: found.status,
      headers: { "content-type": "text/event-stream", "cache-control": "no-store" },
    });
  } catch {
    return new Response(null, { status: 502 });
  }
}
