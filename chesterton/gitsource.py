"""Read decisions, code citations, commits and releases out of a git repository.

Everything is read from one git revision through ``git`` plumbing commands, so
the source can be a normal checkout or a bare clone and nothing on disk is
modified.  No third-party services, no network.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import yaml

ADR_DIR_CANDIDATES = (
    "docs/adr",
    "docs/adrs",
    "docs/decisions",
    "docs/architecture/decisions",
    "doc/adr",
    "doc/architecture/decisions",
    "adr",
    "decisions",
)
ADR_FILE = re.compile(r"^(\d{3,5})[-_](.+)\.md$", re.IGNORECASE)
# ADR-0145, ADR 145, adr-0145; also markdown links ./0145-foo.md and wikilinks [[adr/0145-foo]]
ADR_MENTION = re.compile(r"\bADR[-_ ]?(\d{1,5})\b", re.IGNORECASE)
ADR_LINK = re.compile(r"(?:\(|\[\[)(?:\./|\.\./adr/|adr/)?(\d{3,5})-[a-z0-9][a-z0-9-]*(?:\.md)?(?:\)|\]\]|#)", re.IGNORECASE)
PR_REF = re.compile(r"\(#(\d+)\)\s*$")
SEMVER_TAG = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
STATUS_LINE = re.compile(r"^\s*(?:[-*]\s*)?\**status\**\s*[:|]\s*\**\s*([A-Za-z][A-Za-z -]*)", re.IGNORECASE | re.MULTILINE)
SUPERSEDES_LINE = re.compile(r"\bsupersedes\b[^\n]*", re.IGNORECASE)
SUPERSEDED_BY_LINE = re.compile(r"\bsuperseded by\b[^\n]*", re.IGNORECASE)

CODE_EXT = {
    ".rs", ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".go", ".java", ".kt", ".swift",
    ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php", ".scala", ".sh", ".toml",
    ".yaml", ".yml", ".json", ".sql", ".cypher", ".proto",
}
MAX_LINES_PER_CITE = 25
MAX_FILES_PER_COMMIT = 5000
TEXT_CHARS = 8000
SUMMARY_CHARS = 420


def adr_id(number: int) -> str:
    return f"ADR-{number:04d}"


def git(repo: str, *args: str, input_bytes: bytes | None = None) -> bytes:
    proc = subprocess.run(
        ["git", "-C", repo, *args],
        input=input_bytes,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if proc.returncode not in (0, 1):  # git grep returns 1 when nothing matched
        raise RuntimeError(f"git {' '.join(args[:3])} failed: {proc.stderr.decode(errors='replace')[:400]}")
    return proc.stdout


def person_id(email: str, name: str) -> str:
    key = (email or name).strip().lower()
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def file_kind(path: str) -> str:
    p = path.lower()
    if "/tests/" in p or p.startswith("tests/") or "_test." in p or "_tests." in p or ".test." in p or "/test/" in p or p.endswith("tests.rs"):
        return "test"
    ext = PurePosixPath(p).suffix
    if ext in (".md", ".mdx", ".rst", ".txt", ".adoc"):
        return "doc"
    if ext in CODE_EXT:
        return "code"
    return "other"


@dataclass
class Decision:
    id: str
    number: int
    title: str
    status: str
    date: str | None
    area: str | None
    tags: list[str]
    path: str
    summary: str
    text: str
    references: set[int] = field(default_factory=set)
    supersedes: set[int] = field(default_factory=set)
    superseded_by: set[int] = field(default_factory=set)


@dataclass
class Commit:
    sha: str
    subject: str
    date: str
    author_name: str
    author_id: str
    bot: bool
    pr: int | None
    cites: set[int]
    files: list[tuple[str, int, int]]


@dataclass
class RepoSnapshot:
    repo_name: str
    rev: str
    head_sha: str
    adr_dir: str
    decisions: dict[int, Decision]
    citations: dict[tuple[str, int], list[int]]
    commits: list[Commit]
    releases: list[tuple[str, str]]  # (tag, iso date) in release order
    shipped_in: dict[str, str]  # commit sha -> first release tag


def _normalize_status(raw: str | None) -> str:
    if not raw:
        return "unknown"
    s = raw.strip().lower()
    for key in ("supersed", "deprecat", "reject", "accept", "propos", "draft", "withdrawn", "amended"):
        if key in s:
            return {
                "supersed": "superseded",
                "deprecat": "deprecated",
                "reject": "rejected",
                "accept": "accepted",
                "propos": "proposed",
                "draft": "proposed",
                "withdrawn": "rejected",
                "amended": "accepted",
            }[key]
    return s.split()[0] if s.split() else "unknown"


def _numbers_in(text: str) -> set[int]:
    nums = {int(m) for m in ADR_MENTION.findall(text)}
    nums |= {int(m) for m in ADR_LINK.findall(text)}
    return nums


def _wikilink_numbers(value) -> set[int]:
    out: set[int] = set()
    items = value if isinstance(value, list) else [value]
    for item in items:
        if isinstance(item, dict):
            item = item.get("target", "")
        m = re.search(r"(\d{3,5})-", str(item)) or re.search(r"ADR[-_ ]?(\d{1,5})", str(item), re.I)
        if m:
            out.add(int(m.group(1)))
    return out


def parse_decision(path: str, raw: str) -> Decision | None:
    name = PurePosixPath(path).name
    m = ADR_FILE.match(name)
    if not m:
        return None
    number = int(m.group(1))
    front: dict = {}
    body = raw
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end != -1:
            try:
                loaded = yaml.safe_load(raw[3:end])
                if isinstance(loaded, dict):
                    front = loaded
            except yaml.YAMLError:
                front = {}
            body = raw[end + 4 :].lstrip("\n")
    title = str(front.get("title") or "").strip()
    if not title:
        h = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        title = h.group(1).strip() if h else m.group(2).replace("-", " ")
    title = re.sub(r"^(ADR[-_ ]?)?\d{1,5}[.:]\s*", "", title).strip()

    status_raw = front.get("status")
    if not status_raw:
        sm = STATUS_LINE.search(body)
        if sm:
            status_raw = sm.group(1)
        else:
            sec = re.search(r"^##\s*Status\s*\n+\s*([^\n]+)", body, re.MULTILINE | re.IGNORECASE)
            status_raw = sec.group(1) if sec else None
    status = _normalize_status(str(status_raw) if status_raw else None)

    tags = front.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    tags = [str(t).strip().lower() for t in tags if str(t).strip()]

    date = front.get("date")
    if date is None:
        dm = re.search(r"^\s*(?:[-*]\s*)?\**date\**\s*:\s*\**\s*(\d{4}-\d{2}-\d{2})", body, re.IGNORECASE | re.MULTILINE)
        date = dm.group(1) if dm else None

    d = Decision(
        id=adr_id(number),
        number=number,
        title=title[:300],
        status=status,
        date=str(date) if date else None,
        area=str(front["area"]).lower() if front.get("area") else None,
        tags=tags,
        path=path,
        summary="",
        text="",
    )
    # relationships declared in frontmatter (Relate's own markdown-vault convention)
    for key, val in front.items():
        k = str(key).upper()
        if k == "SUPERSEDES":
            d.supersedes |= _wikilink_numbers(val)
        elif k in ("SUPERSEDED_BY", "SUPERSEDEDBY"):
            d.superseded_by |= _wikilink_numbers(val)
        elif k in ("REFERENCES", "RELATED", "RELATES_TO", "AMENDS", "EXTENDS", "DEPENDS_ON"):
            d.references |= _wikilink_numbers(val)
    # MADR / Nygard style: "Supersedes [ADR-0003](...)" and "Superseded by ..." lines.
    # Lines that say "superseded by this ADR/decision" are back-references from the
    # successor itself, not a pointer to a successor, so they are skipped.
    head = body[:3000]
    for line in SUPERSEDES_LINE.findall(head):
        d.supersedes |= _numbers_in(line)
    for line in SUPERSEDED_BY_LINE.findall(head):
        if re.search(r"superseded by (this|§|the )", line, re.IGNORECASE):
            continue
        d.superseded_by |= _numbers_in(line)
    d.references |= _numbers_in(body)
    d.references.discard(number)
    d.supersedes.discard(number)
    d.superseded_by.discard(number)
    if d.superseded_by and d.status == "unknown":
        d.status = "superseded"

    clean = re.sub(r"^#\s+.*$", "", body, count=1, flags=re.MULTILINE).strip()
    d.text = (title + "\n\n" + clean)[:TEXT_CHARS]
    para = ""
    for block in re.split(r"\n\s*\n", clean):
        b = block.strip()
        if b and not b.startswith("#") and not b.startswith("|") and len(b) > 40:
            para = b
            break
    para = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", para)
    para = re.sub(r"\s+", " ", para)
    d.summary = para[:SUMMARY_CHARS]
    return d


def detect_adr_dir(repo: str, rev: str, paths: list[str]) -> str:
    present = set()
    for p in paths:
        parent = str(PurePosixPath(p).parent)
        if ADR_FILE.match(PurePosixPath(p).name):
            present.add(parent)
    for cand in ADR_DIR_CANDIDATES:
        if cand in present:
            return cand
    if present:
        # the folder with the most NNNN-*.md files
        counts: dict[str, int] = {}
        for p in paths:
            parent = str(PurePosixPath(p).parent)
            if parent in present and ADR_FILE.match(PurePosixPath(p).name):
                counts[parent] = counts.get(parent, 0) + 1
        return max(counts, key=counts.get)
    raise SystemExit(f"no ADR directory found in {repo}@{rev}; pass --adr-dir")


def read_blobs(repo: str, rev: str, paths: list[str]) -> dict[str, str]:
    """Read many files at ``rev`` with one ``git cat-file --batch`` process."""
    req = "".join(f"{rev}:{p}\n" for p in paths).encode()
    out = git(repo, "cat-file", "--batch", input_bytes=req)
    result: dict[str, str] = {}
    pos = 0
    for p in paths:
        nl = out.index(b"\n", pos)
        header = out[pos:nl].decode()
        pos = nl + 1
        if header.endswith("missing"):
            continue
        size = int(header.split()[2])
        result[p] = out[pos : pos + size].decode("utf-8", errors="replace")
        pos += size + 1
    return result


def read_citations(repo: str, rev: str, adr_dir: str) -> dict[tuple[str, int], list[int]]:
    out = git(
        repo, "grep", "-n", "-I", "-i", "-E", r"ADR[-_ ]?[0-9]{1,5}", rev, "--", ".", f":(exclude){adr_dir}/**",
    )
    cites: dict[tuple[str, int], list[int]] = {}
    prefix = rev + ":"
    for raw in out.decode("utf-8", errors="replace").splitlines():
        if raw.startswith(prefix):
            raw = raw[len(prefix) :]
        try:
            path, lineno, content = raw.split(":", 2)
        except ValueError:
            continue
        if path.startswith(".changes/") or path.endswith("CHANGELOG.md"):
            continue
        for num in {int(n) for n in ADR_MENTION.findall(content)}:
            if num == 0:
                continue
            lines = cites.setdefault((path, num), [])
            lines.append(int(lineno))
    return cites


def read_commits(repo: str, rev: str, max_commits: int | None) -> list[Commit]:
    fmt = "%x1e%H%x1f%an%x1f%ae%x1f%aI%x1f%s%x1f%b%x1d"
    args = ["log", rev, "--no-merges", "--no-renames", "--numstat", f"--format={fmt}"]
    if max_commits:
        args.append(f"--max-count={max_commits}")
    out = git(repo, *args).decode("utf-8", errors="replace")
    commits: list[Commit] = []
    for rec in out.split("\x1e"):
        if not rec.strip():
            continue
        head, _, numstat = rec.partition("\x1d")
        parts = head.split("\x1f")
        if len(parts) < 6:
            continue
        sha, an, ae, date, subject, body = parts[:6]
        files: list[tuple[str, int, int]] = []
        for line in numstat.strip().splitlines():
            cols = line.split("\t")
            if len(cols) != 3:
                continue
            a, dl, path = cols
            files.append((path, int(a) if a.isdigit() else 0, int(dl) if dl.isdigit() else 0))
        pr = PR_REF.search(subject)
        bot = an.endswith("[bot]") or an.lower().endswith("-bot") or "noreply@github.com" in ae and "bot" in an.lower()
        commits.append(
            Commit(
                sha=sha,
                subject=subject[:300],
                date=date,
                author_name=an,
                author_id=person_id(ae, an),
                bot=bot,
                pr=int(pr.group(1)) if pr else None,
                cites={n for n in _numbers_in(subject + "\n" + body) if n},
                files=files[:MAX_FILES_PER_COMMIT],
            )
        )
    return commits


def read_releases(repo: str, rev: str) -> tuple[list[tuple[str, str]], dict[str, str]]:
    tags = []
    for line in git(repo, "tag", "--list", "--format=%(refname:short)\t%(creatordate:iso-strict)").decode().splitlines():
        if "\t" not in line:
            continue
        name, date = line.split("\t", 1)
        m = SEMVER_TAG.match(name)
        if m:
            tags.append((tuple(int(x) for x in m.groups()), name, date))
    tags.sort()
    # only releases reachable from rev
    reachable = []
    for _, name, date in tags:
        ok = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", name, rev], capture_output=True)
        if ok.returncode == 0:
            reachable.append((name, date))
    shipped: dict[str, str] = {}
    prev: list[str] = []
    for name, _ in reachable:
        args = ["rev-list", name] + [f"^{p}" for p in prev[-1:]]
        for sha in git(repo, *args).decode().split():
            shipped.setdefault(sha, name)
        prev.append(name)
    return reachable, shipped


def snapshot(repo: str, rev: str = "HEAD", adr_dir: str | None = None, max_commits: int | None = None,
             repo_name: str | None = None) -> RepoSnapshot:
    head_sha = git(repo, "rev-parse", rev).decode().strip()
    paths = git(repo, "ls-tree", "-r", "--name-only", rev).decode().splitlines()
    adr_dir = (adr_dir or detect_adr_dir(repo, rev, paths)).strip("/")
    adr_paths = [p for p in paths if str(PurePosixPath(p).parent) == adr_dir and ADR_FILE.match(PurePosixPath(p).name)]
    blobs = read_blobs(repo, rev, adr_paths)
    decisions: dict[int, Decision] = {}
    for p in sorted(adr_paths):
        d = parse_decision(p, blobs.get(p, ""))
        if d and d.number not in decisions:
            decisions[d.number] = d
    # mirror successor links both ways
    for d in decisions.values():
        for n in d.superseded_by:
            if n in decisions:
                decisions[n].supersedes.add(d.number)
    for d in decisions.values():
        for n in d.supersedes:
            if n in decisions:
                old = decisions[n]
                old.superseded_by.add(d.number)
                if old.status == "unknown":
                    old.status = "superseded"
    citations = read_citations(repo, rev, adr_dir)
    commits = read_commits(repo, rev, max_commits)
    releases, shipped = read_releases(repo, rev)
    name = repo_name or PurePosixPath(repo.rstrip("/")).name.removesuffix(".git")
    return RepoSnapshot(name, rev, head_sha, adr_dir, decisions, citations, commits, releases, shipped)
