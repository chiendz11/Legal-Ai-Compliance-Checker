export type Box = { left: number; top: number; width: number; height: number };

const PAD = 4;

/**
 * One frame around all lines of a passage, instead of one box per line. Lines far apart keep
 * their own frames: the passage then continues elsewhere, and a frame must not cover the rest.
 */
export function framesOf(lines: Box[]): Box[] {
  const frames: Box[] = [];
  for (const line of [...lines].sort((a, b) => a.top - b.top)) {
    const last = frames.at(-1);
    if (last && line.top - (last.top + last.height) <= line.height * 1.6) {
      const right = Math.max(last.left + last.width, line.left + line.width);
      const bottom = Math.max(last.top + last.height, line.top + line.height);
      last.left = Math.min(last.left, line.left);
      last.width = right - last.left;
      last.height = bottom - last.top;
    } else frames.push({ ...line });
  }
  return frames.map((f) => ({
    left: f.left - PAD,
    top: f.top - PAD,
    width: f.width + 2 * PAD,
    height: f.height + 2 * PAD,
  }));
}
