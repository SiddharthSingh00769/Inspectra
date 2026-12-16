/** Same-origin deployments use this route to avoid the /analytics page collision. */
export const dynamic = "force-dynamic";

export async function GET() {
  const backend = (process.env.INSPECTRA_INTERNAL_API_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");
  try {
    const response = await fetch(`${backend}/analytics`, { cache: "no-store" });
    return new Response(response.body, {
      status: response.status,
      headers: { "Content-Type": response.headers.get("content-type") ?? "application/json" },
    });
  } catch {
    return Response.json({ detail: "Could not reach the analytics backend." }, { status: 503 });
  }
}
