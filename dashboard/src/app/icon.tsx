import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { ImageResponse } from "next/og";

export const size = { width: 64, height: 64 };
export const contentType = "image/png";

export default async function Icon() {
  const logo = await readFile(join(process.cwd(), "public", "inspectra.png"));
  // Use the circuit emblem at the left of the supplied wordmark.
  return new ImageResponse(
    <div style={{ display: "flex", width: 64, height: 64, overflow: "hidden" }}>
      <div style={{
        position: "absolute", left: -31, top: -55, width: 320, height: 174,
        backgroundImage: `url(data:image/png;base64,${logo.toString("base64")})`,
        backgroundSize: "320px 174px",
      }} />
    </div>,
    size,
  );
}
