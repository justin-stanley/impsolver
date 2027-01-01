// The arithmetic and the spreadsheet reading behind the count page. No page access here, so the
// tests run this file in Node and compare it with impsolver's Python (whip.py, thresholds.py).
"use strict";
const POSITIONS = ["yes", "lean yes", "undecided", "lean no", "no", "present", "absent",
  "seat vacant", "not recorded"];
const ALIASES = {
  y: "yes", "firm yes": "yes", "leaning yes": "lean yes", ly: "lean yes", u: "undecided",
  und: "undecided", undec: "undecided", "leaning no": "lean no", ln: "lean no", n: "no",
  "firm no": "no", p: "present", a: "absent", "not voting": "absent", nv: "absent",
  vacant: "seat vacant", vacancy: "seat vacant", "": "not recorded", unknown: "not recorded",
};
const COLUMNS = ["id", "name", "party", "state", "district", "position", "notes"];
const HEADERS = {
  bioguide: "id", "bioguide id": "id", member: "name", status: "position", vote: "position",
  whip: "position", dist: "district", cd: "district", note: "notes",
};
const SUFFIXES = new Set(["jr", "sr", "ii", "iii", "iv", "v"]);

const words = (t) => t.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
const ascii = (t) => t.normalize("NFKD").replace(/[^\x00-\x7f]/g, "").toLowerCase();
const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

function parsePosition(text) {
  const w = words(text);
  if (POSITIONS.includes(w)) return w;
  if (has(ALIASES, w)) return ALIASES[w];
  throw new Error(`unknown position '${text.trim()}'; use one of: ${POSITIONS.join(", ")}`);
}

// ---------------------------------------------------------------- names (see roster_results.py)

function rawTokens(t) {
  return ascii(t).replace(/[^a-z0-9 ]+/g, " ").split(" ").filter(Boolean);
}
function norm(t) {
  const toks = ascii(t).replace(/[^a-z0-9\- ]+/g, " ").replace(/-/g, " - ").split(" ")
    .filter(Boolean);
  while (toks.length > 1 && SUFFIXES.has(toks[toks.length - 1])) toks.pop();
  return toks.join(" ").replace(/ - /g, "-").split(" ").filter(Boolean);
}
function dropSuffix(name) {
  const i = name.lastIndexOf(",");
  if (i < 0) return name;
  const head = name.slice(0, i), tail = name.slice(i + 1);
  const full = head.includes(",") || rawTokens(head).length > 1;
  if (full && tail.trim() && rawTokens(tail).every((t) => SUFFIXES.has(t))) return dropSuffix(head);
  return name;
}
function surname(name) {
  const n = dropSuffix(name);
  if (n.includes(",")) return norm(n.split(",")[0]);
  return norm(n).slice(-1);
}
function sameName(given, roster) {
  const prev = surname(roster).join(" ");
  if (!prev) return false;
  if (norm(given).join(" ") === prev) return true;
  const g = dropSuffix(given);
  if (g.includes(",")) return surname(g).join(" ") === prev;
  const toks = norm(g);
  const n = surname(roster).length;
  return toks.length > n && toks.slice(-n).join(" ") === prev;
}

// ------------------------------------------------------------------------------------- sheets

function parseTable(text, delim) {
  const rows = [];
  let row = [], cell = "", quoted = false, line = 1, start = true;
  const endRow = () => { row.push(cell); rows.push({ cells: row, line }); row = []; cell = ""; };
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') quoted = false;
      else { cell += c; if (c === "\n") line++; }
    } else if (c === '"' && start) { quoted = true; start = false; }
    else if (c === delim) { row.push(cell); cell = ""; start = true; }
    else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      endRow(); line++; start = true;
    } else { cell += c; start = false; }
  }
  if (cell !== "" || row.length) endRow();
  return rows;
}

function parseDistrict(text) {
  const t = text.trim().toUpperCase();
  if (!t) return null;
  if (["AL", "0", "00", "AT LARGE", "AT-LARGE"].includes(t)) return 1;
  const m = /^(?:[A-Z]{2}[- ]?)?(\d+)(?:\.0+)?(?:ST|ND|RD|TH)?$/.exec(t);
  if (!m) throw new Error(`unknown district '${text.trim()}'`);
  return Number(m[1]);
}

function matchMember(row, chamber, members) {
  const id = (row.id || "").trim();
  if (id) return members.find((m) => m.id === id) || null;
  const state = (row.state || "").trim().toUpperCase();
  const name = (row.name || "").trim();
  let found = members.filter((m) => m.state === state);
  if (chamber === "house" && (row.district || "").trim()) {
    const d = parseDistrict(row.district);
    found = found.filter((m) => m.district === d);
    if (name) found = found.filter((m) => sameName(name, m.name));
  } else found = found.filter((m) => name && sameName(name, m.name));
  return found.length === 1 ? found[0] : null;
}

// Returns {entries: {id: {position, notes}}, errors: [text]}. Throws when no row can be read.
function readSheet(text, chamber, members, rosterName) {
  text = text.replace(/^\ufeff/, "");
  if (text.startsWith("PK")) {
    throw new Error("This is an Excel workbook. Save it as CSV, or copy its cells and paste them.");
  }
  const delim = text.split("\n", 1)[0].includes("\t") ? "\t" : ",";
  const table = parseTable(text, delim);
  const cols = (table.length ? table[0].cells : []).map(words)
    .map((h) => (has(HEADERS, h) ? HEADERS[h] : h));
  const twice = COLUMNS.filter((c) => cols.filter((x) => x === c).length > 1).sort();
  if (twice.length) throw new Error(`the sheet has more than one column for ${twice.join(", ")}`);
  if (!cols.includes("position")) {
    throw new Error("the sheet needs a 'position' column (yes, lean yes, undecided, ...)");
  }
  if (!cols.includes("id") && !(cols.includes("name") && cols.includes("state"))) {
    throw new Error("the sheet needs an 'id' column, or 'name' and 'state' columns");
  }
  const entries = {}, errors = [];
  for (const { cells, line } of table.slice(1)) {
    if (!cells.some((c) => c.trim())) continue;
    const row = Object.create(null);
    cols.forEach((c, i) => { if (i < cells.length) row[c] = cells[i]; });
    try {
      const m = matchMember(row, chamber, members);
      const position = parsePosition(row.position || "");
      if (!m) {
        const who = COLUMNS.slice(0, 5).map((c) => (row[c] || "").trim()).filter(Boolean);
        throw new Error(`no single ${chamber} member of ${rosterName} matches '${who.join(", ")}'`);
      }
      if (has(entries, m.id)) throw new Error(`${m.name} (${m.id}) is on the sheet twice`);
      entries[m.id] = { position, notes: (row.notes || "").trim() };
    } catch (err) { errors.push(`line ${line}: ${err.message}`); }
  }
  return { entries, errors };
}

function writeSheet(members, entries) {
  const cell = (v) => (/[",\r\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);
  const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  const rows = [...members].sort((a, b) => cmp(a.state, b.state) ||
    (a.district || 0) - (b.district || 0) || cmp(a.name, b.name));
  const out = [COLUMNS.join(",")];
  for (const m of rows) {
    const e = has(entries, m.id) ? entries[m.id] : { position: "not recorded", notes: "" };
    out.push([m.id, m.name, m.party, m.state, m.district ? String(m.district) : "",
      e.position === "not recorded" ? "" : e.position, e.notes || ""].map(cell).join(","));
  }
  return out.join("\r\n") + "\r\n";
}

// ----------------------------------------------------------------- counting (see thresholds.py)

function carries(rule, yea, nay, present, base) {
  if (rule.kind === "majority_of_votes_cast") return yea > nay;
  if (rule.kind === "fraction_of_present") {
    return rule.q * yea >= rule.p * (yea + nay + (rule.present_in_denominator ? present : 0));
  }
  return rule.q * yea >= rule.p * base;
}
// Fewest PRO votes that win. It can exceed ``voting``: then this attendance cannot win the vote.
function required(gate, voting, present, base) {
  const r = gate.rule;
  if (gate.pass_direction === "pass") {
    if (r.kind === "majority_of_votes_cast") return Math.floor(voting / 2) + 1;
    const all = r.kind === "fraction_of_present"
      ? voting + (r.present_in_denominator ? present : 0) : base;
    return Math.ceil((r.p * all) / r.q);
  }
  for (let pro = 0; pro <= voting; pro++) {
    const con = voting - pro;
    if (!carries(r, con, pro, present, base)) return pro;
  }
  return voting + 1;
}

// gate: {id, chamber, rule, pass_direction}; body: {seats, vacancies, members}.
function countGate(gate, body, entries) {
  const counts = Object.fromEntries(POSITIONS.map((p) => [p, 0]));
  const blocs = {}, positions = {};
  for (const m of body.members) {
    const p = has(entries, m.id) ? entries[m.id].position : "not recorded";
    positions[m.id] = p;
    counts[p]++;
    if (!has(blocs, m.bloc)) blocs[m.bloc] = Object.fromEntries(POSITIONS.map((q) => [q, 0]));
    blocs[m.bloc][p]++;
  }
  const vacancies = body.vacancies + counts["seat vacant"];
  const voting = body.members.length - counts.present - counts.absent - counts["seat vacant"];
  const base = gate.rule.vacancies_reduce_base ? body.seats - vacancies : body.seats;
  const need = required(gate, voting, counts.present, base);
  const open = counts.yes + counts["lean yes"] + counts.undecided + counts["not recorded"];
  return {
    counts, blocs, positions, vacancies, voting, required: need,
    short: Math.max(0, need - counts.yes),
    short_with_leans: Math.max(0, need - counts.yes - counts["lean yes"]),
    reachable: open >= need,
    quorum: voting + counts.present >= Math.floor((body.seats - vacancies) / 2) + 1,
  };
}

if (typeof module !== "undefined") {
  module.exports = { POSITIONS, parsePosition, readSheet, writeSheet, countGate, sameName };
}
