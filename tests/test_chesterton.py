import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import relate

from chesterton import cli
from chesterton.embed import embed
from chesterton.gitsource import parse_decision, snapshot
from chesterton.queries import QUERIES

ROOT = Path(__file__).resolve().parent.parent
BUNDLED = ROOT / "data" / "relate.rl"


def q(store, name, **params):
    conn = relate.connect(store, read_only=True)
    try:
        return conn.execute(QUERIES[name], params).fetchall()
    finally:
        conn.close()


def run_cli(capsys, *args):
    cli.main(list(args))
    return capsys.readouterr().out


# ------------------------------------------------------------------ parsing --

def test_parse_madr_status_and_successor():
    d = parse_decision("docs/adr/0001-use-postgres.md",
                       "# 1. Use Postgres\n\n## Status\n\nSuperseded by [ADR-0003](0003-x.md)\n\n## Context\n\nSome long enough context paragraph here.\n")
    assert d.id == "ADR-0001"
    assert d.title == "Use Postgres"
    assert d.status == "superseded"
    assert d.superseded_by == {3}


def test_parse_frontmatter_wikilinks():
    raw = "---\ntitle: T\nstatus: proposed\nSUPERSEDES:\n  - \"[[adr/0084-old]]\"\nREFERENCES:\n  - \"[[adr/0051-x]]\"\n---\n\n# 0145. T\n\nBody mentions ADR-0072 too, which is long enough.\n"
    d = parse_decision("docs/adr/0145-t.md", raw)
    assert d.number == 145 and d.status == "proposed"
    assert d.supersedes == {84}
    assert {51, 72} <= d.references


def test_snapshot_reads_everything(toy_repo):
    s = snapshot(str(toy_repo))
    assert s.adr_dir == "docs/adr"
    assert sorted(s.decisions) == [1, 2, 3]
    assert s.decisions[1].superseded_by == {3}
    assert ("src/ghost.py", 42) in s.citations
    assert [t for t, _ in s.releases] == ["v0.1.0", "v0.2.0"]
    assert len(s.commits) == 4
    first = s.commits[-1]
    assert first.pr == 1 and first.cites == {1}
    assert s.shipped_in[first.sha] == "v0.1.0"


# -------------------------------------------------------------------- graph --

def test_graph_counts(toy_store):
    conn = relate.connect(toy_store, read_only=True)
    try:
        n = {r["l"]: r["n"] for r in conn.execute("MATCH (n) UNWIND labels(n) AS l RETURN l, count(*) AS n").fetchall()}
        r = {x["t"]: x["n"] for x in conn.execute("MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS n").fetchall()}
    finally:
        conn.close()
    assert n["Decision"] == 4  # three ADRs + the dangling ADR-0042
    assert n["Release"] == 2 and n["Commit"] == 4 and n["Person"] == 2
    assert r["SUPERSEDES"] == 1
    assert r["REFERENCES"] >= 1
    assert r["CITES"] >= 5


def test_why_ranks_direct_citation_and_points_to_successor(toy_store):
    rows = q(toy_store, "why", path="src/db.py", k=5, bulk=200)
    assert rows[0]["id"] == "ADR-0001"
    assert rows[0]["current"] == ["ADR-0003"]
    assert any("cited in this file" in e for e in rows[0]["evidence"])
    people = q(toy_store, "why_people", path="src/db.py")
    assert people[0]["name"] == "Ada"
    hist = q(toy_store, "why_history", path="src/db.py")
    assert [h["shipped_in"] for h in hist] == ["v0.2.0", "v0.1.0"]


def test_stale_finds_superseded_and_dangling(toy_store):
    rows = q(toy_store, "stale", kinds=["code", "test"], limit=50)
    found = {(r["file"], r["cites"]): r for r in rows}
    assert found[("src/db.py", "ADR-0001")]["now_in_force"] == ["ADR-0003"]
    assert found[("src/ghost.py", "ADR-0042")]["status"] == "missing"
    assert ("src/cache.py", "ADR-0002") not in found  # accepted, in force


def test_impact_follows_references(toy_store):
    rows = q(toy_store, "impact", id="ADR-0001", kinds=["code", "test"], limit=20)
    by_file = {r["file"]: r for r in rows}
    assert by_file["src/db.py"]["hops"] == 0
    assert by_file["src/cache.py"]["hops"] == 1  # ADR-0002 references ADR-0001
    assert by_file["src/cache.py"]["via"] == ["ADR-0002"]


def test_hybrid_ask(toy_store):
    text = "redis latency cache"
    rows = q(toy_store, "ask", q=cli.fts_query(text), v=embed(text), k=3)
    assert rows[0]["id"] == "ADR-0002"
    assert rows[0]["fulltext_rank"] == 1
    assert "src/cache.py" in rows[0]["code"]
    # a typo only the trigram vector can match
    rows = q(toy_store, "ask", q=cli.fts_query("embeded graf"), v=embed("embeded graf"), k=3)
    assert rows[0]["id"] == "ADR-0003"


def test_decision_details(toy_store):
    d = q(toy_store, "decision", id="ADR-0003")[0]
    assert d["introduced_by"] == "Ada" and d["first_release"] == "v0.2.0"
    assert d["supersedes"] == ["ADR-0001 Use Postgres for orders"]
    lineage = q(toy_store, "lineage", id="ADR-0001")
    assert lineage == [{"newer": "ADR-0003", "newer_status": "accepted", "older": "ADR-0001", "older_status": "superseded"}]


# ---------------------------------------------------------------------- cli --

def test_cli_json_roundtrip(toy_store, capsys):
    out = json.loads(run_cli(capsys, "why", "db.py", "--store", toy_store, "--json"))
    assert out["file"] == "src/db.py" and out["decisions"][0]["id"] == "ADR-0001"
    out = json.loads(run_cli(capsys, "stats", "--store", toy_store, "--json"))
    assert out["decisions"] == 3 and out["dangling_ids"] == 1 and out["superseded"] == 1
    out = run_cli(capsys, "show", "3", "--store", toy_store)
    assert "Embed the order graph" in out
    with pytest.raises(SystemExit) as e:
        cli.main(["stale", "--store", toy_store, "--fail"])
    assert e.value.code == 3


def test_ingest_cli_and_web_export(toy_repo, tmp_path, capsys):
    store = str(tmp_path / "g.rl")
    run_cli(capsys, "ingest", str(toy_repo), "--store", store)
    assert os.path.getsize(store) > 0
    run_cli(capsys, "export-web", "--store", store, "--out", str(tmp_path / "web"))
    graph = json.loads((tmp_path / "web" / "graph.json").read_text())
    assert len(graph["nodes"]["Decision"]["rows"]) == 4
    queries = json.loads((tmp_path / "web" / "queries.json").read_text())
    assert set(QUERIES) == set(queries["queries"])


# --------------------------------------------------- browser parity, bundle --

@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_js_embedding_matches_python():
    texts = ["WAL replay torn tail", "opfs://persist in the browser", "Ünïcödé ok 123"]
    script = (
        "import { embed } from './docs/embed.js';"
        f"console.log(JSON.stringify({json.dumps(texts)}.map(t => embed(t))));"
    )
    out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True, check=True)
    js = json.loads(out.stdout)
    for t, v in zip(texts, js):
        py = embed(t)
        assert max(abs(a - b) for a, b in zip(py, v)) < 1e-5


@pytest.mark.skipif(not BUNDLED.exists(), reason="bundled store not built")
def test_bundled_relate_store():
    stats = q(str(BUNDLED), "stats")[0]
    assert stats["repo"] == "relatedb/relate"
    assert stats["decisions"] >= 800
    assert stats["citations"] > 10000
    rows = q(str(BUNDLED), "why", path="surfaces/relate-wasm/src/lib.rs", k=3, bulk=200)
    assert rows[0]["id"] == "ADR-0145"
