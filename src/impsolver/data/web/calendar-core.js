// The scheduling behind the calendar page. No page access here, so the tests run this file in Node
// and compare it with impsolver's Python (portfolio.py). It covers the simple model only: each
// case holds one House lane, the Senate tries one case at a time, and no odds are involved.
"use strict";
const DAY = 86400000;
const MAX_CASES = 8;
const ordinal = (iso) => Math.round(Date.parse(`${iso}T00:00:00Z`) / DAY);
const isoDate = (n) => new Date(n * DAY).toISOString().slice(0, 10);
const weekday = (n) => (new Date(n * DAY).getUTCDay() + 6) % 7;   // Monday is 0, as in Python

// Working days of one chamber from ``start`` to ``last``, as day numbers.
function workDays(chamber, start, last, extra = []) {
  const on = new Set([...chamber.weekdays, ...extra]), out = [];
  const off = chamber.recess.map(([a, b]) => [ordinal(a), ordinal(b)]);
  for (let d = start; d <= last; d++) {
    if (on.has(weekday(d)) && !off.some(([a, b]) => a <= d && d <= b)) out.push(d);
  }
  return out;
}
function firstFrom(days, day) {
  let lo = 0, hi = days.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (days[mid] < day) lo = mid + 1; else hi = mid;
  }
  return lo;
}
// The n-th working day on or after ``day``; Infinity past the end of the calendar.
function nthFrom(days, day, n) {
  if (n <= 0) return day - 1;
  const i = firstFrom(days, day) + n - 1;
  return i < days.length ? days[i] : Infinity;
}

// setup: {start, deadline, lanes, saturdays}; calendar: {house, senate}, each {weekdays, recess}.
function prepare(setup, calendar) {
  const start = ordinal(setup.start), end = ordinal(setup.deadline), sat = setup.saturdays ? [5] : [];
  return {
    start, end, lanes: setup.lanes,
    house: workDays(calendar.house, start, end),
    senate: workDays(calendar.senate, start, end),
    trial: workDays(calendar.senate, start, end, sat),
  };
}

// Puts one case after those already in ``st``. Returns {slot, state}, or {why} when it cannot fit.
function placeCase(ctx, c, st) {
  const limit = c.finish_by ? Math.min(ctx.end, ordinal(c.finish_by)) : ctx.end;
  const earliest = Math.max(ctx.start, c.ready ? ordinal(c.ready) : ctx.start);
  let lane = 0;
  st.house.forEach((d, i) => {
    if (Math.max(d, earliest) < Math.max(st.house[lane], earliest)) lane = i;
  });
  const hStart = Math.max(st.house[lane], earliest);
  const hEnd = nthFrom(ctx.house, hStart, c.house_days);
  if (hEnd > ctx.end) return { why: "house" };
  const ready = hEnd + 1;
  if (ready > limit) return { why: "house" };
  let com = null, tStart, tEnd;
  if (c.committee) {
    const end = nthFrom(ctx.senate, ready, c.senate_days);
    if (end > limit) return { why: "committee" };
    com = [ready, end];
    tStart = Math.max(end + 1, st.senate);
    tEnd = nthFrom(ctx.trial, tStart, c.floor_days);
  } else {
    tStart = Math.max(ready, st.senate);
    tEnd = nthFrom(ctx.trial, tStart, c.senate_days);
  }
  if (tEnd > limit) return { why: "trial" };
  const house = st.house.slice();
  house[lane] = hEnd + 1;
  house.sort((a, b) => a - b);
  return {
    slot: { house: [hStart, hEnd], committee: com, trial: [tStart, tEnd], ready, limit },
    state: { house, senate: tEnd + 1 },
  };
}
const opening = (ctx) => ({ house: Array(ctx.lanes).fill(ctx.start), senate: ctx.start });

// Cases in the given order (indexes); one that does not fit is passed over.
function runOrder(ctx, cases, order) {
  let st = opening(ctx);
  const slots = {}, left = {};
  for (const i of order) {
    const got = placeCase(ctx, cases[i], st);
    if (got.slot) { slots[i] = got.slot; st = got.state; } else left[i] = got.why;
  }
  return { order: order.filter((i) => slots[i]), slots, left };
}

// The order that finishes the most cases, then the one whose last verdict comes first, then the
// one closest to the given order. Tries every order, which is why the page takes MAX_CASES.
function bestOrder(ctx, cases) {
  let best = { n: -1, last: Infinity, order: [] };
  const walk = (order, st, last) => {
    if (order.length > best.n || (order.length === best.n && last < best.last)) {
      best = { n: order.length, last, order };
    }
    for (let i = 0; i < cases.length; i++) {
      if (order.includes(i)) continue;
      const got = placeCase(ctx, cases[i], st);
      if (got.slot) walk([...order, i], got.state, Math.max(last, got.slot.trial[1]));
    }
  };
  walk([], opening(ctx), -Infinity);
  const rest = cases.map((_, i) => i).filter((i) => !best.order.includes(i));
  const out = runOrder(ctx, cases, [...best.order, ...rest]);
  // A case that would not even fit first is told apart from one crowded out by the others.
  for (const i of rest) out.left[i] = { why: out.left[i], alone: !!placeCase(ctx, cases[i], opening(ctx)).slot };
  return out;
}
function givenOrder(ctx, cases) {
  const out = runOrder(ctx, cases, cases.map((_, i) => i));
  for (const i of Object.keys(out.left)) {
    out.left[i] = { why: out.left[i], alone: !!placeCase(ctx, cases[i], opening(ctx)).slot };
  }
  return out;
}

if (typeof module !== "undefined") {
  module.exports = { ordinal, isoDate, workDays, prepare, runOrder, bestOrder, givenOrder, MAX_CASES };
}
