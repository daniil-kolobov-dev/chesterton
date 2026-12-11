import os
import subprocess
import textwrap
from pathlib import Path

import pytest

from chesterton.gitsource import snapshot
from chesterton.store import write_snapshot

ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "Ada",
    "GIT_AUTHOR_EMAIL": "ada@example.com",
    "GIT_COMMITTER_NAME": "Ada",
    "GIT_COMMITTER_EMAIL": "ada@example.com",
}


def _git(repo, *args, env=None):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env or ENV)


def _write(repo: Path, rel: str, body: str):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(body).lstrip())


def _commit(repo, msg, author=("Ada", "ada@example.com"), date="2026-11-12T10:00:00+00:00"):
    env = {**ENV, "GIT_AUTHOR_NAME": author[0], "GIT_AUTHOR_EMAIL": author[1],
           "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    _git(repo, "add", "-A", env=env)
    _git(repo, "commit", "-q", "-m", msg, env=env)


@pytest.fixture(scope="session")
def toy_repo(tmp_path_factory) -> Path:
    """A tiny repository with three ADRs in two styles, code that cites them, and two releases."""
    repo = tmp_path_factory.mktemp("toy")
    _git(repo, "init", "-q", "-b", "main")

    # MADR / Nygard style, no frontmatter
    _write(repo, "docs/adr/0001-use-postgres.md", """
        # 1. Use Postgres for orders

        Date: 2026-11-12

        ## Status

        Superseded by [ADR-0003](0003-embed-the-order-graph.md)

        ## Context

        Orders need a durable relational store that every service can reach over the network.
    """)
    _write(repo, "src/db.py", """
        # Orders live in Postgres, see ADR-0001.
        DSN = "postgres://orders"
    """)
    _commit(repo, "feat: orders in postgres (ADR-0001) (#1)")
    _git(repo, "tag", "v0.1.0")

    # Relate-vault style, YAML frontmatter with wikilinks
    _write(repo, "docs/adr/0002-cache-with-redis.md", """
        ---
        title: Cache order lookups with Redis
        status: accepted
        area: storage
        tags: [cache, performance]
        REFERENCES:
          - "[[adr/0001-use-postgres]]"
        ---

        # 0002. Cache order lookups with Redis

        ## Context

        Order lookups hit the database on every request; a Redis cache in front of it cuts latency.
    """)
    _write(repo, "src/cache.py", """
        # Read-through cache, ADR-0002.
        TTL = 60
    """)
    _commit(repo, "feat: redis cache for lookups (#7)", author=("Bob", "bob@example.com"),
            date="2026-11-13T10:00:00+00:00")

    _write(repo, "docs/adr/0003-embed-the-order-graph.md", """
        ---
        title: Embed the order graph in-process
        status: accepted
        area: storage
        tags: [graph, embedded]
        SUPERSEDES:
          - "[[adr/0001-use-postgres]]"
        ---

        # 0003. Embed the order graph in-process

        ## Context

        Orders, customers and shipments are a graph; an embedded graph database removes the network hop.
    """)
    _write(repo, "src/graph.py", """
        # The embedded order graph (ADR-0003) replaces the Postgres DSN.
        STORE = "orders.rl"
    """)
    _write(repo, "src/db.py", """
        # Orders live in Postgres, see ADR-0001.
        DSN = "postgres://orders"
        FALLBACK = True
    """)
    _commit(repo, "feat: embedded order graph (#9)", date="2026-11-14T10:00:00+00:00")
    _git(repo, "tag", "v0.2.0")

    _write(repo, "src/ghost.py", """
        # Retries follow ADR-0042, which was never written down.
        RETRIES = 3
    """)
    _write(repo, "README.md", "toy repo, see ADR-0002\n")
    _commit(repo, "chore: retries", author=("Bob", "bob@example.com"), date="2026-11-15T10:00:00+00:00")
    return repo


@pytest.fixture(scope="session")
def toy_store(toy_repo, tmp_path_factory) -> str:
    store = str(tmp_path_factory.mktemp("store") / "toy.rl")
    snap = snapshot(str(toy_repo), "HEAD", repo_name="toy")
    write_snapshot(snap, store)
    return store
