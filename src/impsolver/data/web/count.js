"use strict";
{
  const DATA = JSON.parse(document.getElementById("data").textContent);
  const $ = (id) => document.getElementById(id);
  const VOTES = {
    H1: ["House: table it", "to defeat a motion to table", "nay"],
    H2: ["House: adopt an article", "to adopt the article", "yea"],
    S1: ["Senate: dismiss it", "to defeat a motion to dismiss", "nay"],
    S2: ["Senate: convict", "to convict", "yea"],
    S3: ["Senate: disqualify", "to bar from future office", "yea"],
  };
  const CLS = {
    yes: "yes", "lean yes": "leanyes", undecided: "open", "not recorded": "open",
    "lean no": "leanno", no: "no", present: "out", absent: "out", "seat vacant": "out",
  };
  const ORDER = ["yes", "lean yes", "undecided", "not recorded", "lean no", "no", "present",
    "absent", "seat vacant"];
  const STORE = `impsolver-count:${DATA.name}`;
  const gates = Object.fromEntries(DATA.gates.map((g) => [g.id, g]));
  let state = { sheets: {} };            // gate id -> member id -> {position, notes}
  let gate = DATA.gates.find((g) => g.id === "S2") ? "S2" : DATA.gates[0].id;
  let onlyPosition = null, undo = [], dirty = false;

  const el = (tag, props = {}, ...kids) => {
    const n = Object.assign(document.createElement(tag), props);
    n.append(...kids);
    return n;
  };
  const sheet = () => (state.sheets[gate] = state.sheets[gate] || {});
  const body = () => DATA.bodies[gates[gate].chamber];
  const where = (m) => (gates[gate].chamber === "house" ? `${m.state}-${m.district ?? ""}` : m.state);
  const cap = (s) => s[0].toUpperCase() + s.slice(1);
  const say = (text, bad = false) => { $("msg").textContent = text; $("msg").className = bad ? "msg bad" : "msg"; };

  function keep() {
    try {
      if ($("remember").checked) localStorage.setItem(STORE, JSON.stringify(state));
      else localStorage.removeItem(STORE);
    } catch { say("This browser did not let the page remember the count. Save the sheet instead.", true); }
  }
  function change(fn) {
    undo.push(JSON.stringify(state));
    if (undo.length > 50) undo.shift();
    fn();
    dirty = true;
    keep();
  }

  // ------------------------------------------------------------------------------- result

  function drawResult() {
    const g = gates[gate], c = countGate(g, body(), sheet()), seats = body().seats;
    const [, goal, side] = VOTES[gate] || [gate, `at ${gate}`, g.pass_direction === "pass" ? "yea" : "nay"];
    const n = c.short;
    $("headline").textContent = n === 0 ? `Enough firm votes ${goal}`
      : `${n} more ${n === 1 ? "vote" : "votes"} needed ${goal}`;
    const lean = c.counts["lean yes"];
    $("detail").textContent = `${c.counts.yes} firm of ${c.required} needed.` +
      (lean && n ? (c.short_with_leans ? ` Counting ${lean} leaning yes, still ${c.short_with_leans} short.`
        : ` Counting ${lean} leaning yes, that is enough.`) : "");
    const notes = [`A member who supports the case votes ${side} on this one. ${c.voting} members are expected to vote yea or nay.`];
    if (!c.quorum) notes.unshift("No quorum: too few members would be in the chamber.");
    if (!c.reachable) notes.unshift("Out of reach unless members at no or lean no change position.");
    $("facts").textContent = notes.join(" ");

    const counts = { ...c.counts, "seat vacant": c.vacancies };
    $("segs").replaceChildren(...ORDER.filter((p) => counts[p]).map((p) => {
      const pct = (100 * counts[p]) / seats;
      const text = pct > 16 ? `${counts[p]} ${p}` : pct > 4 ? String(counts[p]) : "";
      const d = el("div", { className: CLS[p], textContent: text, title: `${counts[p]} ${p}` });
      d.style.flex = `${counts[p]} 0 0`;
      return d;
    }));
    const at = (100 * Math.min(c.required, seats)) / seats;
    $("line").style.left = `${at}%`;
    $("line").className = at > 85 ? "line r" : at < 15 ? "line l" : "line";
    $("need").textContent = `${c.required} needed`;
    $("bar").setAttribute("aria-label", `${ORDER.filter((p) => counts[p]).map((p) => `${counts[p]} ${p}`).join(", ")}; ${c.required} needed`);
    $("tally").replaceChildren(...ORDER.map((p) => {
      const b = el("button", { type: "button", className: counts[p] ? "" : "zero" }, el("span", { className: `sw ${CLS[p]}` }), `${counts[p]} ${p}`);
      b.setAttribute("aria-pressed", String(onlyPosition === p));
      b.addEventListener("click", () => { onlyPosition = onlyPosition === p ? null : p; draw(); });
      return b;
    }));

    const cols = ORDER.filter((p) => Object.values(c.blocs).some((b) => b[p]));
    const cell = (tag, v, num) => el(tag, { textContent: String(v), className: num ? "n" : "" });
    $("blocs").replaceChildren(
      el("thead", {}, el("tr", {}, cell("th", "Caucus"), ...cols.map((p) => cell("th", cap(p), true)))),
      el("tbody", {}, ...Object.keys(c.blocs).sort().map((b) =>
        el("tr", {}, cell("th", b), ...cols.map((p) => cell("td", c.blocs[b][p], true))))));
    drawBrief(c);
    $("undo").disabled = !undo.length;
  }

  // The printed page: the result above, then everyone who is not settled.
  function drawBrief(c) {
    const parts = [];
    for (const p of ["lean yes", "undecided", "not recorded", "lean no"]) {
      const ms = body().members.filter((m) => c.positions[m.id] === p);
      if (!ms.length) continue;
      parts.push(el("h3", { textContent: `${cap(p)} (${ms.length})` }));
      if (p === "not recorded" && ms.length > 60) {
        parts.push(el("p", { textContent: "Too many to list here." }));
        continue;
      }
      parts.push(el("ul", {}, ...ms.map((m) => {
        const note = (sheet()[m.id] || {}).notes;
        return el("li", { textContent: `${m.name} (${m.party}, ${where(m)})${note ? `: ${note}` : ""}` });
      })));
    }
    $("briefdate").textContent = `Printed ${new Date().toLocaleDateString()}. Roster as of ${DATA.as_of}.`;
    $("brieflist").replaceChildren(...parts);
  }

  // ------------------------------------------------------------------------------ members

  function shown() {
    const q = $("search").value.trim().toLowerCase(), bloc = $("bloc").value, st = $("state").value;
    return body().members.filter((m) => (!bloc || m.bloc === bloc) && (!st || m.state === st) &&
      (!q || m.name.toLowerCase().includes(q)) &&
      (!onlyPosition || ((sheet()[m.id] || {}).position || "not recorded") === onlyPosition));
  }
  function setPosition(id, position) {
    sheet()[id] = { notes: "", ...sheet()[id], position };
  }
  function options(selected) {
    return POSITIONS.map((p) => el("option", { value: p, textContent: p === "not recorded" ? "not recorded" : p, selected: p === selected }));
  }
  function drawMembers() {
    const ms = shown();
    $("shown").textContent = `${ms.length} of ${body().members.length} members shown` +
      (onlyPosition ? `, only those at “${onlyPosition}”` : "");
    $("apply").textContent = `Set all ${ms.length} shown`;
    $("apply").disabled = !ms.length;
    $("members").replaceChildren(...ms.map((m) => {
      const e = sheet()[m.id] || { position: "not recorded", notes: "" };
      const sw = el("span", { className: `sw ${CLS[e.position]}` });
      const sel = el("select", {}, ...options(e.position));
      sel.setAttribute("aria-label", `Position of ${m.name}`);
      sel.addEventListener("change", () => {
        change(() => setPosition(m.id, sel.value));
        sw.className = `sw ${CLS[sel.value]}`;
        drawResult();
      });
      const note = el("input", { value: e.notes || "", placeholder: "Notes" });
      note.setAttribute("aria-label", `Notes on ${m.name}`);
      note.addEventListener("change", () => {
        change(() => { sheet()[m.id] = { position: "not recorded", ...sheet()[m.id], notes: note.value }; });
        drawResult();
      });
      return el("tr", {}, el("td", { textContent: m.name }),
        el("td", { textContent: `${m.party}, ${where(m)}` }),
        el("td", {}, el("div", { className: "pos" }, sw, sel)), el("td", {}, note));
    }));
  }
  function drawChoices() {
    const fill = (id, all, values) => {
      const old = $(id).value;
      $(id).replaceChildren(el("option", { value: "", textContent: all }), ...values.map((v) => el("option", { value: v, textContent: v })));
      $(id).value = values.includes(old) ? old : "";
    };
    const uniq = (k) => [...new Set(body().members.map((m) => m[k]))].sort();
    fill("bloc", "Every caucus", uniq("bloc"));
    fill("state", "Every state", uniq("state"));
    const others = DATA.gates.filter((g) => g.id !== gate && g.chamber === gates[gate].chamber &&
      Object.keys(state.sheets[g.id] || {}).length);
    $("copyfrom").replaceChildren(el("option", { value: "", textContent: "Copy from another vote" }),
      ...others.map((g) => el("option", { value: g.id, textContent: (VOTES[g.id] || [g.id])[0] })));
    $("copyfrom").hidden = !others.length;
    $("votes").replaceChildren(...DATA.gates.map((g) => {
      const b = el("button", { type: "button", textContent: (VOTES[g.id] || [`${g.id}: ${g.label}`])[0] });
      b.setAttribute("aria-pressed", String(g.id === gate));
      b.addEventListener("click", () => { gate = g.id; onlyPosition = null; say(""); draw(); });
      return b;
    }));
  }
  function draw() { drawChoices(); drawResult(); drawMembers(); }

  // ------------------------------------------------------------------------------- sheets

  function load(text) {
    try {
      const { entries, errors } = readSheet(text, gates[gate].chamber, body().members, DATA.name);
      const n = Object.keys(entries).length;
      if (!n) throw new Error(errors.length ? `No row could be used.\n${errors.slice(0, 8).join("\n")}` : "The sheet has no rows.");
      change(() => { state.sheets[gate] = entries; });
      onlyPosition = null;
      draw();
      const missing = body().members.length - n;
      say(`Read ${n} ${n === 1 ? "member" : "members"} for “${(VOTES[gate] || [gate])[0]}”.` +
        (missing ? ` ${missing} are not on the sheet and count as not recorded.` : "") +
        (errors.length ? `\n${errors.length} ${errors.length === 1 ? "row was" : "rows were"} left out:\n${errors.slice(0, 8).join("\n")}${errors.length > 8 ? "\n…" : ""}` : ""),
      errors.length > 0);
      return true;
    } catch (err) { say(cap(err.message), true); return false; }
  }
  $("file").addEventListener("change", async () => {
    const f = $("file").files[0];
    $("file").value = "";
    if (!f) return;
    const bytes = await f.arrayBuffer();
    let text;
    try { text = new TextDecoder("utf-8", { fatal: true }).decode(bytes); }
    catch { text = new TextDecoder("windows-1252").decode(bytes); }
    load(text);
  });
  $("paste").addEventListener("click", () => {
    $("pastebox").hidden = !$("pastebox").hidden;
    if (!$("pastebox").hidden) $("pastetext").focus();
  });
  $("usepaste").addEventListener("click", () => {
    if (load($("pastetext").value)) { $("pastetext").value = ""; $("pastebox").hidden = true; }
  });
  $("save").addEventListener("click", () => {
    const blob = new Blob(["\ufeff", writeSheet(body().members, sheet())], { type: "text/csv" });
    const a = el("a", { href: URL.createObjectURL(blob), download: `whip-${DATA.name}-${gate}.csv` });
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    // Only this vote was saved; others may still hold unsaved changes.
    dirty = Object.keys(state.sheets).some((g) => g !== gate && Object.keys(state.sheets[g]).length);
    say(`Saved a spreadsheet for this vote only. It opens in Excel.${dirty ? " Save the other votes too." : ""}`);
  });
  $("print").addEventListener("click", () => window.print());
  $("undo").addEventListener("click", () => {
    if (!undo.length) return;
    state = JSON.parse(undo.pop());
    keep(); draw(); say("Undid the last change.");
  });
  $("clear").addEventListener("click", () => {
    change(() => { state.sheets[gate] = {}; });
    onlyPosition = null; draw(); say("Cleared this vote. Undo brings it back.");
  });
  $("copyfrom").addEventListener("change", () => {
    const from = $("copyfrom").value;
    if (!from) return;
    change(() => { state.sheets[gate] = JSON.parse(JSON.stringify(state.sheets[from])); });
    draw(); say(`Copied positions from “${(VOTES[from] || [from])[0]}”.`);
  });
  $("remember").addEventListener("change", () => {
    keep();
    if (!$("remember").checked) say("Nothing is stored on this computer now.");
  });
  $("apply").addEventListener("click", () => {
    const ms = shown(), p = $("bulk").value;
    change(() => ms.forEach((m) => setPosition(m.id, p)));
    if (onlyPosition) onlyPosition = null;
    draw(); say(`Set ${ms.length} members to “${p}”.`);
  });
  for (const id of ["search", "bloc", "state"]) $(id).addEventListener("input", drawMembers);
  $("bulk").replaceChildren(...options("yes"));
  window.addEventListener("beforeunload", (e) => { if (dirty && !$("remember").checked) e.preventDefault(); });

  try {
    const old = localStorage.getItem(STORE);
    if (old) {
      const was = JSON.parse(old);
      // Keep only what this page can show, in case an older version wrote it.
      for (const g of DATA.gates) {
        const known = new Set(DATA.bodies[g.chamber].members.map((m) => m.id)), clean = {};
        for (const [id, e] of Object.entries((was.sheets || {})[g.id] || {})) {
          if (known.has(id) && e && POSITIONS.includes(e.position)) clean[id] = { position: e.position, notes: String(e.notes || "") };
        }
        state.sheets[g.id] = clean;
      }
      $("remember").checked = true;
    }
  } catch { /* storage is off or unreadable: start empty */ }
  draw();
}
