#!/usr/bin/env python3
"""Troy MI rec catalog -> .ics feed. Stdlib only."""
import itertools, json, re, sys, urllib.request, urllib.parse, http.cookiejar
from datetime import datetime, date, timedelta
from zoneinfo import ZoneInfo

BASE = "https://recregistration.troymi.gov/MI/troy-mi/catalog"
TZ = ZoneInfo("America/Detroit")
TABS = []             # tab labels to pull; [] = all (deduped across tabs)

# --- build-time filtering ---
# Keep this PERMISSIVE. The feed is filtered per-subscriber at request time by
# tags, so anything dropped here can never be subscribed to by anyone. Only
# strip what is useless to everybody.
# ponytail: set MY_AGE/DENY_SECTIONS only if you drop the Worker and go
# back to serving one static .ics for yourself.
MY_AGE = None         # None = no age filter; tags carry audience instead
SKIP_DEAD = True      # drop full / registration-closed sessions
DENY_SECTIONS = set()
DENY_WORDS = []       # matched against title, lowercase
ALLOW_WORDS = []      # if non-empty, title MUST match one of these

# --- filter vocabulary ---
# Source-agnostic tags. Every adapter (Rec1, Eventbrite, an .ics import) maps its
# own vocabulary into these, so the Worker and the page never learn source jargon.
SECTION_TAGS = {
    "Concerts":             "concerts",
    "Drop In Events":       "events",
    "Registered Events":    "events",
    "Sports":               "sports",
    "Leagues":              "sports",
    "Sports Camps":         "sports",
    "Arts & Crafts":        "arts",
    "Dance":                "arts",
    "Education":            "learn",
    "Indoor Swim Lessons":  "swim",
    "Outdoor Swim Lessons": "swim",
    "Outdoor Pool":         "swim",
    "Senior Programs":      "social",   # trips, bingo, movies, computer help
    "Adaptive Programs":    "adaptive",
    "Rainbow Preschool":    "preschool",
}
OTHER = "other"   # fallback so a session is never interest-less, and so a
                  # section the city adds later stays reachable from the page

# Audience is a separate axis (ANDed at request time). It must stay disjoint
# from the interest tags above: a tag on both axes belongs to a chip on one of
# them only, so events carrying just that tag become unreachable from the other.
AUDIENCE_TAGS = {"adult", "senior", "kids", "allages"}

# Third axis, also ANDed: a multi-week course becomes one repeating entry but
# still lands on the calendar every week it runs. Most of the clutter is here.
KIND_TAGS = {"oneoff", "course"}

# Fourth axis: "afterwork" means a working person could actually attend —
# starts at or after 5pm on any day, or runs only at weekends.
TIME_TAGS = {"afterwork"}
EVENING_HOUR = 17

# Fifth axis: months, as m2026-08. Emitted per month the session has dates in,
# so the page's month chips are generated from data rather than a fixed list.
MONTH_RE = re.compile(r"^m\d{4}-\d{2}$")

# Nobody plans city recreation more than a couple of seasons out. Capping the
# feed here means the month chips can never exceed this either, and a recurring
# course that runs past the horizon gets its UNTIL clamped rather than dropped.
HORIZON_MONTHS = 6

# --- weekly digest event ---
DIGEST_ENABLED = True
DIGEST_DOW = 0            # 0=Mon 1=Tue ... 6=Sun  (Python weekday())
DIGEST_TIME = (12, 0)     # local time -> Monday noon
# Troy's catalog is overwhelmingly weekday-evening, so a Fri..Sun window left
# most Mondays with nothing to send. Tue..Sun covers the week ahead without
# listing things happening the same morning the digest arrives.
DIGEST_WINDOW = (1, 6)    # days after digest day to cover: Tue..Sun
DIGEST_LABEL = "this week"      # must describe DIGEST_WINDOW
DIGEST_WEEKS = 8          # how many upcoming digests to emit per build

_op = urllib.request.build_opener(
    urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def post(path, **data):
    body = urllib.parse.urlencode(data).encode() if data else b""
    # ponytail: Cloudflare 403s the default Python-urllib UA
    req = urllib.request.Request(f"{BASE}/{path}", data=body, headers={
        "X-Requested-With": "XMLHttpRequest",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    })
    return json.load(_op.open(req, timeout=30))


# --- date parsing -----------------------------------------------------------
# Two observed formats in features.dates:
#   "11/17/26"        single date, year present
#   "11/02-11/16"     multi-session range, year MISSING
DOW = {"Sun": "SU", "Mon": "MO", "Tue": "TU", "Wed": "WE",
       "Thu": "TH", "Fri": "FR", "Sat": "SA"}
DOW_NUM = {"Mon": 0, "Tue": 1, "Wed": 2, "Thu": 3,
           "Fri": 4, "Sat": 5, "Sun": 6}


def guess_year(month, day, today):
    """Range dates carry no year. Pick the occurrence in the next 12 months.
    ponytail: naive but right for a rolling catalog; pass an explicit year
    if the city ever publishes >1yr ahead."""
    for y in (today.year, today.year + 1):
        try:
            d = date(y, month, day)
        except ValueError:
            continue
        if d >= today - timedelta(days=60):
            return d
    return date(today.year, month, day)


def parse_dates(s, today):
    """-> (start_date, end_date). end==start for single-day."""
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{2})", s)
    if m:
        mo, d, y = map(int, m.groups())
        return date(2000 + y, mo, d), date(2000 + y, mo, d)
    m = re.fullmatch(r"(\d{2})/(\d{2})-(\d{2})/(\d{2})", s)
    if m:
        m1, d1, m2, d2 = map(int, m.groups())
        a = guess_year(m1, d1, today)
        b = guess_year(m2, d2, today)
        if b < a:
            b = date(b.year + 1, b.month, b.day)
        return a, b
    raise ValueError(f"unparsed dates: {s!r}")


def parse_time(s):
    """'7pm' | '10:30am' | '1:10pm' -> (hour, minute)"""
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*([ap])m", s.strip().lower())
    if not m:
        raise ValueError(f"unparsed time: {s!r}")
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ap == "p" and h != 12:
        h += 12
    if ap == "a" and h == 12:
        h = 0
    return h, mi


def parse_times(s):
    a, _, b = s.partition("-")
    return parse_time(a), parse_time(b)


# --- filtering --------------------------------------------------------------
def age_ok(s, my_age):
    """ageGender is free text: 'All Ages', '18/up', '6-12', '6m-3',
    'Pre-K4 Grade - 2nd Grade', '5th Grade - 8th Grade, Male'.
    ponytail: fails OPEN on anything unrecognized - better a stray event than
    a silently dropped one."""
    if my_age is None or not s:
        return True
    s = s.strip().lower()
    if s.startswith("all age"):
        return True
    if "grade" in s or re.search(r"\d+\s*m\b", s):   # grade ranges, infants
        return False
    m = re.match(r"(\d+)\s*/\s*up", s)
    if m:
        return my_age >= int(m.group(1))
    m = re.match(r"(\d+)\s*-\s*(\d+)", s)
    if m:
        return int(m.group(1)) <= my_age <= int(m.group(2))
    return True


def tags_for(it, today=None):
    """Every filter tag for one session, across all five axes.
    ponytail: audience derives from the same free-text ageGender that age_ok
    reads - one messy parser, not two."""
    f = {x["name"]: x["value"] for x in it.get("features", [])}
    tags = [SECTION_TAGS.get(it["_section"], OTHER)]
    age = (f.get("ageGender") or "").strip().lower()
    if age.startswith("all age"):
        tags.append("allages")
    elif "grade" in age or re.search(r"\d+\s*m\b", age):
        tags.append("kids")
    else:
        m = re.match(r"(\d+)\s*/\s*up", age) or re.match(r"(\d+)\s*-\s*(\d+)", age)
        if m:
            lo = int(m.group(1))
            hi = int(m.group(2)) if m.lastindex == 2 else 200
            if hi < 18:
                tags.append("kids")
            elif lo >= 50:
                tags.append("senior")
            else:
                tags.append("adult")
    if it.get("price") == 0:
        tags.append("free")
    tags.append("course" if re.fullmatch(r"\d{2}/\d{2}-\d{2}/\d{2}",
                                         f.get("dates", "")) else "oneoff")

    # Time and month tags need the real dates, so they are skipped when the
    # session's dates don't parse — that session is dropped downstream anyway.
    today = today or date.today()
    try:
        days = occurrences(it, today)
        hour = parse_times(f["times"])[0][0]
    except (ValueError, KeyError):
        return sorted(set(tags))

    # A course running Mon 10am and Sat 10am is NOT afterwork: it is one
    # recurring calendar entry, so promising "evenings and weekends only"
    # would be broken by its weekday dates.
    if hour >= EVENING_HOUR or all(d.weekday() >= 5 for d, _ in days):
        tags.append("afterwork")

    end = horizon_end(today)
    tags += sorted({f"m{d:%Y-%m}" for d, _ in days if today <= d <= end})
    return sorted(set(tags))


def wanted(it):
    f = {x["name"]: x["value"] for x in it.get("features", [])}
    title = it["text"].lower()
    if SKIP_DEAD and (it.get("sessionFull") or it.get("registrationOver")):
        return False
    # registrationType 3 is a season pass / membership. Its "dates" are a
    # validity window and its "times" are facility opening hours, so expanding
    # it produced 16 weekly entries per pass for something that isn't an event.
    if it.get("registrationType") == "3":
        return False
    if it["_section"] in DENY_SECTIONS:
        return False
    if any(w in title for w in DENY_WORDS):
        return False
    if ALLOW_WORDS and not any(w in title for w in ALLOW_WORDS):
        return False
    return age_ok(f.get("ageGender"), MY_AGE)


# --- fetch ------------------------------------------------------------------
def fetch_sessions():
    key = post("createCart")["checkoutData"]["key"]
    tabs = post(f"getTabs/{key}")["tabs"]
    seen = set()   # sessions repeat across tabs ("All Activities" holds everything)
    for tab in tabs:
        if TABS and tab["label"] not in TABS:
            continue
        page = post(f"getItems/{key}/{tab['id']}", page=1)
        for section in page["sections"]:
            for group in section["groups"]:
                if group["type"] != "activity":
                    continue
                items = post(f"getActivitySessions/{key}/{tab['id']}/{group['id']}",
                             page=1)["items"]
                for it in items:
                    if it["id"] in seen:
                        continue
                    seen.add(it["id"])
                    it["_group"] = group["name"]
                    it["_section"] = section["name"]
                    yield it


# --- ics --------------------------------------------------------------------
def esc(s):
    return re.sub(r"([,;\\])", r"\\\1", (s or "").replace("\n", "\\n"))


def utc(d, hm, plus_min=0):
    dt = datetime(d.year, d.month, d.day, hm[0], hm[1], tzinfo=TZ)
    return ((dt + timedelta(minutes=plus_min))
            .astimezone(ZoneInfo("UTC")).strftime("%Y%m%dT%H%M%SZ"))


def to_vevent(it, today):
    f = {x["name"]: x["value"] for x in it.get("features", [])}
    start_d, end_d = parse_dates(f["dates"], today)
    t0, t1 = parse_times(f["times"])
    lines = [
        "BEGIN:VEVENT",
        f"UID:{it['id']}@troymi.gov",
        f"DTSTAMP:{datetime.now(ZoneInfo('UTC')).strftime('%Y%m%dT%H%M%SZ')}",
        f"DTSTART:{utc(start_d, t0)}",
        f"DTEND:{utc(start_d, t1)}",
        f"SUMMARY:{esc(it['text'])}",
        f"CATEGORIES:{','.join(tags_for(it, today))}",
        f"LOCATION:{esc(f.get('location'))}",
        f"URL:{BASE}",
        f"DESCRIPTION:{esc(it['_section'] + ' / ' + it['_group'])}"
        f"\\nAges {f.get('ageGender', '?')}\\nEnrolled {f.get('enrollment', '?')}"
        f"\\n{it['basicInfo'][0] if it['basicInfo'] else ''}",
    ]
    if end_d > start_d:  # recurring course: weekly on listed days until end
        days = ",".join(DOW[d.strip()] for d in f["days"].split(",")
                        if d.strip() in DOW)
        # Clamp to the horizon so a year-long course doesn't smuggle in dates
        # past the last month the page offers.
        until = utc(min(end_d, horizon_end(today)), (23, 59))
        lines.append(f"RRULE:FREQ=WEEKLY;BYDAY={days};UNTIL={until}")
    lines += ["BEGIN:VALARM", "TRIGGER:-P2D", "ACTION:DISPLAY",
              f"DESCRIPTION:{esc(it['text'])} in 2 days", "END:VALARM",
              "END:VEVENT"]
    return lines


def occurrences(it, today):
    """Every real calendar date this session lands on.
    RRULE keeps the feed compact; the digest needs the dates expanded."""
    f = {x["name"]: x["value"] for x in it.get("features", [])}
    start_d, end_d = parse_dates(f["dates"], today)
    t0, _ = parse_times(f["times"])
    if end_d <= start_d:
        return [(start_d, t0)]
    wds = {DOW_NUM[d.strip()] for d in f["days"].split(",")
           if d.strip() in DOW_NUM} or {start_d.weekday()}
    out, d = [], start_d
    while d <= end_d:
        if d.weekday() in wds:
            out.append((d, t0))
        d += timedelta(days=1)
    return out


def horizon_end(today):
    """Last day of the HORIZON_MONTHS-th month, counting the current one."""
    m = today.month - 1 + HORIZON_MONTHS
    y, m = today.year + m // 12, m % 12 + 1
    return date(y, m, 1) - timedelta(days=1)


def in_window(it, today):
    """Occurrences from today up to the horizon. The single place that decides
    what counts as upcoming - feed, counts and month tags all read it."""
    end = horizon_end(today)
    return [(d, t) for d, t in occurrences(it, today) if today <= d <= end]


def fmt_hm(hm):
    h, mi = hm
    ap = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12}:{mi:02d}{ap}" if mi else f"{h12}{ap}"


def line_for(d, t, title, loc):
    """One digest line. '|' is the X-ITEM field separator, so it must not
    survive into the text."""
    txt = f"{d.strftime('%a')} {fmt_hm(t)} - {esc(title)}"
    if loc:
        txt += f" @ {esc(loc)}"
    return txt.replace("|", "/")


def digest_vevents(sessions, today):
    """One all-in-one reminder per upcoming DIGEST_DOW, covering DIGEST_WINDOW."""
    occ = []
    for it in sessions:
        f = {x["name"]: x["value"] for x in it.get("features", [])}
        try:
            tags = tags_for(it, today)
            for d, t in occurrences(it, today):
                occ.append((d, t, it["text"], f.get("location", ""), tags))
        except (ValueError, KeyError):
            continue  # already reported by the VEVENT pass

    out = []
    day = today + timedelta((DIGEST_DOW - today.weekday()) % 7)
    for _ in range(DIGEST_WEEKS):
        lo = day + timedelta(DIGEST_WINDOW[0])
        hi = day + timedelta(DIGEST_WINDOW[1])
        hits = sorted(o for o in occ if lo <= o[0] <= hi)
        if hits:
            lines = [line_for(d, t, title, loc) for d, t, title, loc, _ in hits]
            span = f"{lo.strftime('%b %-d')}-{hi.strftime('%-d')}"
            out += [
                "BEGIN:VEVENT",
                f"UID:digest-{day:%Y%m%d}@troymi.gov",
                f"DTSTAMP:{datetime.now(ZoneInfo('UTC')).strftime('%Y%m%dT%H%M%SZ')}",
                f"DTSTART:{utc(day, DIGEST_TIME)}",
                f"DTEND:{utc(day, DIGEST_TIME, 15)}",
                f"SUMMARY:Troy: {len(hits)} event{'s' * (len(hits) != 1)} {DIGEST_LABEL}",
                "CATEGORIES:digest",
                f"URL:{BASE}",
                f"DESCRIPTION:{span}\\n\\n" + "\\n".join(lines),
                # The Worker rebuilds this digest for filtered feeds by
                # re-selecting these items, so it never needs to expand
                # recurrences or convert timezones. Stripped before sending.
                f"X-SPAN:{span}",
                f"X-LABEL:{DIGEST_LABEL}",
            ]
            out += [f"X-ITEM:{','.join(tags)}|{line}"
                    for (_, _, _, _, tags), line in zip(hits, lines)]
            out += [
                "BEGIN:VALARM", "TRIGGER:PT0S", "ACTION:DISPLAY",
                f"DESCRIPTION:{len(hits)} event{'s' * (len(hits) != 1)} in Troy {DIGEST_LABEL}",
                "END:VALARM", "END:VEVENT",
            ]
        day += timedelta(7)
    return out


def fold(line):
    """RFC 5545: octet-fold at 75."""
    b = line.encode()
    out = [b[:74].decode(errors="ignore")]
    b = b[74:]
    while b:
        out.append(" " + b[:73].decode(errors="ignore"))
        b = b[73:]
    return "\r\n".join(out)


def build(today=None):
    today = today or date.today()
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//troy-events//EN",
           "CALSCALE:GREGORIAN", "X-WR-CALNAME:Troy MI Rec",
           "X-PUBLISHED-TTL:PT12H"]
    skipped = 0
    sessions = [it for it in fetch_sessions() if wanted(it)]
    for it in sessions:
        try:
            # Sessions outside the window carry no month tag, so they would
            # vanish the moment any month was picked - and past ones are just
            # noise in a calendar. meta.json uses the same window.
            if not in_window(it, today):
                continue
            out += to_vevent(it, today)
        except (ValueError, KeyError) as e:
            print(f"skip {it.get('id')}: {e}", file=sys.stderr)
            skipped += 1
    if DIGEST_ENABLED:
        out += digest_vevents(sessions, today)
    out.append("END:VCALENDAR")
    if skipped:
        print(f"{skipped} sessions skipped", file=sys.stderr)
    return "\r\n".join(fold(l) for l in out) + "\r\n"


UPCOMING = 60         # occurrences shipped to the page for its live preview


def meta(today=None):
    """Everything the static page needs, in one file: tag sets with occurrence
    counts (for the live total) and the next few occurrences (for the board).
    Union counts need the sets, not just totals - an event carries several tags
    and would otherwise be counted twice."""
    today = today or date.today()
    out, total, soon = [], 0, []
    for it in fetch_sessions():
        if not wanted(it):
            continue
        f = {x["name"]: x["value"] for x in it.get("features", [])}
        tags = tags_for(it, today)
        try:
            days = in_window(it, today)
        except (ValueError, KeyError):
            continue
        if not days:
            continue
        out.append({"t": tags, "n": len(days)})
        total += len(days)
        for d, t in days:
            soon.append({"d": d.isoformat(), "t": fmt_hm(t), "s": it["text"],
                         "l": f.get("location", ""), "p": it.get("price"),
                         "g": tags})
    soon.sort(key=lambda e: (e["d"], parse_time(e["t"])))
    return {"built": datetime.now(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "total": total, "events": out, "upcoming": soon[:UPCOMING]}


def selftest():
    t = date(2026, 8, 2)
    assert parse_dates("11/17/26", t) == (date(2026, 11, 17), date(2026, 11, 17))
    assert parse_dates("11/02-11/16", t) == (date(2026, 11, 2), date(2026, 11, 16))
    assert parse_dates("01/05-01/26", t) == (date(2027, 1, 5), date(2027, 1, 26))
    assert parse_time("7pm") == (19, 0)
    assert parse_time("10:30am") == (10, 30)
    assert parse_time("12am") == (0, 0) and parse_time("12pm") == (12, 0)
    assert parse_times("1:10pm-4pm") == ((13, 10), (16, 0))
    assert utc(date(2026, 11, 17), (19, 0)) == "20261118T000000Z"   # EST
    assert utc(date(2026, 7, 23), (19, 0)) == "20260723T230000Z"    # EDT
    assert esc("a,b;c") == "a\\,b\\;c"
    assert age_ok("All Ages", 40) and age_ok("18/up", 40)
    assert not age_ok("50/up", 40) and age_ok("50/up", 55)
    assert age_ok("6-12", 8) and not age_ok("6-12", 40)
    assert not age_ok("6m-3", 40) and not age_ok("Pre-K4 Grade - 2nd Grade", 40)
    assert age_ok("weird text", 40) and age_ok("50/up", None)  # fail open

    def sess(dates, days, times="7pm-8pm", text="X", age="18/up",
             section="Concerts", price=5):
        return {"text": text, "_section": section, "price": price, "features": [
            {"name": "dates", "value": dates}, {"name": "days", "value": days},
            {"name": "times", "value": times}, {"name": "location", "value": "L"},
            {"name": "ageGender", "value": age}]}

    base = lambda s: sorted(set(tags_for(s, t)) - {"afterwork"}
                            - {x for x in tags_for(s, t) if MONTH_RE.match(x)})
    assert base(sess("11/17/26", "Tue")) == ["adult", "concerts", "oneoff"]
    assert base(sess("11/02-11/16", "Mon")) == ["adult", "concerts", "course"]
    assert base(sess("11/17/26", "Tue", age="50/up",
                     section="Senior Programs")) == ["oneoff", "senior", "social"]
    assert base(sess("11/17/26", "Tue", age="6-12",
                     section="Sports")) == ["kids", "oneoff", "sports"]
    assert "free" in tags_for(sess("11/17/26", "Tue", price=0), t)
    assert "allages" in tags_for(sess("11/17/26", "Tue", age="All Ages"), t)

    # afterwork: 7pm any day, or weekend-only at any hour
    assert "afterwork" in tags_for(sess("11/17/26", "Tue", times="7pm-8pm"), t)
    assert "afterwork" not in tags_for(sess("11/17/26", "Tue", times="10am-11am"), t)
    assert "afterwork" in tags_for(sess("11/21/26", "Sat", times="10am-11am"), t)
    # a course with both a weekday-daytime and a weekend date is not afterwork
    assert "afterwork" not in tags_for(
        sess("11/02-11/21", "Mon,Sat", times="10am-11am"), t)
    assert "afterwork" in tags_for(
        sess("11/02-11/21", "Mon,Sat", times="6pm-7pm"), t)

    # month tags cover every month the session runs in, within the horizon
    months = lambda s: [x for x in tags_for(s, t) if MONTH_RE.match(x)]
    assert months(sess("11/17/26", "Tue")) == ["m2026-11"]
    assert months(sess("11/02-12/14", "Mon")) == ["m2026-11", "m2026-12"]

    # horizon: 6 months from Aug 2026 is Aug..Jan, ending 31 Jan 2027
    assert horizon_end(date(2026, 8, 3)) == date(2027, 1, 31)
    assert horizon_end(date(2026, 12, 1)) == date(2027, 5, 31)   # year wrap
    assert horizon_end(date(2026, 7, 31)) == date(2026, 12, 31)
    assert months(sess("07/15/27", "Thu")) == []          # beyond the horizon
    assert not in_window(sess("07/15/27", "Thu"), t)
    # a course running past the horizon keeps only its in-window months
    assert months(sess("11/02-07/26", "Mon")) == [
        "m2026-11", "m2026-12", "m2027-01"]

    # The two axes must not share a tag. A tag on both gets a chip on one axis
    # only, so events carrying just that tag are unreachable from the other -
    # which is how "all interests + kids" once returned FEWER events than
    # "kids" alone.
    interest = set(SECTION_TAGS.values()) | {OTHER}
    axes = [interest, AUDIENCE_TAGS, KIND_TAGS, TIME_TAGS]
    for a, b in itertools.combinations(axes, 2):
        assert not a & b, f"filter axes share a tag: {a & b}"
    assert not any(MONTH_RE.match(x) for a in axes for x in a), \
        "a fixed tag looks like a month tag"

    # Every session lands on the interest axis, including unmapped sections.
    for section in list(SECTION_TAGS) + ["Something The City Added In 2027"]:
        got = set(tags_for(sess("11/17/26", "Tue", section=section), t))
        assert got - AUDIENCE_TAGS - KIND_TAGS - TIME_TAGS - {"free"} - {
            x for x in got if MONTH_RE.match(x)}, f"{section} has no interest tag"
        assert len(got & KIND_TAGS) == 1, f"{section} needs exactly one kind tag"

    assert occurrences(sess("11/17/26", "Tue"), t) == [(date(2026, 11, 17), (19, 0))]
    # 11/02-11/16 Mondays -> exactly 3
    o = occurrences(sess("11/02-11/16", "Mon"), t)
    assert [d for d, _ in o] == [date(2026, 11, 2), date(2026, 11, 9),
                                 date(2026, 11, 16)]
    assert len(occurrences(sess("11/02-11/16", "Mon,Wed"), t)) == 5
    assert fmt_hm((19, 0)) == "7pm" and fmt_hm((10, 30)) == "10:30am"
    assert utc(date(2026, 11, 16), (12, 0), 15) == "20261116T171500Z"
    assert utc(date(2026, 11, 16), (12, 50), 15) == "20261116T180500Z"  # no overflow

    # digest: the window is measured from the digest day, not from today
    day = t + timedelta((DIGEST_DOW - t.weekday()) % 7)
    assert day == date(2026, 8, 3) and day.weekday() == DIGEST_DOW
    lo, hi = day + timedelta(DIGEST_WINDOW[0]), day + timedelta(DIGEST_WINDOW[1])
    inside = sess(f"{lo:%m/%d/%y}", lo.strftime("%a"), text="Near")
    outside = sess(f"{hi + timedelta(1):%m/%d/%y}",
                   (hi + timedelta(1)).strftime("%a"), text="Later")
    first = "\r\n".join(digest_vevents([inside, outside], t)).split("BEGIN:VEVENT")[1]
    assert "UID:digest-20260803@troymi.gov" in first
    assert "Near" in first and "Later" not in first, "digest window leaked"
    assert f"Troy: 1 event {DIGEST_LABEL}" in first
    assert f"DTSTART:{utc(date(2026, 8, 3), (12, 0))}" in first
    # the Worker needs tags + display text on every candidate
    assert re.search(r"X-ITEM:[a-z,0-9-]+\|\w{3} \S+ - Near", first), \
        "digest item missing tags or display text"
    assert "X-SPAN:" in first and f"X-LABEL:{DIGEST_LABEL}" in first
    # a week with nothing in it emits no digest at all
    assert digest_vevents([sess("12/25/26", "Fri")], t) == []
    assert fold("X" * 100).count("\r\n ") == 1
    print("selftest ok")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    elif "--meta" in sys.argv:
        json.dump(meta(), sys.stdout, separators=(",", ":"))
    else:
        sys.stdout.write(build())
