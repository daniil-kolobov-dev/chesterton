"""Write a RepoSnapshot into a Relate store.

The graph (all keys are MERGE keys, so re-running an ingest is idempotent):

    (:Decision {id, number, title, status, date, area, summary, text, embedding})
    (:Decision)-[:SUPERSEDES]->(:Decision)
    (:Decision)-[:REFERENCES]->(:Decision)
    (:Decision)-[:IN_AREA]->(:Area {name})
    (:Decision)-[:TAGGED]->(:Topic {name})
    (:Decision)-[:DOCUMENTED_IN]->(:File)
    (:Decision)-[:INTRODUCED_BY]->(:Commit)
    (:File {path, name, ext, kind, dir})-[:IN_DIR]->(:Dir {path})-[:IN_DIR]->(:Dir)
    (:File)-[:CITES {count, lines}]->(:Decision)           # "ADR-0145" in a code comment
    (:Person {id, name, bot})-[:AUTHORED]->(:Commit {sha, short, subject, date, pr})
    (:Commit)-[:TOUCHED {added, deleted}]->(:File)
    (:Commit)-[:CITES]->(:Decision)                         # ADR named in the commit message
    (:Commit)-[:SHIPPED_IN]->(:Release {tag, date, ord})
    (:Repo {name, head, rev, adr_dir, ingested_at})
"""
from __future__ import annotations

import datetime as dt
import os
from pathlib import PurePosixPath

import relate

from .embed import DIM, embed
from .gitsource import RepoSnapshot, adr_id, file_kind

BATCH = 1500

SCHEMA = [
    "CREATE CONSTRAINT decision_id IF NOT EXISTS FOR (n:Decision) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT file_path IF NOT EXISTS FOR (n:File) REQUIRE n.path IS UNIQUE",
    "CREATE CONSTRAINT dir_path IF NOT EXISTS FOR (n:Dir) REQUIRE n.path IS UNIQUE",
    "CREATE CONSTRAINT commit_sha IF NOT EXISTS FOR (n:Commit) REQUIRE n.sha IS UNIQUE",
    "CREATE CONSTRAINT person_id IF NOT EXISTS FOR (n:Person) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT release_tag IF NOT EXISTS FOR (n:Release) REQUIRE n.tag IS UNIQUE",
    "CREATE CONSTRAINT topic_name IF NOT EXISTS FOR (n:Topic) REQUIRE n.name IS UNIQUE",
    "CREATE CONSTRAINT area_name IF NOT EXISTS FOR (n:Area) REQUIRE n.name IS UNIQUE",
    "CREATE INDEX commit_pr IF NOT EXISTS FOR (n:Commit) ON (n.pr)",
    "CREATE INDEX decision_number IF NOT EXISTS FOR (n:Decision) ON (n.number)",
    "CREATE FULLTEXT INDEX decision_text IF NOT EXISTS FOR (n:Decision) ON EACH [n.title, n.text]",
    "CREATE FULLTEXT INDEX commit_subject IF NOT EXISTS FOR (n:Commit) ON EACH [n.subject]",
    "CREATE VECTOR INDEX decision_embedding IF NOT EXISTS FOR (n:Decision) ON (n.embedding) "
    f"OPTIONS {{indexConfig: {{`vector.dimensions`: {DIM}, `vector.similarity_function`: 'cosine'}}}}",
]


def decision_embedding_text(title: str, summary: str, tags: list[str], area: str | None) -> str:
    """What the vector of a decision is computed from: the title twice, the topics and the summary.

    Short and focused on purpose; the long body is covered by the full-text index."""
    return "\n".join([title, title, " ".join(tags), area or "", summary])


def _chunks(rows, n=BATCH):
    for i in range(0, len(rows), n):
        yield rows[i : i + n]


def _run(conn, query: str, rows: list[dict]) -> None:
    for chunk in _chunks(rows):
        conn.execute(query, {"rows": chunk})


def _dirs_of(path: str) -> list[str]:
    parts = PurePosixPath(path).parts[:-1]
    return ["/".join(parts[: i + 1]) for i in range(len(parts))]


def write_snapshot(snap: RepoSnapshot, store_path: str, fresh: bool = True) -> dict:
    if fresh and os.path.exists(store_path):
        if os.path.isdir(store_path):
            raise SystemExit(f"{store_path} is a directory store; remove it or pick a .rl path")
        os.remove(store_path)
    conn = relate.connect(store_path)
    try:
        for stmt in SCHEMA:
            conn.execute(stmt)
        conn.autocommit = False

        # ---- files and directories -------------------------------------------------
        files: dict[str, dict] = {}

        def add_file(path: str) -> None:
            if path not in files:
                pp = PurePosixPath(path)
                files[path] = {
                    "path": path,
                    "name": pp.name,
                    "ext": pp.suffix.lower(),
                    "kind": file_kind(path),
                    "dir": str(pp.parent) if str(pp.parent) != "." else "",
                }

        for d in snap.decisions.values():
            add_file(d.path)
        for (path, _num) in snap.citations:
            add_file(path)
        for c in snap.commits:
            for (path, _a, _d) in c.files:
                add_file(path)
        dirs: set[str] = set()
        for path in files:
            dirs.update(_dirs_of(path))
        _run(conn, "UNWIND $rows AS r MERGE (d:Dir {path: r.path}) SET d.name = r.name, d.depth = r.depth",
             [{"path": p, "name": PurePosixPath(p).name, "depth": p.count("/") + 1} for p in sorted(dirs)])
        _run(conn, "UNWIND $rows AS r MATCH (c:Dir {path: r.child}), (p:Dir {path: r.parent}) MERGE (c)-[:IN_DIR]->(p)",
             [{"child": p, "parent": str(PurePosixPath(p).parent)} for p in sorted(dirs) if "/" in p])
        _run(conn, "UNWIND $rows AS r MERGE (f:File {path: r.path}) "
                   "SET f.name = r.name, f.ext = r.ext, f.kind = r.kind, f.dir = r.dir", list(files.values()))
        _run(conn, "UNWIND $rows AS r MATCH (f:File {path: r.path}), (d:Dir {path: r.dir}) MERGE (f)-[:IN_DIR]->(d)",
             [f for f in files.values() if f["dir"]])
        conn.commit()

        # ---- decisions ---------------------------------------------------------------
        cited = {num for (_p, num) in snap.citations} | {n for c in snap.commits for n in c.cites}
        known = set(snap.decisions)
        drows = []
        for d in snap.decisions.values():
            drows.append({
                "id": d.id, "number": d.number, "title": d.title, "status": d.status, "date": d.date,
                "area": d.area, "summary": d.summary, "text": d.text, "path": d.path,
                "embedding": embed(decision_embedding_text(d.title, d.summary, d.tags, d.area)),
            })
        _run(conn, f"""UNWIND $rows AS r MERGE (d:Decision {{id: r.id}})
            SET d.number = r.number, d.title = r.title, d.status = r.status, d.date = r.date,
                d.area = r.area, d.summary = r.summary, d.text = r.text, d.path = r.path,
                d.missing = false, d.embedding = vector(r.embedding, {DIM}, FLOAT32)
            WITH d, r MATCH (f:File {{path: r.path}}) MERGE (d)-[:DOCUMENTED_IN]->(f)""", drows)
        # citations of decision numbers that do not exist in the ADR folder (dangling)
        _run(conn, "UNWIND $rows AS r MERGE (d:Decision {id: r.id}) "
                   "ON CREATE SET d.number = r.number, d.title = '(no such ADR in the repo)', "
                   "d.status = 'missing', d.missing = true",
             [{"id": adr_id(n), "number": n} for n in sorted(cited - known)])
        _run(conn, "UNWIND $rows AS r MATCH (d:Decision {id: r.id}) MERGE (a:Area {name: r.area}) MERGE (d)-[:IN_AREA]->(a)",
             [{"id": d.id, "area": d.area} for d in snap.decisions.values() if d.area])
        _run(conn, "UNWIND $rows AS r MATCH (d:Decision {id: r.id}) MERGE (t:Topic {name: r.tag}) MERGE (d)-[:TAGGED]->(t)",
             [{"id": d.id, "tag": t} for d in snap.decisions.values() for t in d.tags])
        _run(conn, "UNWIND $rows AS r MATCH (a:Decision {id: r.a}), (b:Decision {id: r.b}) MERGE (a)-[:SUPERSEDES]->(b)",
             [{"a": d.id, "b": adr_id(n)} for d in snap.decisions.values() for n in sorted(d.supersedes) if n in known])
        _run(conn, "UNWIND $rows AS r MATCH (a:Decision {id: r.a}), (b:Decision {id: r.b}) MERGE (a)-[:REFERENCES]->(b)",
             [{"a": d.id, "b": adr_id(n)} for d in snap.decisions.values()
              for n in sorted(d.references) if n in known])
        conn.commit()

        # ---- code citations ------------------------------------------------------------
        crow = [{"path": p, "id": adr_id(n), "count": len(lines), "lines": sorted(set(lines))[:25]}
                for (p, n), lines in snap.citations.items()]
        _run(conn, "UNWIND $rows AS r MATCH (f:File {path: r.path}), (d:Decision {id: r.id}) "
                   "MERGE (f)-[c:CITES]->(d) SET c.count = r.count, c.lines = r.lines", crow)
        conn.commit()

        # ---- people, commits, releases ---------------------------------------------
        people = {}
        for c in snap.commits:
            people.setdefault(c.author_id, {"id": c.author_id, "name": c.author_name, "bot": c.bot})
        _run(conn, "UNWIND $rows AS r MERGE (p:Person {id: r.id}) SET p.name = r.name, p.bot = r.bot", list(people.values()))
        _run(conn, "UNWIND $rows AS r MERGE (r2:Release {tag: r.tag}) SET r2.date = r.date, r2.ord = r.ord",
             [{"tag": t, "date": d, "ord": i} for i, (t, d) in enumerate(snap.releases)])
        crows = [{"sha": c.sha, "short": c.sha[:8], "subject": c.subject, "date": c.date, "pr": c.pr,
                  "files": len(c.files), "author": c.author_id, "release": snap.shipped_in.get(c.sha)}
                 for c in snap.commits]
        _run(conn, """UNWIND $rows AS r MERGE (c:Commit {sha: r.sha})
            SET c.short = r.short, c.subject = r.subject, c.date = r.date, c.pr = r.pr, c.files = r.files
            WITH c, r MATCH (p:Person {id: r.author}) MERGE (p)-[:AUTHORED]->(c)""", crows)
        _run(conn, "UNWIND $rows AS r MATCH (c:Commit {sha: r.sha}), (rel:Release {tag: r.release}) MERGE (c)-[:SHIPPED_IN]->(rel)",
             [r for r in crows if r["release"]])
        conn.commit()
        trows = [{"sha": c.sha, "path": p, "added": a, "deleted": dl} for c in snap.commits for (p, a, dl) in c.files]
        _run(conn, "UNWIND $rows AS r MATCH (c:Commit {sha: r.sha}), (f:File {path: r.path}) "
                   "MERGE (c)-[t:TOUCHED]->(f) SET t.added = r.added, t.deleted = r.deleted", trows)
        conn.commit()
        _run(conn, "UNWIND $rows AS r MATCH (c:Commit {sha: r.sha}), (d:Decision {id: r.id}) MERGE (c)-[:CITES]->(d)",
             [{"sha": c.sha, "id": adr_id(n)} for c in snap.commits for n in sorted(c.cites)])
        # the oldest commit that touched an ADR's markdown file introduced it
        intro: dict[str, tuple[str, str]] = {}
        path_to_id = {d.path: d.id for d in snap.decisions.values()}
        for c in snap.commits:  # git log is newest first, so the last hit wins
            for (p, _a, _d) in c.files:
                if p in path_to_id:
                    intro[path_to_id[p]] = (c.sha, c.date)
        _run(conn, "UNWIND $rows AS r MATCH (d:Decision {id: r.id}), (c:Commit {sha: r.sha}) MERGE (d)-[:INTRODUCED_BY]->(c)",
             [{"id": k, "sha": v[0]} for k, v in intro.items()])
        conn.execute("MERGE (r:Repo {name: $name}) SET r.head = $head, r.rev = $rev, r.adr_dir = $adr, r.ingested_at = $at",
                     {"name": snap.repo_name, "head": snap.head_sha, "rev": snap.rev, "adr": snap.adr_dir,
                      "at": dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()})
        conn.commit()
        conn.autocommit = True
        stats = stats_of(conn)
    finally:
        conn.close()
    return stats


def stats_of(conn) -> dict:
    labels = conn.execute("MATCH (n) UNWIND labels(n) AS l RETURN l AS label, count(*) AS n ORDER BY label").fetchall()
    rels = conn.execute("MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n ORDER BY type").fetchall()
    return {"nodes": {r["label"]: r["n"] for r in labels}, "relationships": {r["type"]: r["n"] for r in rels}}
