/** Keep the same location visible on both images without exposing blank edges. */
export function zoomStyle(box: number[] | undefined, width: number, height: number) {
  if (!box) return {};
  const [x, y, right, bottom] = box;
  const scale = Math.max(1, Math.min(4, 0.8 * width / (right - x), 0.8 * height / (bottom - y)));
  const offset = (center: number) => 100 * Math.min(0, Math.max(1 - scale, 0.5 - center * scale));
  return {
    transformOrigin: "top left",
    transform: "translate(" + offset((x + right) / (2 * width)) + "%," +
      offset((y + bottom) / (2 * height)) + "%) scale(" + scale + ")",
  };
}
