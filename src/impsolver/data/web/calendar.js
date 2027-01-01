"use strict";
{
  const DATA = JSON.parse(document.getElementById("data").textContent);
  const $ = (id) => document.getElementById(id);
  const STORE = `impsolver-calendar:${DATA.name}`;
  const FIELDS = ["case", "house_days", "tried_by", "senate_days", "ready", "verdict_by"];
  const TITLES = {
    case: "Case", house_days: "House days", tried_by: "Tried by", senate_days: "Senate days",
    ready: "Ready for the House", verdict_by: "Verdict needed by",
  };
  const blank = (n) => ({ name: `Case ${n}`, house_days: 20, committee: false, senate_days: 15, ready: "", finish_by: "" });
  let state = {
    start: DATA.start, deadline: DATA.end, lanes: 2, saturdays: DATA.trial_saturdays, mode: "best",
    cases: [blank("A"), blank("B"), blank("C")],
  };
  let undo = [], dirty = false;

  const el = (tag, props = {}, ...kids) => {
    const n = Object.assign(document.createElement(tag), props);
    n.append(...kids);
    return n;
  };
  const say = (text, bad = false) => { $("msg").textContent = text; $("msg").className = bad ? "msg bad" : "msg"; };
  const fmt = (n, year = false) => new Date(n * DAY).toLocaleDateString("en-US",
    { month: "short", day: "numeric", ...(year ? { year: "numeric" } : {}), timeZone: "UTC" });
  const isDay = (t) => /^\d{4}-\d{2}-\d{2}$/.test(t) && !Number.isNaN(Date.parse(`${t}T00:00:00Z`)) &&
    isoDate(ordinal(t)) === t;
  const whole = (v) => { const n = Number(v); return Number.isInteger(n) && n >= 1 && n <= 400 ? n : null; };

  function keep() {
    try {
      if ($("remember").checked) localStorage.setItem(STORE, JSON.stringify(state));
      else localStorage.removeItem(STORE);
    } catch { say("This browser did not let the page remember the cases. Save the spreadsheet instead.", true); }
  }
  function change(fn) {
    undo.push(JSON.stringify(state));
    if (undo.length > 50) undo.shift();
    fn();
    dirty = true;
    keep();
    drawPlan();
  }

  // ------------------------------------------------------------------------------- the plan

  function problem() {
    if (!isDay(state.start) || !isDay(state.deadline)) return "Enter a first and last day.";
    if (state.deadline < state.start) return "The last day is before the first day.";
    if (ordinal(state.deadline) - ordinal(state.start) > 1500) return "Choose a window of four years or less.";
    if (!state.cases.length) return "Add a case to start.";
    return "";
  }
  const WHY = {
    house: "The House work would not finish in time.",
    committee: "The Senate committee would not finish in time.",
    trial: "The Senate would not reach a verdict in time.",
  };

  function drawPlan() {
    $("undo").disabled = !undo.length;
    $("add").disabled = state.cases.length >= MAX_CASES;
    const bad = problem();
    $("detail").hidden = $("legend").hidden = $("chart").hidden = $("dates").hidden = !!bad;
    if (bad) { $("headline").textContent = bad; return; }
    const ctx = prepare(state, DATA);
    const cases = state.cases.map((c) => ({ ...c, floor_days: DATA.committee_floor_days }));
    const plan = state.mode === "best" ? bestOrder(ctx, cases) : givenOrder(ctx, cases);
    const n = plan.order.length, all = cases.length;
    const by = fmt(ctx.end, true);
    $("headline").textContent = all === 1 ? (n ? `The case fits by ${by}` : `The case does not fit by ${by}`)
      : n === all ? `All ${all} cases fit by ${by}` : `${n} of ${all} cases fit by ${by}`;
    const last = Math.max(...plan.order.map((i) => plan.slots[i].trial[1]));
    const notes = [];
    if (n) notes.push(`${n === 1 ? "The verdict comes" : "The last verdict comes"} on ${fmt(last, true)}.`);
    if (n > 1) notes.push(`Senate order: ${plan.order.map((i) => cases[i].name).join(", ")}.`);
    // The data covers whole years.
    const from = Number(DATA.start.slice(0, 4)), to = Number(DATA.end.slice(0, 4));
    if (Number(state.deadline.slice(0, 4)) > to) {
      notes.push(`This page has no schedule after ${to}, so every weekday from January ${to + 1} on counts as a session day.`);
    }
    if (Number(state.start.slice(0, 4)) < from) {
      notes.push(`This page has no schedule before ${from}, so every weekday before then counts as a session day.`);
    }
    $("detail").textContent = notes.join(" ");
    drawChart(ctx, cases, plan);
    drawDates(ctx, cases, plan);
  }

  // A lane can open on a weekend or in a recess; show the first day work happens.
  const onDay = (days, d) => days[firstFrom(days, d)] ?? d;
  function spans(ctx, s) {
    const out = [["house", "House", onDay(ctx.house, s.house[0]), s.house[1]]];
    if (s.committee) out.push(["committee", "Senate committee", onDay(ctx.senate, s.committee[0]), s.committee[1]]);
    out.push(["trial", s.committee ? "Senate floor" : "Senate trial", onDay(ctx.trial, s.trial[0]), s.trial[1]]);
    return out;
  }

  function drawChart(ctx, cases, plan) {
    const len = ctx.end - ctx.start + 1;
    const pct = (d) => (100 * (d - ctx.start)) / len;
    const months = [];
    for (let d = ctx.start; d <= ctx.end; d++) {
      const t = new Date(d * DAY);
      if (t.getUTCDate() === 1) months.push([d, t.getUTCMonth()]);
    }
    const every = months.length > 14 ? 3 : 1;
    const lines = () => months.map(([d]) => { const i = el("i"); i.style.left = `${pct(d)}%`; return i; });
    const bar = (cls, a, b, title) => {
      const s = el("span", { className: cls, title });
      s.style.left = `${pct(a)}%`;
      s.style.width = `${(100 * (b - a + 1)) / len}%`;
      return s;
    };
    const row = (name, kind, ...kids) => el("div", { className: "row" },
      el("div", { className: "name", textContent: name, title: name }), el("div", { className: `track ${kind}` }, ...lines(), ...kids));
    const labels = months.filter(([, m]) => m % every === 0).map(([d, m]) => {
      const b = el("b", { textContent: new Date(Date.UTC(2027, m, 1)).toLocaleDateString("en-US",
        { month: matchMedia("(max-width:640px)").matches ? "narrow" : "short", timeZone: "UTC" }) });
      b.style.left = `${pct(d)}%`;
      return b;
    });
    const out = (ch) => DATA[ch].recess.map(([a, b]) => [Math.max(ordinal(a), ctx.start), Math.min(ordinal(b), ctx.end)])
      .filter(([a, b]) => a <= b).map(([a, b]) => bar("recess", a, b, `Out ${fmt(a)}${a === b ? "" : ` to ${fmt(b)}`}`));
    const rest = cases.map((_, i) => i).filter((i) => !plan.slots[i]);
    $("chart").replaceChildren(
      row("", "months", ...labels),
      row("House out", "slim", ...out("house")),
      row("Senate out", "slim", ...out("senate")),
      ...plan.order.map((i) => row(cases[i].name, "", ...spans(ctx, plan.slots[i]).map(([cls, what, a, b]) =>
        bar(cls, a, b, `${cases[i].name}, ${what}: ${fmt(a)} to ${fmt(b)}`)))),
      ...rest.map((i) => row(cases[i].name, "", el("em", { textContent: "Does not fit" }))));
    $("chart").setAttribute("aria-label", `Timeline. The table below gives the same dates.`);
  }

  function drawDates(ctx, cases, plan) {
    const heads = ["Case", "House", "Senate", "Verdict", "Room to spare"];
    const cell = (i, text) => { const c = el("td", { textContent: text }); c.dataset.label = heads[i]; return c; };
    const rows = plan.order.map((i) => {
      const s = plan.slots[i], sp = spans(ctx, s);
      const range = ([, , a, b]) => (a === b ? fmt(a) : `${fmt(a)} to ${fmt(b)}`);
      const spare = firstFrom(ctx.trial, s.limit + 1) - firstFrom(ctx.trial, s.trial[1] + 1);
      return el("tr", {}, cell(0, cases[i].name), cell(1, range(sp[0])),
        cell(2, sp.length === 3 ? `Committee ${range(sp[1])}, floor ${range(sp[2])}` : range(sp[1])),
        cell(3, fmt(s.trial[1], true)), cell(4, `${spare} Senate ${spare === 1 ? "day" : "days"}`));
    });
    for (const [i, { why, alone }] of Object.entries(plan.left)) {
      const c = cell(1, `${WHY[why]} ${alone ? "It fits only if it goes ahead of other cases." : "It would not fit even if it went first."}`);
      c.colSpan = 4;
      c.dataset.label = "Does not fit";
      rows.push(el("tr", {}, cell(0, cases[i].name), c));
    }
    $("dates").replaceChildren(
      el("thead", {}, el("tr", {}, ...heads.map((h) => el("th", { textContent: h })))),
      el("tbody", {}, ...rows));
  }

  // -------------------------------------------------------------------------------- the form

  function drawForm() {
    $("start").value = state.start;
    $("deadline").value = state.deadline;
    $("lanes").value = state.lanes;
    $("mode").value = state.mode;
    $("saturdays").checked = state.saturdays;
    $("cases").replaceChildren(...state.cases.map((c, i) => {
      const input = (key, type, check) => {
        const field = { name: "case", finish_by: "verdict_by" }[key] || key;
        const n = el("input", { type, value: c[key] });
        if (type === "number") Object.assign(n, { min: 1, max: 400, step: 1 });
        n.setAttribute("aria-label", `${TITLES[field]}, ${c.name}`);
        n.addEventListener("change", () => {
          const v = check(n.value);
          if (v === null) {
            n.value = c[key];
            say(type === "number" ? "Enter a whole number of days from 1 to 400." : "Enter a name.", true);
            return;
          }
          say("");
          change(() => { state.cases[i][key] = v; });
          c[key] = v;
        });
        return n;
      };
      const by = el("select", {}, el("option", { value: "", textContent: "Full Senate", selected: !c.committee }),
        el("option", { value: "1", textContent: "Committee", selected: c.committee }));
      by.setAttribute("aria-label", `Tried by, ${c.name}`);
      by.addEventListener("change", () => change(() => { state.cases[i].committee = !!by.value; }));
      const drop = el("button", { type: "button", textContent: "Remove" });
      drop.setAttribute("aria-label", `Remove ${c.name}`);
      drop.addEventListener("click", () => { change(() => state.cases.splice(i, 1)); drawForm(); });
      const cells = [input("name", "text", (v) => v.trim() || null), input("house_days", "number", whole), by,
        input("senate_days", "number", whole), input("ready", "date", (v) => v), input("finish_by", "date", (v) => v)];
      return el("tr", {}, ...cells.map((x, k) => {
        const td = el("td", {}, x);
        td.dataset.label = TITLES[FIELDS[k]];
        return td;
      }), el("td", {}, drop));
    }));
  }
  $("add").addEventListener("click", () => {
    const used = new Set(state.cases.map((c) => c.name));
    const letter = [..."ABCDEFGHIJKLMNOP"].find((x) => !used.has(`Case ${x}`));
    change(() => state.cases.push(blank(letter)));
    drawForm();
    $("cases").lastElementChild.querySelector("input").select();
  });
  $("start").addEventListener("change", () => change(() => { state.start = $("start").value; }));
  $("deadline").addEventListener("change", () => change(() => { state.deadline = $("deadline").value; }));
  $("mode").addEventListener("change", () => change(() => { state.mode = $("mode").value; }));
  $("saturdays").addEventListener("change", () => change(() => { state.saturdays = $("saturdays").checked; }));
  $("lanes").addEventListener("change", () => {
    const n = whole($("lanes").value);
    if (n === null || n > MAX_CASES) { $("lanes").value = state.lanes; say(`Enter a whole number from 1 to ${MAX_CASES}.`, true); return; }
    change(() => { state.lanes = n; });
  });

  // -------------------------------------------------------------------------- saving, opening

  const quote = (v) => (/[",\r\n]/.test(v) ? `"${v.replace(/"/g, '""')}"` : v);
  $("save").addEventListener("click", () => {
    const rows = [FIELDS.map((f) => TITLES[f])];
    for (const c of state.cases) {
      rows.push([c.name, String(c.house_days), c.committee ? "Committee" : "Full Senate", String(c.senate_days), c.ready, c.finish_by]);
    }
    const text = rows.map((r) => r.map(quote).join(",")).join("\r\n") + "\r\n";
    const a = el("a", { href: URL.createObjectURL(new Blob(["\ufeff", text], { type: "text/csv" })), download: "impeachment-cases.csv" });
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    dirty = false;
    say("Saved the list of cases as a spreadsheet. It opens in Excel. The planning window is not saved with it.");
  });
  // Excel rewrites dates as 3/15/2027 when it saves a CSV.
  function readDate(text) {
    const t = text.trim();
    if (!t || isDay(t)) return t;
    const m = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/.exec(t);
    const day = m ? `${m[3]}-${m[1].padStart(2, "0")}-${m[2].padStart(2, "0")}` : "";
    if (!isDay(day)) throw new Error(`the date '${t}' is not one I can read; write it as 2027-03-15`);
    return day;
  }
  $("file").addEventListener("change", async () => {
    const f = $("file").files[0];
    $("file").value = "";
    if (!f) return;
    try {
      const text = (await f.text()).replace(/^\ufeff/, "");
      if (text.startsWith("PK")) throw new Error("This is an Excel workbook. Save it as CSV first.");
      const table = parseTable(text, text.split("\n", 1)[0].includes("\t") ? "\t" : ",");
      const cols = (table.length ? table[0].cells : []).map(words);
      const at = FIELDS.map((k) => cols.indexOf(words(TITLES[k])));
      if (at[0] < 0 || at[1] < 0 || at[3] < 0) throw new Error("The sheet needs the columns Case, House days and Senate days.");
      const cases = [];
      for (const { cells, line } of table.slice(1)) {
        if (!cells.some((x) => x.trim())) continue;
        const [name, hd, by, sd, ready, end] = at.map((k) => (k < 0 ? "" : (cells[k] || "").trim()));
        try {
          if (!name) throw new Error("the case has no name");
          if (whole(hd) === null || whole(sd) === null) throw new Error("the days must be whole numbers from 1 to 400");
          if (by && !["full senate", "committee"].includes(words(by))) throw new Error(`'${by}' is not Full Senate or Committee`);
          cases.push({ name, house_days: whole(hd), committee: words(by) === "committee", senate_days: whole(sd), ready: readDate(ready), finish_by: readDate(end) });
        } catch (err) { throw new Error(`Nothing was changed. Line ${line}: ${err.message}.`); }
      }
      if (!cases.length) throw new Error("The sheet has no cases.");
      if (cases.length > MAX_CASES) throw new Error(`The sheet has ${cases.length} cases. This page takes up to ${MAX_CASES}.`);
      change(() => { state.cases = cases; });
      drawForm();
      say(`Opened ${cases.length} ${cases.length === 1 ? "case" : "cases"}.`);
    } catch (err) { say(err.message, true); }
  });
  $("print").addEventListener("click", () => window.print());
  $("undo").addEventListener("click", () => {
    if (!undo.length) return;
    state = JSON.parse(undo.pop());
    keep(); drawForm(); drawPlan(); say("Undid the last change.");
  });
  $("remember").addEventListener("change", () => {
    keep();
    if (!$("remember").checked) say("Nothing is stored on this computer now.");
  });
  window.addEventListener("beforeunload", (e) => { if (dirty && !$("remember").checked) e.preventDefault(); });

  try {
    const was = JSON.parse(localStorage.getItem(STORE) || "null");
    if (was) {
      const cases = was.cases.map((c) => ({
        name: String(c.name), house_days: whole(c.house_days), committee: !!c.committee, senate_days: whole(c.senate_days),
        ready: isDay(c.ready) ? c.ready : "", finish_by: isDay(c.finish_by) ? c.finish_by : "",
      }));
      if (cases.length <= MAX_CASES && cases.every((c) => c.house_days && c.senate_days)) {
        state = {
          start: String(was.start), deadline: String(was.deadline), lanes: Math.min(whole(was.lanes) || 2, MAX_CASES),
          saturdays: !!was.saturdays, mode: was.mode === "given" ? "given" : "best", cases,
        };
        $("remember").checked = true;
      }
    }
  } catch { /* storage is off or unreadable: start fresh */ }
  drawForm();
  drawPlan();
}
