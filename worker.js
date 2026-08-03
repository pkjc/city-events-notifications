// troyevents.pankaj.co — filters the prebuilt .ics by CATEGORIES.
// Deliberately does no date maths: make_ics.py already resolved timezones,
// DST, RRULE and year inference. This only keeps or drops whole VEVENT blocks.

const ORIGIN = "https://pkjc.github.io/city-events-notifications";
const CITIES = new Set(["troy"]);
// Interest tags and audience tags must stay disjoint — see tags_for() in
// make_ics.py, whose self-test enforces it.
const TAGS = new Set([
  "concerts", "events", "sports", "arts", "learn", "swim",   // interest
  "social", "adaptive", "preschool", "other", "free",
  "adult", "senior", "kids", "allages",                      // audience
  "oneoff", "course",                                        // kind
  "afterwork",                                               // time
]);
// Months are open-ended (m2026-08), so they are matched by shape, not listed.
const MONTH_RE = /^m\d{4}-\d{2}$/;
const MAX_TAGS = 24;
const AXES = ["i", "a", "k", "t", "m"];

// Cache successes, never failures. Without the per-status split a single bad
// build (or a Pages deploy that hasn't landed yet) gets its 404 cached at the
// edge and keeps serving "Feed unavailable" long after the origin recovers.
const CACHE = {
  cacheEverything: true,
  cacheTtlByStatus: { "200-299": 900, "300-399": 0, "400-499": 0, "500-599": 0 },
};

// One axis's rule. Kept identical to matches() in index.html — the parity test
// runs that function against this one.
function matchAxis(cats, axis, set) {
  if (!set || !set.size) return true;
  // "All Ages" satisfies any audience, or a parent filtering for kids would
  // lose every family event.
  if (axis === "a" && cats.includes("allages")) return true;
  return cats.some(c => set.has(c));
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const m = url.pathname.match(/^\/([a-z-]{1,32})\.ics$/);

    if (!m) return proxy(request, url);            // page, assets, everything else
    if (!CITIES.has(m[1])) return new Response("Unknown city", { status: 404 });
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("Method not allowed", { status: 405, headers: { Allow: "GET, HEAD" } });
    }

    // ?i=arts,sports&a=adult — two axes. Unknown tags are ignored rather than
    // 400ing, so a stale subscription keeps working after a vocabulary change.
    // Five axes: interest, audience, kind, time, month. Within an axis the
    // selected tags OR together; the axes AND with each other.
    const sel = {};
    for (const axis of AXES) sel[axis] = tagset(url.searchParams.get(axis));

    const upstream = await fetch(`${ORIGIN}/${m[1]}.ics`, { cf: CACHE });
    if (!upstream.ok) {
      return new Response(
        `Feed unavailable: upstream ${upstream.status} for ${ORIGIN}/${m[1]}.ics`,
        { status: 502 });
    }

    // Always filter, even with no selection: the pass also strips the internal
    // X-ITEM/X-SPAN/X-LABEL lines that the digest rebuild needs.
    const body = filter(await upstream.text(), sel);

    return new Response(body, {
      headers: {
        "content-type": "text/calendar; charset=utf-8",
        "content-disposition": `inline; filename="${m[1]}.ics"`,
        "cache-control": "public, max-age=900",
      },
    });
  },
};

function proxy(request, url) {
  const target = ORIGIN + (url.pathname === "/" ? "/index.html" : url.pathname);
  return fetch(target, { cf: CACHE });
}

const tagset = raw => new Set((raw || "").toLowerCase().split(",")
  .map(s => s.trim()).filter(t => TAGS.has(t) || MONTH_RE.test(t))
  .slice(0, MAX_TAGS));

// Keep VEVENT blocks matching every axis. Everything outside a VEVENT
// (calendar headers, VTIMEZONE if one is ever added) passes through untouched.
function filter(ics, sel) {
  const lines = unfold(ics);
  const out = [];
  let block = null;

  for (const line of lines) {
    if (line === "BEGIN:VEVENT") { block = [line]; continue; }
    if (block) {
      block.push(line);
      if (line === "END:VEVENT") {
        const cats = block
          .find(l => l.startsWith("CATEGORIES:"))
          ?.slice(11).split(",") ?? [];
        if (cats.includes("digest")) {
          // The digest's body lists specific events, so it has to be rebuilt
          // from the ones that survived the filter or it would advertise
          // events the subscriber's calendar doesn't contain.
          const rebuilt = rebuildDigest(block, sel);
          if (rebuilt) out.push(...rebuilt);
        } else if (AXES.every(axis => matchAxis(cats, axis, sel[axis]))) {
          out.push(...block);
        }
        block = null;
      }
      continue;
    }
    out.push(line);
  }
  return out.map(fold).join("\r\n") + "\r\n";
}

// Rewrite a digest block for this selection. Every candidate arrives as an
// X-ITEM line carrying its tags and its already-formatted local display text,
// so no recurrence expansion or timezone conversion happens here. Returns null
// when nothing survives — an empty digest is worse than none.
function rebuildDigest(block, sel) {
  const items = [];
  for (const line of block) {
    if (!line.startsWith("X-ITEM:")) continue;
    const rest = line.slice(7);
    const bar = rest.indexOf("|");
    if (bar < 0) continue;
    items.push({ tags: rest.slice(0, bar).split(","), text: rest.slice(bar + 1) });
  }
  // No X-ITEM lines means an older feed; leave the block untouched.
  if (!items.length) return block;

  const keep = items.filter(it =>
    AXES.every(axis => matchAxis(it.tags, axis, sel[axis])));
  if (!keep.length) return null;

  const span = block.find(l => l.startsWith("X-SPAN:"))?.slice(7) ?? "";
  const label = block.find(l => l.startsWith("X-LABEL:"))?.slice(8) ?? "";
  const n = keep.length;
  const plural = `${n} event${n === 1 ? "" : "s"}`;

  return block
    .filter(l => !l.startsWith("X-ITEM:") && !l.startsWith("X-SPAN:")
              && !l.startsWith("X-LABEL:"))
    .map(l => {
      if (l.startsWith("SUMMARY:")) return `SUMMARY:Troy: ${plural} ${label}`;
      if (l.startsWith("DESCRIPTION:") && l.includes("\\n")) {
        return `DESCRIPTION:${span}\\n\\n` + keep.map(k => k.text).join("\\n");
      }
      if (l.startsWith("DESCRIPTION:")) return `DESCRIPTION:${plural} in Troy ${label}`;
      return l;
    });
}

const unfold = ics => ics.replace(/\r\n[ \t]/g, "").split(/\r\n|\n/).filter(Boolean);

// RFC 5545 folds at 75 octets, so split on bytes rather than UTF-16 code units.
function fold(line) {
  const bytes = new TextEncoder().encode(line);
  if (bytes.length <= 75) return line;
  const dec = new TextDecoder();
  const parts = [dec.decode(bytes.slice(0, 74))];
  for (let i = 74; i < bytes.length; i += 73) {
    parts.push(" " + dec.decode(bytes.slice(i, i + 73)));
  }
  return parts.join("\r\n");
}
