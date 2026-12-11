"""chesterton: ask the decision graph why the fence is there before you move it."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import relate

from . import __version__
from .embed import embed
from .queries import QUERIES

def _default_store() -> str:
    if os.environ.get("CHESTERTON_STORE"):
        return os.environ["CHESTERTON_STORE"]
    here = Path("data/relate.rl")
    if here.exists():
        return str(here)
    return str(Path(__file__).resolve().parent.parent / "data" / "relate.rl")


DEFAULT_STORE = _default_store()
CODE_KINDS = ["code", "test"]
# commits touching more files than this (imports, mass renames) are not evidence that two files belong together
BULK_COMMIT = 200
ALL_KINDS = ["code", "test", "doc", "other"]


def _open(store: str, read_only: bool = True):
    if not os.path.exists(store):
        sys.exit(f"store not found: {store}\nrun `chesterton ingest <repo> --store {store}` first")
    return relate.connect(store, read_only=read_only)


def run_query(store: str, name: str, **params):
    conn = _open(store)
    try:
        return conn.execute(QUERIES[name], params).fetchall()
    finally:
        conn.close()


def fts_query(text: str) -> str:
    """Make free text safe for the full-text parser: words only, OR-ed."""
    words = re.findall(r"[A-Za-z0-9_]+", text)
    return " ".join(words) if words else "*"


def normalize_id(value: str) -> str:
    m = re.search(r"(\d{1,5})", value)
    if not m:
        sys.exit(f"not an ADR id: {value}")
    return f"ADR-{int(m.group(1)):04d}"


def normalize_path(store: str, path: str) -> str:
    p = path.replace("\\", "/").lstrip("./") if not path.startswith("../") else path
    conn = _open(store)
    try:
        if conn.execute("MATCH (f:File {path: $p}) RETURN f.path AS p", {"p": p}).fetchall():
            return p
        hits = conn.execute(
            "MATCH (f:File) WHERE f.path ENDS WITH $p RETURN f.path AS p ORDER BY size(f.path) LIMIT 5", {"p": p}
        ).fetchall()
    finally:
        conn.close()
    if len(hits) == 1:
        return hits[0]["p"]
    if hits:
        sys.exit("ambiguous path, did you mean:\n  " + "\n  ".join(h["p"] for h in hits))
    sys.exit(f"file not in the graph: {path}")


def emit(obj, as_json: bool) -> bool:
    if as_json:
        print(json.dumps(obj, indent=2, default=str))
        return True
    return False


def wrap(text: str, indent: str = "    ") -> str:
    return textwrap.fill(text or "", width=100, initial_indent=indent, subsequent_indent=indent)


# ---------------------------------------------------------------- commands --

def cmd_ingest(a):
    from .gitsource import snapshot
    from .store import write_snapshot

    snap = snapshot(a.repo, a.rev, a.adr_dir, a.max_commits, a.name)
    print(f"read {len(snap.decisions)} decisions from {snap.adr_dir}, {len(snap.citations)} file->ADR citations, "
          f"{len(snap.commits)} commits, {len(snap.releases)} releases", file=sys.stderr)
    Path(a.store).parent.mkdir(parents=True, exist_ok=True)
    stats = write_snapshot(snap, a.store)
    if not emit(stats, a.json):
        print(f"wrote {a.store}")
        for k, v in stats["nodes"].items():
            print(f"  ({k}) {v}")
        for k, v in stats["relationships"].items():
            print(f"  [:{k}] {v}")


def cmd_why(a):
    path = normalize_path(a.store, a.path)
    decisions = run_query(a.store, "why", path=path, k=a.k, bulk=BULK_COMMIT)
    people = run_query(a.store, "why_people", path=path)
    history = run_query(a.store, "why_history", path=path)
    if emit({"file": path, "decisions": decisions, "people": people, "history": history}, a.json):
        return
    print(f"# Why is {path} the way it is?\n")
    if not decisions:
        print("No recorded decision is connected to this file.")
    for d in decisions:
        flag = ""
        if d["current"]:
            flag = f"  -> SUPERSEDED, now in force: {', '.join(d['current'])}"
        print(f"* {d['id']} [{d['status']}] {d['title']}  (score {d['score']}){flag}")
        print(f"    evidence: {'; '.join(d['evidence'])}")
        if a.verbose and d.get("summary"):
            print(wrap(d["summary"], "    > "))
    if people:
        print("\nAsk: " + ", ".join(f"{p['name']} ({p['commits']} commits)" for p in people))
    if history:
        print("\nRecent changes:")
        for h in history:
            print(f"  {h['date']} {h['commit']} {h['subject'][:80]}  [{h['shipped_in'] or 'unreleased'}]")


def cmd_ask(a):
    question = " ".join(a.question)
    rows = run_query(a.store, "ask", q=fts_query(question), v=embed(question), k=a.k)
    if emit({"question": question, "results": rows}, a.json):
        return
    print(f"# {question}\n")
    for r in rows:
        cur = f"  -> superseded, see {', '.join(r['current'])}" if r["current"] else ""
        print(f"* {r['id']} [{r['status']}] {r['title']}{cur}")
        print(f"    rrf {r['rrf']}  (full-text rank {r['fulltext_rank'] or '-'}, vector rank {r['vector_rank'] or '-'})")
        if r["code"]:
            print(f"    governs: {', '.join(r['code'])}")
        if a.verbose and r.get("summary"):
            print(wrap(r["summary"], "    > "))


def cmd_stale(a):
    kinds = ALL_KINDS if a.all else CODE_KINDS
    rows = run_query(a.store, "stale", kinds=kinds, limit=a.limit)
    summary = run_query(a.store, "stale_summary", kinds=kinds)
    if emit({"top": summary, "citations": rows}, a.json):
        return
    print("# Citations of decisions that are no longer in force\n")
    print("Most-cited retired decisions:")
    for s in summary:
        print(f"  {s['decision']} [{s['status']}] cited by {s['files']} files ({s['mentions']} mentions)")
    print(f"\nFirst {len(rows)} citations (file:line -> decision -> what replaced it):")
    for r in rows:
        lines = ",".join(str(x) for x in r["lines"][:5])
        repl = ", ".join(r["now_in_force"]) or "(no successor recorded)"
        print(f"  {r['file']}:{lines}  {r['cites']} [{r['status']}] -> {repl}")
    if a.fail and rows:
        sys.exit(3)


def cmd_impact(a):
    did = normalize_id(a.id)
    kinds = ALL_KINDS if a.all else CODE_KINDS
    rows = run_query(a.store, "impact", id=did, kinds=kinds, limit=a.limit)
    dirs = run_query(a.store, "impact_dirs", id=did, kinds=kinds)
    if emit({"decision": did, "files": rows, "dirs": dirs}, a.json):
        return
    print(f"# If {did} changes, look at:\n")
    for d in dirs:
        print(f"  {d['dir']}/  ({d['files']} files)")
    print()
    for r in rows:
        how = "cites it directly" if r["hops"] == 0 else f"{r['hops']} hop(s) away via {', '.join(r['via'])}"
        print(f"  {r['file']}  [{r['kind']}]  {how}")


def cmd_show(a):
    did = normalize_id(a.id)
    rows = run_query(a.store, "decision", id=did)
    if not rows:
        sys.exit(f"{did} is not in the graph")
    d = rows[0]
    lineage = run_query(a.store, "lineage", id=did)
    experts = run_query(a.store, "experts", id=did)
    if emit({"decision": d, "lineage": lineage, "experts": experts}, a.json):
        return
    print(f"# {d['id']}: {d['title']}\n")
    print(f"status {d['status']} · area {d['area']} · date {d['date']} · {d['path']}")
    if d["introduced_by"]:
        print(f"introduced by {d['introduced_by']} in {d['introduced_in']}, first shipped in {d['first_release'] or 'unreleased'}")
    print(wrap(d["summary"], "  > "))
    for key in ("supersedes", "superseded_by"):
        if d[key]:
            print(f"{key.replace('_', ' ')}: " + "; ".join(d[key]))
    print(f"references {d['references_out']} decisions, referenced by {d['referenced_by']}, cited by {d['cited_by_files']} files")
    if lineage:
        print("lineage: " + "; ".join(f"{x['newer']} supersedes {x['older']}" for x in lineage))
    if experts:
        print("people who know it: " + ", ".join(f"{e['name']}" for e in experts))
    if d["commits"]:
        print("commits naming it:")
        for c in d["commits"]:
            print("  " + c[:110])


def cmd_stats(a):
    rows = run_query(a.store, "stats")
    if emit(rows[0] if rows else {}, a.json):
        return
    for k, v in (rows[0] if rows else {}).items():
        print(f"{k:>14}: {v}")


def cmd_cypher(a):
    conn = _open(a.store)
    try:
        params = json.loads(a.params) if a.params else {}
        rows = conn.execute(a.statement, params).fetchall()
    finally:
        conn.close()
    print(json.dumps(rows, indent=2, default=str))


def cmd_mcp(a):
    exe = shutil.which("relate")
    if not exe:
        sys.exit("the relate CLI is not on PATH: curl -sSfL https://relatedb.ai/install.sh | bash")
    os.execv(exe, [exe, "serve", "--mcp", "stdio", "--database", a.store, "--read-only"])


def cmd_export_web(a):
    from .webexport import export

    out = export(a.store, a.out)
    print(f"wrote {out}")


def main(argv=None):
    p = argparse.ArgumentParser(prog="chesterton", description=__doc__)
    p.add_argument("--version", action="version", version=f"chesterton {__version__} (relate-db {relate.__version__})")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_, description=help_)
        sp.add_argument("--json", action="store_true", help="machine-readable output")
        sp.add_argument("--store", default=DEFAULT_STORE,
                        help="Relate store, a single .rl file (default: data/relate.rl, the bundled Relate repo graph)")
        sp.set_defaults(fn=fn)
        return sp

    sp = add("ingest", cmd_ingest, "read a git repo (checkout or bare clone) into a Relate store")
    sp.add_argument("repo")
    sp.add_argument("--rev", default="HEAD")
    sp.add_argument("--adr-dir", default=None, help="ADR folder (auto-detected: docs/adr, docs/decisions, ...)")
    sp.add_argument("--max-commits", type=int, default=None)
    sp.add_argument("--name", default=None, help="display name of the repo")

    sp = add("why", cmd_why, "decisions that shaped a file, who to ask, recent history")
    sp.add_argument("path")
    sp.add_argument("-k", type=int, default=8)
    sp.add_argument("-v", "--verbose", action="store_true")

    sp = add("ask", cmd_ask, "hybrid (full-text + vector, RRF) search over decisions, expanded through the graph")
    sp.add_argument("question", nargs="+")
    sp.add_argument("-k", type=int, default=6)
    sp.add_argument("-v", "--verbose", action="store_true")

    sp = add("stale", cmd_stale, "code that cites superseded, retired or non-existent decisions")
    sp.add_argument("--limit", type=int, default=25)
    sp.add_argument("--all", action="store_true", help="include docs, not only code and tests")
    sp.add_argument("--fail", action="store_true", help="exit 3 when anything is found (for CI)")

    sp = add("impact", cmd_impact, "files governed by a decision and by decisions that build on it")
    sp.add_argument("id")
    sp.add_argument("--limit", type=int, default=20)
    sp.add_argument("--all", action="store_true")

    sp = add("show", cmd_show, "one decision: status, lineage, who wrote it, where it shipped")
    sp.add_argument("id")

    add("stats", cmd_stats, "what is in the store")

    sp = add("cypher", cmd_cypher, "run any read-only Cypher statement against the store")
    sp.add_argument("statement")
    sp.add_argument("--params", default=None, help="JSON object of $parameters")

    add("mcp", cmd_mcp, "serve the store read-only over MCP (stdio) for coding agents")

    sp = add("export-web", cmd_export_web, "export the graph + queries for the browser (WASM) demo")
    sp.add_argument("--out", default="docs/data")

    a = p.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
