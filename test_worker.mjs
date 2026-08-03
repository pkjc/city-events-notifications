// node test_worker.mjs  — checks the filter against the real generated feed.
import { readFileSync } from "node:fs";
import assert from "node:assert";

const src = readFileSync("worker.js", "utf8")
  .replace(/^export default \{[\s\S]*?\n\};\n/m, "");   // drop the fetch handler
const { filter, unfold } = await import(
  "data:text/javascript," + encodeURIComponent(src + "\nexport { filter, unfold };"));

const ics = readFileSync(process.argv[2] ?? "/tmp/troy.ics", "utf8");
const count = s => (s.match(/BEGIN:VEVENT/g) ?? []).length;

// Digests are rebuilt rather than tag-matched, so tag assertions must ignore
// them or they look like events that slipped past the filter.
const isDigest = b => /CATEGORIES:[^\r\n]*digest/.test(b);
const eventBlocks = s => s.split("BEGIN:VEVENT").slice(1).filter(b => !isDigest(b));
const countEvents = s => eventBlocks(s).length;

// build a selection object from {i:[...], a:[...], ...}
const sel = o => Object.fromEntries(
  ["i", "a", "k", "t", "m"].map(ax => [ax, new Set(o[ax] ?? [])]));

const all = count(ics);
const concerts = filter(ics, sel({ i: ["concerts"] }));
const senior = filter(ics, sel({ i: ["senior"] }));
const both = filter(ics, sel({ i: ["concerts", "senior"] }));

assert(all > 0, "fixture has no events");
assert(count(concerts) > 0, "concerts filter dropped everything");
assert(count(concerts) < all, "concerts filter kept everything");

// union, not sum — an event tagged both must not be counted twice
assert(count(both) <= count(concerts) + count(senior));
assert(count(both) >= Math.max(count(concerts), count(senior)));

// structure survives
assert(concerts.startsWith("BEGIN:VCALENDAR"), "lost calendar header");
assert(concerts.trimEnd().endsWith("END:VCALENDAR"), "lost calendar footer");
assert.equal((concerts.match(/BEGIN:VEVENT/g) ?? []).length,
             (concerts.match(/END:VEVENT/g) ?? []).length, "unbalanced VEVENT");
assert(ics.includes("CATEGORIES:digest"), "fixture should contain a digest");

// every kept event actually carries the tag
for (const b of eventBlocks(concerts)) {
  assert(/CATEGORIES:[^\r\n]*concerts/.test(b), "kept an untagged event");
}

// two axes: interest ORs, audience ANDs
const sports = filter(ics, sel({ i: ["sports"] }));
const sportsAdult = filter(ics, sel({ i: ["sports"], a: ["adult"] }));
assert(count(sportsAdult) < count(sports), "audience filter did nothing");
assert(count(sportsAdult) > 0, "audience filter dropped everything");
for (const b of eventBlocks(sportsAdult)) {
  const cats = b.match(/CATEGORIES:([^\r\n]*)/)[1].split(",");
  assert(cats.includes("sports"), "interest not applied");
  assert(cats.includes("adult") || cats.includes("allages"), "audience not applied");
}
// All Ages events survive an audience filter they don't literally carry.
// Uses "events" because no sports session in this catalog is tagged allages.
const dropIn = filter(ics, sel({ i: ["events"], a: ["adult"] }));
assert(eventBlocks(dropIn).some(b => /CATEGORIES:[^\r\n]*allages/.test(b)),
  "All Ages events lost to the audience filter");
// audience alone, no interest
const adultOnly = filter(ics, sel({ a: ["adult"] }));
assert(count(adultOnly) > count(sportsAdult), "audience-only should be broader");

// unknown tag yields an empty but still-valid calendar
const none = filter(ics, sel({ i: ["nonexistent"] }));
assert.equal(count(none), 0);
assert(none.includes("BEGIN:VCALENDAR") && none.includes("END:VCALENDAR"));

// folding round-trips: no line over 75 octets, and unfolding restores content
const enc = new TextEncoder();
for (const l of concerts.split("\r\n")) {
  assert(enc.encode(l).length <= 75, `line too long: ${l.slice(0, 40)}`);
}
assert.deepEqual(unfold(filter(concerts, sel({ i: ["concerts"] }))), unfold(concerts),
                 "re-filtering changed the feed");

// --- parity: the page's matcher must agree with the Worker's ---
// The page shows a count before you subscribe; if these drift, it lies.
const page = readFileSync("index.html", "utf8");
const fnSrc = page.match(/function matches\([^)]*\) \{[\s\S]*?\n  \}/);
assert(fnSrc, "could not find matches() in index.html — did it get renamed?");
const axesSrc = page.match(/var AXES = \[[^\]]*\];/);
assert(axesSrc, "could not find AXES in index.html");
const { matches } = await import("data:text/javascript," +
  encodeURIComponent(axesSrc[0] + "\n" + fnSrc[0] + "\nexport { matches };"));

const catsOf = block => (block.match(/CATEGORIES:([^\r\n]*)/) ?? [, ""])[1]
  .split(",").filter(Boolean);
const blocks = ics.split("BEGIN:VEVENT").slice(1).map(catsOf);

// every month present in the feed, so the month axis is covered by real values
const months = [...new Set(blocks.flat().filter(t => /^m\d{4}-\d{2}$/.test(t)))].sort();
assert(months.length >= 2, `expected several months, got ${months}`);
// HORIZON_MONTHS in make_ics.py caps the feed, which caps the page's chips.
assert(months.length <= 6, `feed spans ${months.length} months: ${months}`);
// No recurrence may run past the horizon. UNTIL is UTC and the horizon is
// local midnight-ish, so it can legitimately land on the 1st of the next month.
const [hy, hm] = months[months.length - 1].slice(1).split("-").map(Number);
const limit = `${hm === 12 ? hy + 1 : hy}${String(hm % 12 + 1).padStart(2, "0")}01`;
for (const b of ics.split("BEGIN:VEVENT").slice(1)) {
  const until = b.match(/UNTIL=(\d{8})/);
  assert(!until || until[1] <= limit,
    `RRULE runs past the horizon: UNTIL=${until?.[1]} > ${limit}`);
}

const COMBOS = [
  {}, { i: ["concerts"] }, { i: ["concerts", "arts"] },
  { i: ["sports"], a: ["adult"] }, { i: ["sports"], a: ["kids"] },
  { a: ["senior"] }, { i: ["swim"], a: ["senior"] },
  { i: ["events"], a: ["adult"] },
  { i: ["arts", "learn", "adaptive"], a: ["adult", "senior"] },
  { k: ["oneoff"] }, { k: ["course"] }, { a: ["adult"], k: ["oneoff"] },
  { i: ["sports"], a: ["adult"], k: ["oneoff"] },
  { t: ["afterwork"] }, { a: ["adult"], t: ["afterwork"] },
  { a: ["adult"], k: ["oneoff"], t: ["afterwork"] },
  { m: [months[0]] }, { m: months.slice(0, 2) },
  { i: ["sports"], a: ["adult"], k: ["oneoff"], t: ["afterwork"], m: [months[0]] },
];
// Digests aren't tag-matched, so compare event counts only.
const pageBlocks = blocks.filter(c => c.length && !c.includes("digest"));
for (const combo of COMBOS) {
  const viaWorker = countEvents(filter(ics, sel(combo)));
  const asArrays = Object.fromEntries(
    ["i", "a", "k", "t", "m"].map(ax => [ax, combo[ax] ?? []]));
  const viaPage = pageBlocks.filter(c => matches(c, asArrays)).length;
  assert.equal(viaWorker, viaPage,
    `parity broken for ${JSON.stringify(combo)}: ${viaWorker} vs ${viaPage}`);
}

// afterwork must never contain a weekday-daytime event
for (const b of eventBlocks(filter(ics, sel({ t: ["afterwork"] })))) {
  assert(/CATEGORIES:[^\r\n]*afterwork/.test(b), "non-afterwork event leaked");
}

// --- digest survives filtering, rebuilt to match ---
const digestsIn = s => s.split("BEGIN:VEVENT").slice(1)
  .filter(b => /CATEGORIES:[^\r\n]*digest/.test(b));

// internal plumbing must never reach a subscriber
for (const q of [{}, { i: ["concerts"] }, { a: ["adult"], k: ["oneoff"] }]) {
  const f = filter(ics, sel(q));
  for (const tag of ["X-ITEM:", "X-SPAN:", "X-LABEL:"]) {
    assert(!f.includes(tag), `${tag} leaked with ${JSON.stringify(q)}`);
  }
}

const unfilteredDigests = digestsIn(filter(ics, sel({})));
assert(unfilteredDigests.length > 0, "no digests in the unfiltered feed");

// a filtered feed still gets digests, and their counts match their body lines
const narrowed = filter(ics, sel({ a: ["adult"], k: ["oneoff"] }));
const nd = digestsIn(narrowed);
assert(nd.length > 0, "digest vanished from the filtered feed");
assert(nd.length <= unfilteredDigests.length, "filtering invented digests");
for (const b of nd) {
  const flat = b.replace(/\r\n /g, "");
  const claimed = Number(flat.match(/SUMMARY:Troy: (\d+) event/)[1]);
  const desc = flat.match(/DESCRIPTION:([^\r\n]*)/)[1];
  const listed = desc.split("\\n").filter(x => / - /.test(x)).length;
  assert.equal(claimed, listed,
    `digest says ${claimed} events but lists ${listed}`);
  assert(claimed > 0, "empty digest emitted");
}

// every event named in a filtered digest is actually in that feed
for (const b of nd) {
  const flat = b.replace(/\r\n /g, "");
  const desc = flat.match(/DESCRIPTION:([^\r\n]*)/)[1];
  for (const l of desc.split("\\n").filter(x => / - /.test(x))) {
    const title = l.split(" - ").slice(1).join(" - ").split(" @ ")[0];
    assert(narrowed.includes(title.slice(0, 24)),
      `digest lists "${title}" but the feed doesn't contain it`);
  }
}

// a selection matching nothing yields no digest rather than an empty one
assert.equal(digestsIn(filter(ics, sel({ i: ["nonexistent"] }))).length, 0,
  "empty digest survived a filter that matched nothing");

// every event carries exactly one kind tag
for (const c of blocks) {
  if (c.includes("digest")) continue;
  assert.equal(c.filter(t => t === "oneoff" || t === "course").length, 1,
    `event with wrong number of kind tags: ${c}`);
}

// --- coverage: every tag in the feed must be reachable from the page ---
// Ticking every chip must never return fewer events than ticking none.
const AUDIENCE = ["adult", "senior", "kids", "allages"];
const chipsOf = name => {
  const m = page.match(new RegExp(`var ${name} = \\[([\\s\\S]*?)\\];`));
  assert(m, `could not find ${name} in index.html`);
  return [...m[1].matchAll(/\["([a-z0-9]+)",/g)].map(x => x[1]);
};
const interestChips = chipsOf("INTERESTS");
const audienceChips = chipsOf("AUDIENCE");
const kindChips = chipsOf("KINDS");
const timeChips = chipsOf("TIMES");
assert(interestChips.length && audienceChips.length && kindChips.length
  && timeChips.length, "could not read chips");

const feedTags = new Set(blocks.flat());
feedTags.delete("digest");    // never user-selectable
feedTags.delete("free");      // modifier, not an axis; no chip yet
feedTags.delete("allages");   // satisfies every audience, so needs no chip
months.forEach(m => feedTags.delete(m));   // month chips are built from data
const allChips = [...interestChips, ...audienceChips, ...kindChips, ...timeChips];
const unreachable = [...feedTags].filter(t => !allChips.includes(t));
assert.deepEqual(unreachable, [],
  `tags in the feed with no chip on the page: ${unreachable}`);

// no tag may appear on two axes
const axisChips = { i: interestChips, a: audienceChips, k: kindChips, t: timeChips };
for (const [x, y] of [["i", "a"], ["i", "k"], ["i", "t"], ["a", "k"], ["a", "t"], ["k", "t"]]) {
  const shared = axisChips[x].filter(t => axisChips[y].includes(t));
  assert.deepEqual(shared, [], `axes ${x} and ${y} share tags: ${shared}`);
}

// Ticking every chip on an axis must match ticking none of them. Digests are
// excluded because they are deliberately dropped from any filtered feed.
const countReal = s => s.split("BEGIN:VEVENT").slice(1)
  .filter(b => !/CATEGORIES:[^\r\n]*digest/.test(b)).length;
for (const [ax, chipList] of Object.entries({ i: interestChips, k: kindChips, m: months })) {
  for (const a of [[], ["kids"], ["adult"], ["senior"]]) {
    const none = countReal(filter(ics, sel({ a })));
    const every = countReal(filter(ics, sel({ a, [ax]: chipList })));
    assert.equal(every, none,
      `selecting every ${ax} changed the result for a=[${a}]: ${every} vs ${none}`);
  }
}

console.log(`worker ok — all:${all} concerts:${count(concerts)} ` +
            `senior:${count(senior)} both:${count(both)}`);
console.log(`parity ok — ${COMBOS.length} filter combos agree with index.html`);
console.log(`coverage ok — chips cover every feed tag; ` +
            `${months.length} months (${months[0]}..${months[months.length - 1]})`);
console.log(`afterwork — ${countReal(filter(ics, sel({ t: ["afterwork"] })))}` +
            ` of ${countReal(ics)} events`);
