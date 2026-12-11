// The browser twin of chesterton/embed.py: hashed words + character trigrams,
// L2-normalised. Same algorithm, same numbers (a test checks the parity), so a
// question typed in the page is embedded exactly as the CLI would embed it.
export const DIM = 256;

const enc = new TextEncoder();

export function fnv1a(text) {
  let h = 0x811c9dc5;
  for (const b of enc.encode(text)) {
    h ^= b;
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h >>> 0;
}

export function features(text) {
  const feats = [];
  const words = text.toLowerCase().match(/[a-z0-9]+/g) || [];
  for (const w of words) {
    feats.push("w:" + w);
    const p = "#" + w + "#";
    for (let i = 0; i + 3 <= p.length; i++) feats.push("t:" + p.slice(i, i + 3));
  }
  return feats;
}

export function embed(text, dim = DIM) {
  const v = new Array(dim).fill(0);
  for (const f of features(text)) {
    const h = fnv1a(f);
    const idx = h % dim;
    const sign = (h >>> 16) & 1 ? 1 : -1;
    v[idx] += sign * (f.startsWith("w:") ? 2 : 1);
  }
  const norm = Math.sqrt(v.reduce((s, x) => s + x * x, 0));
  if (norm === 0) {
    v[0] = 1;
    return v;
  }
  return v.map((x) => Math.round((x / norm) * 1e6) / 1e6);
}
