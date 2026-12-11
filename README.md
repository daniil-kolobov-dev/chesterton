# Chesterton

**Before you (or your coding agent) tear down a fence, find out why it was put up.**
Chesterton turns a repository's Architecture Decision Records, the code comments that cite them, and the git history around them into one Relate graph. You can then ask *why is this file the way it is*, *which decision is actually in force now*, *who to ask*, and *what breaks if a decision changes*, from the CLI, from a coding agent over MCP, or in the browser.

**Live demo (runs Relate's WebAssembly engine in your tab, nothing to install):** https://daniil-kolobov-dev.github.io/chesterton/
**Demo video (93 s):** https://vimeo.com/1254432988 (also attached to the [v0.1.0 release](https://github.com/daniil-kolobov-dev/chesterton/releases/tag/v0.1.0))

The bundled graph is the decision history of Relate itself: 808 ADRs, 10,687 file-to-ADR citations from 2,829 files, 1,532 commits, 11 people and 13 releases of [relatedb/relate](https://github.com/relatedb/relate).

![the browser demo answering "why is surfaces/relate-wasm/src/lib.rs the way it is?"](docs/screenshot.png)

## Use case

Codebases that take decisions seriously write them down as ADRs and cite them in the code (`// ADR-0145: OPFS needs a dedicated worker`). That knowledge is a graph, but nobody can see it as one:

* **The newcomer and the coding agent** open `wal.rs` and see `ADR-0120` in a comment. They don't know that ADR-0120 was superseded by ADR-0229, that four other decisions shape the same file, or that Michael Hunger made most of the recent changes to it.
* **The reviewer** wants to know which code a decision governs before accepting a change to it, including code that depends on it only through another decision.
* **The maintainer** wants a lint: which comments still point at decisions that are no longer in force? In Relate's own repository the answer is **1,155 citations in 739 code and test files**.

The relationships that matter:
`File -CITES-> Decision`, `Decision -SUPERSEDES-> Decision`, `Decision -REFERENCES-> Decision`, `Commit -TOUCHED-> File`, `Commit -CITES-> Decision`, `Person -AUTHORED-> Commit`, `Commit -SHIPPED_IN-> Release`, `Decision -INTRODUCED_BY-> Commit`. The answers come from paths across them, so a document search or a `grep` can't give them:

| Question | Graph pattern |
|---|---|
| Which decision is in force now? | `(d)<-[:SUPERSEDES*1..8]-(s)` where nothing supersedes `s` |
| Why is this file like this? | direct citations + commits that touched the file and name or edit an ADR + citations in sibling files, scored |
| What does this decision govern? | `(d)<-[:REFERENCES*0..2]-(x)<-[:CITES]-(f:File)` |
| Who knows this decision? | `(d)-[:INTRODUCED_BY]->(:Commit)<-[:AUTHORED]-(p)` plus authors of commits citing it or touching files that cite it |
| When did it ship? | `(d)-[:INTRODUCED_BY]->(:Commit)-[:SHIPPED_IN]->(r:Release)` |

## How it uses Relate

- **Mode: single file** (`data/relate.rl`).
- **Why this mode:** the decision graph belongs to the repository, so it travels with it. One `.rl` file can be committed, copied into CI, opened read-only by any number of readers (`relate.connect(path, read_only=True)`), and served to agents with `relate serve --mcp stdio --database data/relate.rl --read-only`. Ingest writes it in explicit transactions with idempotent `MERGE` keys, so re-ingesting after `git pull` is safe. The browser build cannot open a `.rl` file, so the demo page rebuilds the same graph in an in-memory WASM store from `docs/data/graph.json`, exported from the `.rl` file by `chesterton export-web`.
- **What the graph models:**

```text
(:Decision {id, number, title, status, date, area, summary, text, embedding})
(:Decision)-[:SUPERSEDES]->(:Decision)          (:Decision)-[:REFERENCES]->(:Decision)
(:Decision)-[:IN_AREA]->(:Area)                 (:Decision)-[:TAGGED]->(:Topic)
(:Decision)-[:DOCUMENTED_IN]->(:File)           (:Decision)-[:INTRODUCED_BY]->(:Commit)
(:File {path, kind})-[:CITES {count, lines}]->(:Decision)
(:File)-[:IN_DIR]->(:Dir)-[:IN_DIR]->(:Dir)
(:Person {name, bot})-[:AUTHORED]->(:Commit {sha, subject, date, pr, files})
(:Commit)-[:TOUCHED {added, deleted}]->(:File)  (:Commit)-[:CITES]->(:Decision)
(:Commit)-[:SHIPPED_IN]->(:Release {tag, date})
```

Relate features it relies on:

| Feature | Where |
|---|---|
| Embedded Python engine (`relate-db`), single-file store, explicit transactions, `UNWIND $rows` + `MERGE` batch loads, uniqueness constraints | [`chesterton/store.py`](chesterton/store.py) |
| Quantified/variable-length paths, `CALL () { … UNION ALL … }` subqueries, `EXISTS {}`, `COUNT {}` and `COLLECT {}` subquery expressions | [`chesterton/queries.py`](chesterton/queries.py) |
| **Hybrid retrieval**: a `FULLTEXT INDEX` (BM25) and a `VECTOR INDEX` over decisions, both queried with `SEARCH`, fused by reciprocal rank in one statement, then expanded through the graph to the decision in force and the code it governs | `ask` in [`queries.py`](chesterton/queries.py) |
| WebAssembly engine in the browser, same statements as the CLI | [`docs/app.js`](docs/app.js) |
| MCP server for agents (`relate serve --mcp stdio --read-only`) | `chesterton mcp`, [`.mcp.json`](.mcp.json) |
| CLI for ad-hoc Cypher on the committed store | `relate --database data/relate.rl --read-only "…"` |

The vector half needs no model and no key: [`embed.py`](chesterton/embed.py) hashes words and character trigrams into 256 dimensions, and [`docs/embed.js`](docs/embed.js) does the same in the browser (a test checks both give the same numbers). That is the right partner for Relate's BM25 index, which does not stem: `replays` doesn't match `replay` in full-text, but the trigram vectors match them, and typos too (`embeded graf` still finds *Embed the order graph*).

## Setup and run

Prerequisites: Python 3.9+ and git. No API keys, no server, no network after install.

```bash
git clone https://github.com/daniil-kolobov-dev/chesterton && cd chesterton
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e '.[test]'                         # installs relate-db (the embedded engine) and pyyaml

chesterton stats                                  # what is in data/relate.rl
chesterton why relate/relate-storage/src/wal.rs   # decisions behind a file, who to ask, recent changes
chesterton ask "how does the browser build persist data"   # hybrid search, expanded through the graph
chesterton stale                                  # code citing superseded / missing decisions (exit 3 with --fail, for CI)
chesterton impact ADR-0145                        # files governed by a decision and by decisions built on it
chesterton show ADR-0084                          # one decision: lineage, author, first release, commits
pytest -q                                         # 13 tests: parser, graph, every query, CLI, JS/Python parity
```

First result, verbatim:

```text
$ chesterton why relate/relate-storage/src/wal.rs
# Why is relate/relate-storage/src/wal.rs the way it is?

* ADR-0120 [superseded] Persist the ontology as a document and derive `system_ontologies`  (score 30.2)  -> SUPERSEDED, now in force: ADR-0229
    evidence: cited in this file, line 20; ADR edited together with this file in a29ca50a; cited next door in version.rs
* ADR-0650 [proposed] The per-commit WAL payload cap is 256 MiB by default and configurable at open  (score 15.82)
    evidence: cited in this file, line 193; commit b84b8c0d names it; ADR edited together with this file in b84b8c0d
* ADR-0137 [accepted] Follow a native WAL and reload across a checkpoint gap  (score 9.58)
...
Ask: Michael Hunger (14 commits), Oskar Hane (3 commits), triha74 (2 commits)
```

**Your own repository** (a normal checkout or a bare clone; the ADR folder is detected: `docs/adr`, `docs/decisions`, `doc/architecture/decisions`, … ; MADR/Nygard markdown and Relate-vault frontmatter both parse):

```bash
chesterton ingest ~/src/my-service --store my-service.rl
chesterton why src/billing/invoice.py --store my-service.rl
```

To rebuild the bundled graph exactly: `git clone --bare https://github.com/relatedb/relate relate.git && chesterton ingest relate.git --name relatedb/relate --store data/relate.rl` (about 30 s).

**With the Relate CLI directly** (`curl -sSfL https://relatedb.ai/install.sh | bash`):

```bash
relate --database data/relate.rl --read-only "MATCH p = (n:Decision)-[:SUPERSEDES*]->(o:Decision) WHERE NOT EXISTS { (n)<-[:SUPERSEDES]-() } RETURN [x IN nodes(p) | x.id] AS chain ORDER BY length(p) DESC LIMIT 5"
```

**For coding agents (MCP):** `chesterton mcp` runs `relate serve --mcp stdio --database data/relate.rl --read-only`; [`.mcp.json`](.mcp.json) registers it for Claude Code, Cursor and others. The agent gets a `read_cypher` tool on the decision graph. Add this to your `AGENTS.md`:

```markdown
Before changing a file, run `chesterton why <path> --json` (or query the `chesterton` MCP server)
and respect decisions that are in force; if the code cites a superseded ADR, follow `current` to its successor.
```

**Browser demo locally:** `python -m http.server -d docs 8000` and open http://localhost:8000. It loads 9,914 nodes and 52,275 relationships into Relate's WASM engine in about 10 to 15 seconds, then every query is local.

## Where the data lives

* **`data/relate.rl`**: the persistent Relate store (single file, about 25 MB). Open it with `relate --database data/relate.rl --read-only`, `relate.connect("data/relate.rl", read_only=True)` or `relate serve`.
* `docs/data/graph.json` + `docs/data/queries.json`: the same graph and the same Cypher, exported for the WebAssembly demo (`chesterton export-web`).
* Source of the bundled data: [relatedb/relate](https://github.com/relatedb/relate) at commit `9fbc03f5`, Apache-2.0. Only metadata is stored: ADR text, file paths, commit subjects, author names (emails are replaced by a hash).

## Built with, and how AI was used

Python, Relate (`relate-db` 1.6.0 Python engine, `@relate/relate-wasm` 1.6.0, `relate` CLI 1.6.0 for MCP), git plumbing, vanilla JavaScript; no other services.
AI disclosure: the code, tests and docs were written with an AI coding agent (Claude) driven by the author, who chose the idea and the graph model, reviewed the queries against the real Relate repository, and ran every command shown here. Chesterton itself calls no LLM and needs no API key.

## Project history

Started on 2026-12-11 for the [Relate by Neo4j Hackathon](https://relate.devpost.com/); no earlier code.

## License

MIT, see [LICENSE](LICENSE). The vendored Relate WebAssembly build in `docs/vendor/relate-wasm/` is Apache-2.0 (its license is next to it).
