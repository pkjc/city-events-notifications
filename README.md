# Troy events → your calendar

**https://troyevents.pankaj.co**

Troy, Michigan publishes its recreation catalog on a registration site nobody
checks twice a week. This turns it into a calendar feed you subscribe to once:
events land in the calendar app you already use, each one reminds you two days
ahead, and a Monday-noon digest summarises the week.

Pick filters on the page, tap **Add to calendar**, done. No app, no account.

## How it works

```
GitHub Actions (daily, 07:00 ET)
  make_ics.py  ->  fetch catalog JSON -> troy.ics + meta.json  ->  GitHub Pages

Cloudflare Worker  (troyevents.pankaj.co)
  /troy.ics?i=…&a=…   filter the prebuilt .ics by CATEGORIES, serve
  everything else      proxy to Pages
```

The split is deliberate. Fetching is ~40 sequential requests and the date
parsing is fiddly, so it runs in Actions where there are no limits and Python
has a timezone database. The Worker only ever keeps or drops whole `VEVENT`
blocks — **no date maths in JavaScript**, which is where DST bugs live.

## Filtering

Five axes. Within an axis the choices OR together; the axes AND with each other.

| Param | Axis | Values |
|---|---|---|
| `i` | interest | `concerts` `events` `sports` `arts` `learn` `swim` `social` `adaptive` `preschool` `other` |
| `a` | audience | `adult` `senior` `kids` |
| `k` | kind | `oneoff` `course` |
| `t` | time | `afterwork` |
| `m` | month | `m2026-08` … |

```
https://troyevents.pankaj.co/troy.ics?a=adult&k=oneoff&t=afterwork
```

Notes on semantics that aren't obvious:

- **`allages` events satisfy any audience filter**, or a parent picking `kids`
  would lose every family event.
- **`afterwork` is conservative.** A course running Mon 10am *and* Sat 10am is
  excluded: it's one recurring entry, so including it would put a Monday
  morning slot on a calendar that asked for evenings and weekends.
- **Unknown tags are ignored, not rejected**, so a subscription keeps working
  after the vocabulary changes.
- Interest and audience tags are kept **disjoint** and every session is
  guaranteed at least one interest tag. Without that, ticking every interest
  chip returned *fewer* events than ticking none.

## Files

| | |
|---|---|
| `make_ics.py` | fetch, parse, tag, build `troy.ics` + `meta.json`. Stdlib only |
| `worker.js` | filter by tag, rebuild the digest, proxy the page |
| `index.html` | filter UI, live counts, one-tap `webcal://` subscribe |
| `test_worker.mjs` | filter, parity and coverage tests |
| `.github/workflows/build.yml` | daily build → Pages |

## Developing

Needs Python 3.9+ (`zoneinfo`) and Node. No dependencies to install.

```bash
python3 make_ics.py --selftest        # date, timezone, tag and digest logic
python3 make_ics.py > troy.ics        # build the feed (hits the live catalog)
python3 make_ics.py --meta > meta.json
node test_worker.mjs troy.ics         # filter + parity + coverage
```

`test_worker.mjs` extracts `matches()` straight out of `index.html` and asserts
it agrees with the Worker's `filter()` across 19 filter combinations. The page
shows a count *before* you subscribe; if those two drift, the page lies.

To preview the site, serve `index.html` and `meta.json` from one directory —
the page fetches `meta.json` relatively.

## Configuration

Top of `make_ics.py`:

| | |
|---|---|
| `HORIZON_MONTHS = 6` | how far ahead the feed goes. Also caps the month chips |
| `DIGEST_DOW`, `DIGEST_TIME` | when the digest fires (Monday, noon local) |
| `DIGEST_WINDOW = (1, 6)` | days it covers: Tue–Sun. `DIGEST_LABEL` must match |
| `SECTION_TAGS` | catalog section → interest tag |
| `TABS`, `MY_AGE`, `DENY_*` | build-time filters. **Keep permissive** — anything dropped here can never be subscribed to by anyone, since filtering happens per-request |

A new interest tag needs three edits: `SECTION_TAGS` here, `TAGS` in
`worker.js`, `INTERESTS` in `index.html`. The coverage test fails if you miss
one.

## Deploying

```bash
npx wrangler deploy
```

Pages must be set to **Source: GitHub Actions** (not "deploy from a branch").
The custom domain needs `pankaj.co` on Cloudflare nameservers; without it,
comment out `routes` in `wrangler.toml` and update `HOST` in `index.html` to
the `workers.dev` URL.

Data changes need no deploy — Actions rebuilds and Pages serves it.

## Known limitations

- **Month filters don't clip courses.** Picking August on a course that runs
  August–November still brings its later dates: it's one `RRULE` entry, and
  trimming it means date maths in the Worker. Combine with `k=oneoff` for exact
  month scoping.
- **Changing filters means re-subscribing**, since the filter lives in the URL.
  Storing filter sets behind a stable token would fix this.
- **Some catalog titles are unhelpful** — one session is literally called
  `August 24`. Falling back to the group name would fix it generically.
- **Google Calendar** refreshes external feeds slowly and generally ignores
  their reminders. iOS Calendar honours both.

## Adding a source or a city

Sources are functions returning tagged sessions; adding one doesn't touch the
Worker or the page, as long as it maps its own vocabulary onto the shared tags.
A city is another entry in `CITIES` plus its own `.ics`. Troy runs Rec1 /
CivicPlus, used by many US municipalities, so other tenants may work with a URL
change — unverified.

Unofficial. Not affiliated with the City of Troy.
