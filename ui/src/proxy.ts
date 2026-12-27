import { NextResponse, type NextRequest } from "next/server";

/**
 * The interface acts on the API in a person's name, so it answers only to its own host names.
 * A web page that resolves its own name to 127.0.0.1 is refused, as the API refuses it.
 */
export function proxy(request: NextRequest): NextResponse | undefined {
  const host = (request.headers.get("host") ?? "").replace(/:\d+$/, "");
  const allowed = (process.env.BAP_UI_HOSTS ?? "127.0.0.1,localhost").split(",");
  if (!allowed.includes(host)) return new NextResponse("this host is not allowed", { status: 400 });
}
