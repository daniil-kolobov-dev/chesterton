"""Export the Relate store for the browser demo.

The WebAssembly build of Relate opens ``:memory:`` and OPFS stores, not a
``.rl`` file fetched over HTTP, so the demo page rebuilds the same graph from a
compact JSON dump of this store, then runs the queries from ``queries.py``
unchanged on the WASM engine.
"""
from __future__ import annotations

import json
from pathlib import Path

import relate

from .embed import DIM
from .queries import QUERIES
from .store import SCHEMA

WEB_TEXT_CHARS = 3000

# label -> (key property, properties to export)
NODES = {
    "Repo": ("name", ["name", "head", "rev", "adr_dir", "ingested_at"]),
    "Area": ("name", ["name"]),
    "Topic": ("name", ["name"]),
    "Dir": ("path", ["path", "name", "depth"]),
    "File": ("path", ["path", "name", "ext", "kind", "dir"]),
    "Decision": ("id", ["id", "number", "title", "status", "date", "area", "summary", "text", "path", "missing", "embedding"]),
    "Person": ("id", ["id", "name", "bot"]),
    "Release": ("tag", ["tag", "date", "ord"]),
    "Commit": ("sha", ["sha", "short", "subject", "date", "pr", "files"]),
}
# (type, from label, to label, relationship properties)
RELS = [
    ("IN_DIR", "Dir", "Dir", []),
    ("IN_DIR", "File", "Dir", []),
    ("IN_AREA", "Decision", "Area", []),
    ("TAGGED", "Decision", "Topic", []),
    ("SUPERSEDES", "Decision", "Decision", []),
    ("REFERENCES", "Decision", "Decision", []),
    ("DOCUMENTED_IN", "Decision", "File", []),
    ("CITES", "File", "Decision", ["count", "lines"]),
    ("AUTHORED", "Person", "Commit", []),
    ("SHIPPED_IN", "Commit", "Release", []),
    ("TOUCHED", "Commit", "File", ["added", "deleted"]),
    ("CITES", "Commit", "Decision", []),
    ("INTRODUCED_BY", "Decision", "Commit", []),
]


def _plain(value):
    if isinstance(value, relate.Vector):
        return [round(float(x), 4) for x in value.values]
    if hasattr(value, "__iter__") and not isinstance(value, (str, bytes, dict, list)):
        try:
            return [round(float(x), 4) for x in value]
        except (TypeError, ValueError):
            return list(value)
    return value


def export(store: str, out_dir: str) -> str:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    conn = relate.connect(store, read_only=True)
    graph = {"dim": DIM, "nodes": {}, "rels": []}
    index: dict[str, dict] = {}
    try:
        for label, (key, props) in NODES.items():
            cols = ", ".join(f"n.{p} AS {p}" for p in props)
            rows = conn.execute(f"MATCH (n:{label}) RETURN {cols} ORDER BY n.{key}").fetchall()
            table = []
            for i, r in enumerate(rows):
                rec = {p: _plain(r[p]) for p in props if r[p] is not None}
                if label == "Decision" and "text" in rec:
                    rec["text"] = rec["text"][:WEB_TEXT_CHARS]
                table.append(rec)
                index.setdefault(label, {})[r[key]] = i
            graph["nodes"][label] = {"key": key, "rows": table}
        for rtype, a, b, props in RELS:
            ka, kb = NODES[a][0], NODES[b][0]
            extra = "".join(f", r.{p} AS {p}" for p in props)
            rows = conn.execute(
                f"MATCH (x:{a})-[r:{rtype}]->(y:{b}) RETURN x.{ka} AS a, y.{kb} AS b{extra}"
            ).fetchall()
            pairs = []
            for r in rows:
                item = [index[a][r["a"]], index[b][r["b"]]]
                if props:
                    item.append({p: _plain(r[p]) for p in props if r[p] is not None})
                pairs.append(item)
            graph["rels"].append({"type": rtype, "from": a, "to": b, "pairs": pairs})
    finally:
        conn.close()
    (out / "graph.json").write_text(json.dumps(graph, separators=(",", ":"), ensure_ascii=False))
    (out / "queries.json").write_text(json.dumps({"schema": SCHEMA, "queries": QUERIES}, indent=1))
    return str(out / "graph.json")
