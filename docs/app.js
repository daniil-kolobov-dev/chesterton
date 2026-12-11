// Chesterton in the browser: Relate's WebAssembly engine, an in-memory store
// rebuilt from data/graph.json (exported from data/relate.rl), and the exact
// Cypher statements the CLI runs (data/queries.json, from chesterton/queries.py).
import init, { RelateDb } from "./vendor/relate-wasm/relate.js";
import { embed, DIM } from "./embed.js";

const $ = (s) => document.querySelector(s);
const status = $("#status");
let db = null;
let Q = {};

const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const tick = () => new Promise((r) => setTimeout(r, 0));

function run(query, params = {}) {
  const env = JSON.parse(db.execute(query, JSON.stringify(params)));
  if (env.error) throw new Error(env.error);
  return env;
}

function cyBlock(name, params) {
  const shown = Object.fromEntries(Object.entries(params).map(([k, v]) => [k, Array.isArray(v) && v.length > 12 ? `[${v.length} floats]` : v]));
  return `<details class="cy"><summary>Cypher that ran (${esc(name)}) · params ${esc(JSON.stringify(shown))}</summary><pre>${esc(Q[name].trim())}</pre></details>`;
}

function adr(id) {
  return `<span class="adr" data-adr="${esc(id)}">${esc(id)}</span>`;
}
const badge = (s) => `<span class="badge ${esc(s)}">${esc(s)}</span>`;

function ftsQuery(text) {
  const words = text.match(/[A-Za-z0-9_]+/g);
  return words ? words.join(" ") : "*";
}

// ------------------------------------------------------------------ loading --
async function load() {
  const t0 = performance.now();
  await init();
  db = new RelateDb();
  const ver = JSON.parse(db.execute("CALL dbms.components() YIELD name, versions RETURN versions[0] AS v", null));
  $("#engine-version").textContent = "engine " + (ver.rows?.[0]?.v ?? "?");
  status.textContent = "Engine ready, fetching the graph…";
  const [qj, g] = await Promise.all([
    fetch("data/queries.json").then((r) => r.json()),
    fetch("data/graph.json").then((r) => r.json()),
  ]);
  Q = qj.queries;
  for (const s of qj.schema) run(s);
  let nodes = 0, rels = 0;
  const keys = {};
  for (const [label, { key, rows }] of Object.entries(g.nodes)) {
    keys[label] = rows.map((r) => r[key]);
    const vec = label === "Decision"
      ? `, n.embedding = CASE WHEN r.embedding IS NULL THEN null ELSE vector(r.embedding, ${g.dim}, FLOAT32) END` : "";
    for (let i = 0; i < rows.length; i += 2000) {
      db.begin();
      run(`UNWIND $rows AS r CREATE (n:${label}) SET n = r${vec}`, { rows: rows.slice(i, i + 2000) });
      db.commit();
      nodes += Math.min(2000, rows.length - i);
      status.textContent = `Loading nodes… ${nodes.toLocaleString()}`;
      await tick();
    }
  }
  for (const rel of g.rels) {
    const ka = g.nodes[rel.from].key, kb = g.nodes[rel.to].key;
    const rows = rel.pairs.map(([a, b, p]) => ({ a: keys[rel.from][a], b: keys[rel.to][b], p: p || {} }));
    for (let i = 0; i < rows.length; i += 3000) {
      db.begin();
      run(`UNWIND $rows AS r MATCH (a:${rel.from} {${ka}: r.a}) MATCH (b:${rel.to} {${kb}: r.b}) CREATE (a)-[x:${rel.type}]->(b) SET x = r.p`,
        { rows: rows.slice(i, i + 3000) });
      db.commit();
      rels += Math.min(3000, rows.length - i);
      status.textContent = `Loading relationships… ${rels.toLocaleString()} (${rel.type})`;
      await tick();
    }
  }
  const st = run(Q.stats).rows[0];
  const secs = ((performance.now() - t0) / 1000).toFixed(1);
  status.className = "status ok";
  status.innerHTML = `Ready in ${secs}s: ${nodes.toLocaleString()} nodes, ${rels.toLocaleString()} relationships in an in-memory Relate store · ` +
    `${st.decisions} decisions (${st.superseded} superseded), ${st.citations.toLocaleString()} code citations, ${st.commits} commits, ${st.releases} releases · repo HEAD ${esc(String(st.head).slice(0, 8))}`;
  const files = run("MATCH (f:File)-[:CITES]->() WHERE f.kind IN ['code','test'] RETURN DISTINCT f.path AS p ORDER BY p").rows;
  $("#file-list").innerHTML = files.map((r) => `<option value="${esc(r.p)}">`).join("");
  const hash = decodeURIComponent(location.hash.slice(1));
  if (hash.startsWith("why=")) { $("#why-path").value = hash.slice(4); showTab("why"); doWhy(); }
  else if (hash.startsWith("ask=")) { $("#ask-q").value = hash.slice(4); showTab("ask"); doAsk(); }
  else if (hash.startsWith("adr=")) { openDecision(hash.slice(4)); }
  else if (hash === "stale") { showTab("stale"); doStale(); }
  else { $("#why-path").value = "surfaces/relate-wasm/src/lib.rs"; doWhy(); }
}

// ------------------------------------------------------------------- panels --
function doWhy() {
  let path = $("#why-path").value.trim();
  const out = $("#why-out");
  if (!path) return;
  try {
    const exact = run("MATCH (f:File {path: $p}) RETURN f.path AS p", { p: path }).rows;
    if (!exact.length) {
      const hits = run("MATCH (f:File) WHERE f.path ENDS WITH $p RETURN f.path AS p ORDER BY size(f.path) LIMIT 5", { p: path }).rows;
      if (hits.length === 1) path = hits[0].p;
      else { out.innerHTML = hits.length ? "Did you mean: " + hits.map((h) => `<code>${esc(h.p)}</code>`).join(", ") : `<p class="err">No such file in the graph.</p>`; return; }
    }
    location.hash = "why=" + encodeURIComponent(path);
    const params = { path, k: 8, bulk: 200 };
    const ds = run(Q.why, params).rows;
    const people = run(Q.why_people, { path }).rows;
    const hist = run(Q.why_history, { path }).rows;
    let h = `<h3>Decisions behind <code>${esc(path)}</code></h3>`;
    if (!ds.length) h += "<p>No recorded decision is connected to this file.</p>";
    for (const d of ds) {
      h += `<div class="card"><div class="t">${adr(d.id)} ${esc(d.title)} ${badge(d.status)}</div>
        ${d.current.length ? `<div class="now">superseded: now in force ${d.current.map(adr).join(", ")}</div>` : ""}
        <div class="meta">score ${d.score} · ${d.evidence.map(esc).join(" · ")}</div>
        <div class="sum">${esc(d.summary)}</div></div>`;
    }
    if (people.length) h += `<h3>Who to ask</h3><p>${people.map((p) => `${esc(p.name)} (${p.commits} commits, last ${esc(String(p.last_change).slice(0, 10))})`).join(" · ")}</p>`;
    if (hist.length) h += `<h3>Recent changes</h3><table><tr><th>date</th><th>commit</th><th>subject</th><th>shipped in</th></tr>` +
      hist.map((c) => `<tr><td>${esc(c.date)}</td><td class="mono">${esc(c.commit)}</td><td>${esc(c.subject)}</td><td>${esc(c.shipped_in || "unreleased")}</td></tr>`).join("") + "</table>";
    out.innerHTML = h + cyBlock("why", params);
  } catch (e) { out.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

function doAsk() {
  const text = $("#ask-q").value.trim();
  const out = $("#ask-out");
  if (!text) return;
  location.hash = "ask=" + encodeURIComponent(text);
  try {
    const params = { q: ftsQuery(text), v: embed(text), k: 8 };
    const t0 = performance.now();
    const rows = run(Q.ask, params).rows;
    const ms = (performance.now() - t0).toFixed(0);
    let h = `<p class="meta">${rows.length} decisions in ${ms} ms</p>`;
    for (const r of rows) {
      h += `<div class="card"><div class="t">${adr(r.id)} ${esc(r.title)} ${badge(r.status)}</div>
        ${r.current.length ? `<div class="now">superseded: now in force ${r.current.map(adr).join(", ")}</div>` : ""}
        <div class="meta">RRF ${r.rrf} · full-text rank ${r.fulltext_rank ?? "–"} · vector rank ${r.vector_rank ?? "–"}</div>
        ${r.code.length ? `<div class="meta">governs ${r.code.map((p) => `<code>${esc(p)}</code>`).join(", ")}</div>` : ""}
        <div class="sum">${esc(r.summary)}</div></div>`;
    }
    out.innerHTML = h + cyBlock("ask", params);
  } catch (e) { out.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

function doStale() {
  const out = $("#stale-out");
  try {
    location.hash = "stale";
    const params = { kinds: ["code", "test"], limit: 200 };
    const top = run(Q.stale_summary, { kinds: params.kinds }).rows;
    const rows = run(Q.stale, params).rows;
    const total = run("MATCH (f:File)-[c:CITES]->(d:Decision) WHERE f.kind IN ['code','test'] AND (d.missing OR d.status IN ['superseded','deprecated','rejected'] OR EXISTS { (d)<-[:SUPERSEDES]-(:Decision) }) RETURN count(*) AS n, count(DISTINCT f) AS files").rows[0];
    let h = `<p><b>${total.n.toLocaleString()}</b> citations in <b>${total.files.toLocaleString()}</b> code and test files point at a decision that is no longer in force.</p>`;
    h += `<h3>Most-cited retired decisions</h3><table><tr><th>decision</th><th>status</th><th>files</th><th>mentions</th></tr>` +
      top.map((t) => `<tr><td>${adr(t.decision)}</td><td>${badge(t.status)}</td><td>${t.files}</td><td>${t.mentions}</td></tr>`).join("") + "</table>";
    h += `<h3>First ${rows.length} citations</h3><table><tr><th>file:lines</th><th>cites</th><th>now in force</th></tr>` +
      rows.map((r) => `<tr><td class="mono">${esc(r.file)}:${esc(r.lines.slice(0, 5).join(","))}</td><td>${adr(r.cites)} ${badge(r.status)}</td><td>${r.now_in_force.map(adr).join(", ") || "–"}</td></tr>`).join("") + "</table>";
    out.innerHTML = h + cyBlock("stale", params);
  } catch (e) { out.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

function normId(v) {
  const m = String(v).match(/(\d{1,5})/);
  return m ? "ADR-" + m[1].padStart(4, "0") : v;
}

function doImpact() {
  const id = normId($("#impact-id").value.trim());
  const out = $("#impact-out");
  try {
    const params = { id, kinds: ["code", "test"], limit: 40 };
    const dirs = run(Q.impact_dirs, { id, kinds: params.kinds }).rows;
    const rows = run(Q.impact, params).rows;
    let h = `<h3>If ${adr(id)} changes, look at</h3><p>${dirs.map((d) => `<code>${esc(d.dir)}/</code> (${d.files})`).join(" · ") || "nothing cites it"}</p>`;
    h += `<table><tr><th>file</th><th>kind</th><th>how</th></tr>` + rows.map((r) =>
      `<tr><td class="mono">${esc(r.file)}</td><td>${esc(r.kind)}</td><td>${r.hops === 0 ? "cites it directly" : `${r.hops} hop(s) via ${r.via.map(adr).join(", ")}`}</td></tr>`).join("") + "</table>";
    out.innerHTML = h + cyBlock("impact", params);
  } catch (e) { out.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

function doCypher() {
  const out = $("#cy-out");
  try {
    const t0 = performance.now();
    const env = run($("#cy-text").value);
    const ms = (performance.now() - t0).toFixed(1);
    const cols = env.columns || [];
    const fmt = (v) => typeof v === "object" && v !== null ? JSON.stringify(v).slice(0, 300) : String(v ?? "null");
    out.innerHTML = `<p class="meta">${env.rows.length} rows · ${ms} ms</p><table><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>` +
      env.rows.slice(0, 300).map((r) => `<tr>${cols.map((c) => `<td>${esc(fmt(r[c]))}</td>`).join("")}</tr>`).join("") + "</table>";
  } catch (e) { out.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

const CY_EXAMPLES = {
  "who writes decisions": $("#cy-text").value,
  "longest supersede chains": `MATCH p = (newest:Decision)-[:SUPERSEDES*]->(oldest:Decision)
WHERE NOT EXISTS { (newest)<-[:SUPERSEDES]-() } AND NOT EXISTS { (oldest)-[:SUPERSEDES]->() }
RETURN [n IN nodes(p) | n.id] AS chain, length(p) AS hops ORDER BY hops DESC LIMIT 10`,
  "decisions per release": `MATCH (d:Decision)-[:INTRODUCED_BY]->(:Commit)-[:SHIPPED_IN]->(r:Release)
RETURN r.tag AS release, count(d) AS new_decisions ORDER BY r.ord`,
  "most referenced decisions": `MATCH (d:Decision)<-[:REFERENCES]-(x:Decision)
RETURN d.id AS id, d.title AS title, count(x) AS referenced_by ORDER BY referenced_by DESC LIMIT 10`,
  "decisions by area": `MATCH (d:Decision)-[:IN_AREA]->(a:Area)
RETURN a.name AS area, count(d) AS decisions, sum(CASE WHEN EXISTS { (d)<-[:SUPERSEDES]-() } THEN 1 ELSE 0 END) AS superseded
ORDER BY decisions DESC`,
  "PRs that cite a decision": `MATCH (p:Person)-[:AUTHORED]->(c:Commit)-[:CITES]->(d:Decision)
WHERE c.pr IS NOT NULL
RETURN c.pr AS pr, p.name AS author, d.id AS decision, c.subject AS subject ORDER BY c.date DESC LIMIT 15`,
};

// ------------------------------------------------------------ decision view --
function openDecision(id) {
  id = normId(id);
  const panel = $("#detail");
  const body = $("#detail-body");
  try {
    const rows = run(Q.decision, { id }).rows;
    if (!rows.length) return;
    const d = rows[0];
    const experts = run(Q.experts, { id }).rows;
    const lineage = run(Q.lineage, { id }).rows;
    location.hash = "adr=" + id;
    body.innerHTML = `<h2>${esc(d.id)} ${badge(d.status)}</h2><div class="t">${esc(d.title)}</div>
      <p class="meta">area ${esc(d.area)} · ${esc(d.date)} · <a href="https://github.com/relatedb/relate/blob/main/${esc(d.path)}" target="_blank">${esc(d.path)}</a></p>
      ${d.introduced_by ? `<p class="meta">introduced by ${esc(d.introduced_by)} in ${esc(d.introduced_in)}, first shipped in ${esc(d.first_release || "unreleased")}</p>` : ""}
      <p class="sum">${esc(d.summary)}</p>
      ${d.supersedes.length ? `<p>supersedes: ${d.supersedes.map((s) => adr(s.slice(0, 8)) + esc(s.slice(8))).join("; ")}</p>` : ""}
      ${d.superseded_by.length ? `<p class="now">superseded by: ${d.superseded_by.map((s) => adr(s.slice(0, 8)) + esc(s.slice(8))).join("; ")}</p>` : ""}
      ${lineage.length ? `<p class="meta">lineage: ${lineage.map((l) => `${adr(l.newer)} → ${adr(l.older)}`).join(" · ")}</p>` : ""}
      <p class="meta">references ${d.references_out} decisions · referenced by ${d.referenced_by} · cited by ${d.cited_by_files} files</p>
      ${experts.length ? `<p>People who know it: ${experts.map((e) => esc(e.name)).join(", ")}</p>` : ""}
      ${d.commits.length ? `<h3>Commits naming it</h3><ul>${d.commits.map((c) => `<li class="mono">${esc(c)}</li>`).join("")}</ul>` : ""}
      <h3>Neighbourhood (click a decision to open it)</h3>`;
    drawNeighbourhood(id);
    panel.classList.remove("hidden");
  } catch (e) { body.innerHTML = `<p class="err">${esc(e.message)}</p>`; panel.classList.remove("hidden"); }
}

function drawNeighbourhood(id) {
  const rows = run(`MATCH (d:Decision {id: $id})
    CALL (d) {
      MATCH (d)-[r:SUPERSEDES]-(x:Decision) RETURN x.id AS key, 'Decision' AS kind, x.status AS status, type(r) AS rel,
        CASE WHEN startNode(r) = d THEN 'out' ELSE 'in' END AS dir, 0 AS pri
      UNION ALL
      MATCH (d)-[r:REFERENCES]-(x:Decision) WHERE NOT EXISTS { (d)-[:SUPERSEDES]-(x) }
      RETURN x.id AS key, 'Decision' AS kind, x.status AS status, type(r) AS rel,
        CASE WHEN startNode(r) = d THEN 'out' ELSE 'in' END AS dir, 1 AS pri
      UNION ALL
      MATCH (d)<-[c:CITES]-(f:File) WHERE f.kind IN ['code','test'] RETURN f.name AS key, 'File' AS kind, null AS status, 'CITES' AS rel, 'in' AS dir, 2 AS pri
      UNION ALL
      MATCH (d)-[:INTRODUCED_BY]->(:Commit)<-[:AUTHORED]-(p:Person) RETURN p.name AS key, 'Person' AS kind, null AS status, 'WROTE' AS rel, 'in' AS dir, 0 AS pri
    }
    RETURN key, kind, status, rel, dir, pri ORDER BY pri, key`, { id }).rows;
  // keep it readable: all SUPERSEDES + the author, then up to 10 references and 6 files
  const keep = [], seen = new Set();
  let refs = 0, files = 0;
  for (const r of rows) {
    if (seen.has(r.kind + r.key)) continue;
    if (r.rel === "REFERENCES" && ++refs > 10) continue;
    if (r.rel === "CITES" && ++files > 6) continue;
    seen.add(r.kind + r.key); keep.push(r);
  }
  const svg = $("#detail-graph");
  const W = svg.clientWidth || 520, H = 380, cx = W / 2, cy = H / 2;
  const color = (n) => n.center ? "#4fc3f7" : n.kind === "File" ? "#90a4ae" : n.kind === "Person" ? "#ce93d8" :
    ["superseded", "deprecated", "rejected"].includes(n.status) ? "#ffb74d" : "#66bb6a";
  const lc = { SUPERSEDES: "#ffb74d", REFERENCES: "#3b4b5c", CITES: "#55626f", WROTE: "#ce93d8" };
  const nodes = keep.map((r, i) => {
    const a = -Math.PI / 2 + ((i + 0.5) / keep.length) * Math.PI * 2;
    return { ...r, a, x: cx + Math.cos(a) * (W * 0.30), y: cy + Math.sin(a) * (H * 0.38) };
  });
  const label = (n) => n.key + (n.kind === "Decision" ? (n.rel === "SUPERSEDES" ? (n.dir === "out" ? " (older)" : " (newer)") : "") : "");
  svg.innerHTML =
    nodes.map((n) => `<line x1="${cx}" y1="${cy}" x2="${n.x}" y2="${n.y}" stroke="${lc[n.rel]}" stroke-width="${n.rel === "SUPERSEDES" ? 3 : 1}"/>`).join("") +
    nodes.map((n) => {
      const right = Math.cos(n.a) >= 0;
      return `<g ${n.kind === "Decision" ? `class="adr" data-adr="${esc(n.key)}"` : ""}><circle cx="${n.x}" cy="${n.y}" r="7" fill="${color(n)}"/>` +
        `<text x="${n.x + (right ? 10 : -10)}" y="${n.y + 4}" text-anchor="${right ? "start" : "end"}">${esc(label(n))}</text></g>`;
    }).join("") +
    `<circle cx="${cx}" cy="${cy}" r="12" fill="#4fc3f7"/><text x="${cx}" y="${cy - 18}" text-anchor="middle" style="font-weight:700">${esc(id)}</text>` +
    `<text x="8" y="${H - 8}" style="fill:#9aa4b2">orange = superseded/supersedes · green = in force · grey = code · purple = author</text>`;
}

// -------------------------------------------------------------------- wiring --
function showTab(name) {
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
}
document.querySelectorAll("nav button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
document.querySelectorAll(".chips[data-target]").forEach((c) => c.addEventListener("click", (e) => {
  if (e.target.tagName !== "BUTTON") return;
  $("#" + c.dataset.target).value = e.target.textContent;
  $("#" + c.dataset.form).requestSubmit();
}));
const cyEx = $(".cy-examples");
for (const [name, text] of Object.entries(CY_EXAMPLES)) {
  const b = document.createElement("button");
  b.type = "button"; b.textContent = name;
  b.onclick = () => { $("#cy-text").value = text; doCypher(); };
  cyEx.appendChild(b);
}
$("#why-form").addEventListener("submit", (e) => { e.preventDefault(); doWhy(); });
$("#ask-form").addEventListener("submit", (e) => { e.preventDefault(); doAsk(); });
$("#impact-form").addEventListener("submit", (e) => { e.preventDefault(); doImpact(); });
$("#stale-run").addEventListener("click", doStale);
$("#cy-run").addEventListener("click", doCypher);
$("#detail-close").addEventListener("click", () => $("#detail").classList.add("hidden"));
document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-adr]");
  if (el) openDecision(el.dataset.adr);
});

load().catch((e) => { status.className = "status err"; status.textContent = "Failed to start: " + e.message; console.error(e); });
