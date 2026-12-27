import { apiUrl, isId } from "@/lib/api";

export async function GET(_: Request, context: RouteContext<"/media/[id]/[page]">) {
  const { id, page } = await context.params;
  if (!isId(id) || !/^\d{1,4}$/.test(page)) return new Response(null, { status: 404 });
  try {
    const found = await fetch(apiUrl(`/api/invoices/${id}/pages/${page}.png`), {
      cache: "no-store",
    });
    return new Response(found.body, {
      status: found.status,
      headers: { "content-type": found.headers.get("content-type") ?? "image/png" },
    });
  } catch {
    return new Response(null, { status: 502 });
  }
}
