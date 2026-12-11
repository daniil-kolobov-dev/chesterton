"""The Cypher behind every Chesterton command.

These strings are the single source of truth: the CLI runs them through the
embedded Python engine, ``chesterton export-web`` copies them into
``docs/queries.json`` and the browser demo runs the very same statements on the
WebAssembly engine.
"""
from __future__ import annotations

# A decision is "live" when nothing supersedes it.  `current` walks the
# SUPERSEDES chain forward to the decision(s) that are in force today.
_CURRENT = """OPTIONAL MATCH (d)<-[:SUPERSEDES*1..8]-(s:Decision)
WHERE NOT EXISTS { (s)<-[:SUPERSEDES]-(:Decision) }"""

QUERIES: dict[str, str] = {}

QUERIES["why"] = f"""
MATCH (f:File {{path: $path}})
CALL (f) {{
  MATCH (f)-[c:CITES]->(d:Decision)
  RETURN d, 3.0 * c.count AS w, 'cited in this file, line ' + toString(c.lines[0]) AS via
  UNION ALL
  MATCH (f)<-[:TOUCHED]-(cm:Commit)-[:CITES]->(d:Decision)
  RETURN d, 2.0 / (1.0 + log(toFloat(coalesce(cm.files, 1)))) AS w, 'commit ' + cm.short + ' names it' AS via
  UNION ALL
  MATCH (f)<-[:TOUCHED]-(cm:Commit)-[:TOUCHED]->(:File)<-[:DOCUMENTED_IN]-(d:Decision)
  WHERE cm.files <= $bulk
  RETURN d, 1.0 / (1.0 + log(toFloat(coalesce(cm.files, 1)))) AS w, 'ADR edited together with this file in ' + cm.short AS via
  UNION ALL
  MATCH (f)-[:IN_DIR]->(:Dir)<-[:IN_DIR]-(g:File)-[c:CITES]->(d:Decision)
  WHERE g <> f AND g.kind IN ['code', 'test']
  RETURN d, 0.2 * c.count AS w, 'cited next door in ' + g.name AS via
}}
WITH d, sum(w) AS score, collect(DISTINCT via)[0..3] AS evidence
ORDER BY score DESC, d.id LIMIT $k
{_CURRENT}
WITH d, score, evidence, collect(DISTINCT s.id) AS current
RETURN d.id AS id, d.title AS title, d.status AS status, round(score, 2) AS score,
       evidence, current, d.summary AS summary
ORDER BY score DESC, id
"""

QUERIES["why_people"] = """
MATCH (f:File {path: $path})<-[:TOUCHED]-(c:Commit)<-[:AUTHORED]-(p:Person)
WHERE NOT p.bot
RETURN p.name AS name, count(c) AS commits, max(c.date) AS last_change
ORDER BY commits DESC, name LIMIT 3
"""

QUERIES["why_history"] = """
MATCH (f:File {path: $path})<-[:TOUCHED]-(c:Commit)
OPTIONAL MATCH (c)-[:SHIPPED_IN]->(r:Release)
RETURN c.short AS commit, substring(c.date, 0, 10) AS date, c.subject AS subject, r.tag AS shipped_in
ORDER BY c.date DESC LIMIT 5
"""

QUERIES["ask"] = f"""
CALL () {{
  MATCH (d:Decision)
  SEARCH d IN (VECTOR INDEX decision_embedding FOR $v LIMIT 30) SCORE AS s
  WITH d ORDER BY s DESC, d.id
  WITH collect(d) AS ds
  UNWIND range(0, size(ds) - 1) AS i
  RETURN ds[i] AS d, 'vector' AS list, i + 1 AS rank
  UNION ALL
  MATCH (d:Decision)
  SEARCH d IN (FULLTEXT INDEX decision_text FOR $q LIMIT 30) SCORE AS s
  WITH d ORDER BY s DESC, d.id
  WITH collect(d) AS ds
  UNWIND range(0, size(ds) - 1) AS i
  RETURN ds[i] AS d, 'fulltext' AS list, i + 1 AS rank
}}
WITH d, sum(1.0 / (60 + rank)) AS rrf,
     min(CASE list WHEN 'vector' THEN rank END) AS vector_rank,
     min(CASE list WHEN 'fulltext' THEN rank END) AS fulltext_rank
ORDER BY rrf DESC, d.id LIMIT $k
{_CURRENT}
WITH d, rrf, vector_rank, fulltext_rank, collect(DISTINCT s.id) AS current
RETURN d.id AS id, d.title AS title, d.status AS status, round(rrf, 4) AS rrf,
       vector_rank, fulltext_rank, current,
       COLLECT {{ MATCH (f:File)-[c:CITES]->(d) WHERE f.kind IN ['code', 'test']
                 RETURN f.path ORDER BY c.count DESC, f.path LIMIT 4 }} AS code,
       d.summary AS summary
ORDER BY rrf DESC, id
"""

QUERIES["stale"] = f"""
MATCH (f:File)-[c:CITES]->(d:Decision)
WHERE f.kind IN $kinds
  AND (d.missing OR d.status IN ['superseded', 'deprecated', 'rejected']
       OR EXISTS {{ (d)<-[:SUPERSEDES]-(:Decision) }})
{_CURRENT}
WITH f, c, d, collect(DISTINCT s.id) AS current
RETURN f.path AS file, c.lines AS lines, d.id AS cites, d.status AS status, current AS now_in_force
ORDER BY file, cites LIMIT $limit
"""

QUERIES["stale_summary"] = """
MATCH (f:File)-[c:CITES]->(d:Decision)
WHERE f.kind IN $kinds
  AND (d.missing OR d.status IN ['superseded', 'deprecated', 'rejected']
       OR EXISTS { (d)<-[:SUPERSEDES]-(:Decision) })
RETURN d.id AS decision, d.status AS status, count(DISTINCT f) AS files, sum(c.count) AS mentions
ORDER BY files DESC, decision LIMIT 10
"""

QUERIES["impact"] = """
MATCH (d:Decision {id: $id})
MATCH p = (d)<-[:REFERENCES*0..2]-(x:Decision)
WITH x, min(length(p)) AS hops
MATCH (x)<-[c:CITES]-(f:File)
WHERE f.kind IN $kinds
WITH f, min(hops) AS hops, collect(DISTINCT x.id)[0..3] AS via, sum(c.count) AS mentions
RETURN f.path AS file, f.kind AS kind, hops, via, mentions
ORDER BY hops, mentions DESC, file LIMIT $limit
"""

QUERIES["impact_dirs"] = """
MATCH (d:Decision {id: $id})
MATCH p = (d)<-[:REFERENCES*0..2]-(x:Decision)
WITH DISTINCT x
MATCH (x)<-[:CITES]-(f:File)-[:IN_DIR]->(dir:Dir)
WHERE f.kind IN $kinds
RETURN dir.path AS dir, count(DISTINCT f) AS files
ORDER BY files DESC, dir LIMIT 8
"""

QUERIES["decision"] = """
MATCH (d:Decision {id: $id})
OPTIONAL MATCH (d)-[:INTRODUCED_BY]->(ic:Commit)<-[:AUTHORED]-(author:Person)
OPTIONAL MATCH (ic)-[:SHIPPED_IN]->(rel:Release)
RETURN d.id AS id, d.title AS title, d.status AS status, d.date AS date, d.area AS area, d.path AS path,
       d.summary AS summary,
       author.name AS introduced_by, ic.short AS introduced_in, rel.tag AS first_release,
       COLLECT { MATCH (d)-[:SUPERSEDES]->(o:Decision) RETURN o.id + ' ' + o.title ORDER BY o.id } AS supersedes,
       COLLECT { MATCH (d)<-[:SUPERSEDES]-(n:Decision) RETURN n.id + ' ' + n.title ORDER BY n.id } AS superseded_by,
       COLLECT { MATCH (d)-[:TAGGED]->(t:Topic) RETURN t.name ORDER BY t.name } AS topics,
       COUNT { (d)-[:REFERENCES]->(:Decision) } AS references_out,
       COUNT { (d)<-[:REFERENCES]-(:Decision) } AS referenced_by,
       COUNT { (:File)-[:CITES]->(d) } AS cited_by_files,
       COLLECT { MATCH (c:Commit)-[:CITES]->(d) RETURN c.short + ' ' + c.subject ORDER BY c.date DESC LIMIT 5 } AS commits
"""

QUERIES["lineage"] = """
MATCH (d:Decision {id: $id})
CALL (d) {
  MATCH (d)-[:SUPERSEDES*0..8]->(x:Decision) RETURN x
  UNION
  MATCH (d)<-[:SUPERSEDES*0..8]-(x:Decision) RETURN x
}
WITH collect(x) AS chain
UNWIND chain AS x
MATCH (x)-[:SUPERSEDES]->(y:Decision)
WHERE y IN chain
RETURN x.id AS newer, x.status AS newer_status, y.id AS older, y.status AS older_status
ORDER BY newer, older
"""

QUERIES["experts"] = """
MATCH (d:Decision {id: $id})
CALL (d) {
  MATCH (d)-[:INTRODUCED_BY]->(:Commit)<-[:AUTHORED]-(p:Person) RETURN p, 3 AS w
  UNION ALL
  MATCH (d)<-[:CITES]-(:Commit)<-[:AUTHORED]-(p:Person) RETURN p, 2 AS w
  UNION ALL
  MATCH (d)<-[:CITES]-(:File)<-[:TOUCHED]-(:Commit)<-[:AUTHORED]-(p:Person) RETURN p, 1 AS w
}
WITH p, sum(w) AS weight WHERE NOT p.bot
RETURN p.name AS name, weight ORDER BY weight DESC, name LIMIT 5
"""

QUERIES["stats"] = """
MATCH (r:Repo)
RETURN r.name AS repo, r.head AS head, r.adr_dir AS adr_dir, r.ingested_at AS ingested_at,
       COUNT { (:Decision {missing: false}) } AS decisions,
       COUNT { (d:Decision) WHERE EXISTS { (d)<-[:SUPERSEDES]-() } } AS superseded,
       COUNT { (:Decision {missing: true}) } AS dangling_ids,
       COUNT { ()-[:CITES]->(:Decision) } AS citations,
       COUNT { (f:File) WHERE EXISTS { (f)-[:CITES]->() } } AS citing_files,
       COUNT { (:Commit) } AS commits,
       COUNT { (:Release) } AS releases
"""
