"""Experience requirements in a job posting - rules only, no model.

One place for every stage that needs the years a job asks for: the filter
(filter_jobs.py), the agent's queue, the check on the agent's verdict and the
report (agent.py). Before this module the filter and the agent each had their
own year parser and they disagreed (the filter's could not read "five years",
"5 or more years" or "two (2) years" and counted "preferred" figures as required).

assess(description, title) returns a structured assessment:

    experience_status    ELIGIBLE | REJECTED | UNKNOWN
    mandatory_min_years  highest minimum the posting REQUIRES (None if none stated)
    mandatory_max_years  lowest stated upper bound of a required range / "up to N"
    preferred_min_years / preferred_max_years   the same for "preferred" figures
    domain_specific_experience   required / preferred years tied to a skill or field
    experience_evidence  every requirement found, each with its quote and position
    ignored_mentions     year figures that are not a requirement (company history, age, contract ...)
    reason, confidence

Rules (your table):
  * a job is REJECTED only when a MANDATORY minimum is REJECT_AT_YEARS (5) or more:
    "5+ years", "5-7 years", "minimum 5 years in financial services";
  * "3-5 years" -> minimum 3 -> eligible; "4 years" -> eligible;
  * preferred figures never reject ("2 years required, 5 preferred" -> eligible);
  * a mandatory figure for a skill or field ("minimum 5 years in financial services")
    also rejects: nobody has 5 years in a field with fewer than 5 years in total.
    It is labelled domain-specific so you can see the difference;
  * no figure at all -> ELIGIBLE when the description was read, UNKNOWN when there was
    no description (e.g. Workday's bot check) - kept, but flagged as not verified.

Positions (start, end) are character offsets in the normalised text (HTML removed,
spaces and dashes unified); quotes are taken from that same text.
"""
import bisect
import html
import re

VERSION = "exp-2"
REJECT_AT_YEARS = 5          # a mandatory minimum at or above this rejects the job
STRETCH_YEARS = 4            # still eligible; the agent marks an "apply" at 4 years as a stretch
MIN_DESC_CHARS = 300         # shorter descriptions are treated as missing
MAX_YEARS = 20               # bigger figures are company history, not a requirement

NUM_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
             "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
             "fourteen": 14, "fifteen": 15, "sixteen": 16, "eighteen": 18, "twenty": 20}
_WORDS = "|".join(sorted(NUM_WORDS, key=len, reverse=True))
# a number: digits (not the tail of a longer number or a version like 2.5.1) or a number word
# Digits may follow a letter: flattened text glues sentences ("to production10+ years").
NUM = r"((?<![\d,])(?<!\d\.)\d{1,3}(?:\.\d{1,2})?(?![\d.]\d)|\b(?:" + _WORDS + r")\b)"
NUM2 = NUM                   # the second number of a range
YR = r"(?:years?|yrs?|yr)\b"
MO = r"months?\b"
UNIT = r"(" + YR + r"|" + MO + r")"
DASH = r"(?:-|to|~)"

_F = re.I
PATTERNS = [   # (kind, regex). Earlier patterns win where matches overlap.
    ("range", re.compile(NUM + r"\s*(?:" + YR + r")?\s*\+?\s*" + DASH + r"\s*" + NUM2
                         + r"\s*(?:\+|plus|or\s+more|or\s+above)?\s*" + UNIT, _F)),          # "2-5 or more years" -> 2
    ("range", re.compile(r"\bbetween\s+" + NUM + r"\s*(?:" + YR + r")?\s*(?:and|-|to)\s*" + NUM2 + r"\s*" + UNIT, _F)),
    ("max",   re.compile(r"\b(?:not\s+more\s+than|no\s+more\s+than|up\s*to|upto|maximum\s+of|maximum|max\.?"
                         r"|(?<!\bno )(?<!\bnot )less\s+than|under|below)\s+" + NUM + r"\s*" + UNIT, _F)),
    ("min",   re.compile(r"(?:\b(?:a\s+)?minimum(?:\s+of)?|\bmin\.?|\bat\s*least|\batleast|\bno\s+less\s+than"
                         r"|\bnot\s+less\s+than|(?<!\bno )(?<!\bnot )\bmore\s+than|\bover|\bupwards\s+of"
                         r"|>=|≥|>)\s*(?:of\s+)?(?:about\s+)?" + NUM + r"\s*\+?\s*" + UNIT, _F)),
    ("plus",  re.compile(NUM + r"\s*(?:\+|plus|or\s+more|or\s+above|and\s+above|or\s+greater)\s*" + UNIT, _F)),
    ("plus",  re.compile(NUM + r"\s*" + UNIT + r"\s*(?:\+|or\s+more|and\s+above|or\s+above)", _F)),
    ("plain", re.compile(NUM + r"\s*" + UNIT, _F)),
]

# ----- words around a figure -------------------------------------------------
EXP_WORD = re.compile(r"experien|\bexp\b|\bexp\.|background|track\s+record|post[- ]qualification|work\s+history", re.I)
# "5 years in product management", "3 years as a BA", "4 years managing teams"
ROLE_AFTER = re.compile(r"^['’]?\s*(?:of\s+)?(?:in|as|working|managing|leading|building|designing|delivering"
                        r"|developing|handling|running|owning|driving|within)\b(?!\s+a\s+row)", re.I)
# not a requirement: company age, history, contract length, age of a person
HIST_BEFORE = re.compile(r"((?:for|in|after|with)\s+(?:just\s+|only\s+|a\s+little\s+)?(?:over|more\s+than|nearly|almost|about|under)"
                         r"|over\s+the\s+(?:past|last)"
                         r"|for\s+the\s+(?:past|last)|founded|history|since|legacy|been\s+around|established|celebrat"
                         r"|anniversary|heritage)[^.;]{0,40}$", re.I)
HIST_AFTER = re.compile(r"^[^.;]{0,40}?(of\s+(?:history|heritage|innovation|serving|trust|excellence"
                        r"|existence)|in\s+business(?=\s*[.,;!]|\s*$)|\bold\b|and\s+counting|\bago\b)", re.I)
NOT_REQ_AFTER = re.compile(r"^\s*(?:of\s+age|old\b|ago\b|warranty|contract|fixed[- ]term|tenure|lease|guarantee|bond"
                           r"|lock[- ]?in|program(?:me)?\b|plan\b|horizon|roadmap|journey|period\b|cycle|term\b"
                           r"|in\s+a\s+row|running|straight|consecutive)", re.I)
NOT_REQ_BEFORE = re.compile(r"(?:\bage[ds]?\b|\bage\s+(?:limit|of|between|below|above)|\bwithin|\bevery|\bnext"
                            r"|\bfirst|\blast|\bpast|\bin\s+the\s+(?:next|first|last|past)|\bduration\s+of"
                            r"|\bcontract\s+of|\bperiod\s+of|\bterm\s+of|\bvalid\s+for)\s*(?:the\s+)?$", re.I)
# mandatory and preferred wording
MAND_CUE = re.compile(r"\b(?:required|requires?|must|mandatory|essential|minimum|at\s*least|atleast|need(?:ed|s)?"
                      r"|necessary|no\s+less\s+than|not\s+less\s+than)\b", re.I)
PREF_BEFORE = re.compile(r"(?:\bpreferabl[ey]|\bideally|\bdesirabl[ey]|\boptionally|\bpreferred\s*[:-]|\bdesired\s*[:-]"
                         r"|\bnice[ -]to[ -]have\s*[:-]|\bgood[ -]to[ -]have\s*[:-]|\bbonus\s*[:-]|\bplus\s*[:-])"
                         r"\s*(?:[\w'-]+\s+){0,3}$", re.I)
PREF_AFTER = re.compile(r"\b(?:preferred|preferable|preferably|desirable|desired|nice[ -]to[ -]have|good[ -]to[ -]have"
                        r"|a\s+plus|an?\s+(?:added\s+)?(?:advantage|bonus)|advantageous|beneficial|optional|bonus"
                        r"|is\s+a\s+plus|will\s+be\s+(?:an\s+)?(?:advantage|plus))\b", re.I)
PREF_TRAIL = re.compile(r"^[\s,(\[-]*(?:is\s+|are\s+|would\s+be\s+|will\s+be\s+)?(?:preferred|preferable|desirable"
                        r"|optional|a\s+plus|an?\s+(?:added\s+)?advantage|nice[ -]to[ -]have|good[ -]to[ -]have)\s*(?:[)\].,;]|$)", re.I)
# section headings in flattened text. Only unambiguous "preferred" headings count:
# "Desired Profile" / "Desired Skills" in Indian postings usually ARE the requirements.
PREF_HEAD = re.compile(r"\b(?:Preferred|Desirable|Bonus|Additional\s+Preferred)\s+(?:Qualifications?|Skills?|Experience"
                       r"|Requirements?|Attributes|Criteria|Points?)\b|\b(?:Nice|Good)[ -]to[ -][Hh]aves?\b"
                       r"|\b(?:Preferred|Desirable|Bonus)\s*:|(?i:\bwhat\s+(?:would|could)\s+(?:make\s+you\s+stand\s+out"
                       r"|set\s+you\s+apart)|\beven\s+better\s+if|\bit\s+would\s+be\s+great\s+if|\bbonus\s+points)")
MAND_HEAD = re.compile(r"\b(?:Minimum|Basic|Required|Essential|Mandatory|Must[ -][Hh]ave)\s+(?:Qualifications?|Skills?"
                       r"|Experience|Requirements?|Criteria)\b|\bMust[ -][Hh]aves?\b"
                       r"|(?<!Preferred )(?<!Desirable )(?<!Additional )(?<!Bonus )\b(?:Requirements|Qualifications"
                       r"|Key\s+Requirements|Eligibility(?:\s+Criteria)?|Who\s+[Yy]ou\s+[Aa]re|What\s+[Yy]ou(?:'ll|\s+[Ww]ill)?\s+[Nn]eed"
                       r"|What\s+[Ww]e(?:'re|\s+[Aa]re)\s+[Ll]ooking\s+[Ff]or|What\s+[Yy]ou\s+[Bb]ring|Essential\s*:"
                       r"|What\s+experience\s+you\s+need|About\s+[Yy]ou|Your\s+[Pp]rofile|Job\s+[Rr]equirements)\b"
                       # "Education and Experience :", "Experience Required:", "Qualification:" start a new section too
                       r"|\b(?:Education|Experience|Qualifications?|Skills|Eligibility)(?:\s+(?:and|&)\s+(?:Experience"
                       r"|Education|Qualifications?|Skills))?\s*(?:[Rr]equired|[Nn]eeded)?\s*:")
PREF_HEAD_REACH = 800        # a "preferred" heading covers at most this many characters
GENERIC_FIELD = re.compile(r"^(?:a\s+|an\s+|the\s+)?(?:similar|relevant|related|comparable|equivalent|professional"
                           r"|industry|corporate|total|overall|full[- ]time|work|working|hands[- ]on|post[- ]qualification"
                           r"|progressive|proven|practical|prior|previous|recent|direct|demonstrated|applicable)"
                           r"(?:\s+(?:work|working|professional|industry|experience|role|field|capacity|position|area))*$", re.I)

SUB_BOUND = re.compile(r"(?<!\d)[.!?;](?!\d)|[,()\[\]]|\s-\s|\s:\s|:\s")
SENT_BOUND = re.compile(r"(?<!\d)[.!?;](?!\d)")


def normalise(text):
    """Plain text: HTML tags and entities removed (block tags and bullets become clause
    breaks), one kind of dash and quote, "two (2) years" -> "2 years", single spaces."""
    s = html.unescape(text or "")
    s = re.sub(r"<\s*/?\s*(?:br|p|li|ul|ol|div|h\d|tr|td|section)\b[^>]*>", " ; ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = s.replace("\xa0", " ").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"[‐‑‒–—―−]", "-", s)
    s = re.sub(r"\s*[•·▪●◦■►✓✔]\s*", " ; ", s)
    s = re.sub(r"\b(" + _WORDS + r")\s*\(\s*(\d{1,2})\s*\)", r"\2", s, flags=re.I)
    s = re.sub(r"(\d)\s*\(\s*\1\s*\)", r"\1", s)                 # "5 (5) years"
    s = re.sub(r"[ \t\r\n\f\v]+", " ", s).strip()
    return s


def _num(tok):
    t = tok.lower()
    v = float(NUM_WORDS[t]) if t in NUM_WORDS else float(t)
    return int(v) if v == int(v) else v


def _years(v, unit):
    if unit.lower().startswith("month"):
        v = round(v / 12, 1)
        v = int(v) if v == int(v) else v
    return v


class _Text:
    def __init__(self, s):
        self.s = s
        self.sub = [m.start() for m in SUB_BOUND.finditer(s)]
        self.sent = [m.start() for m in SENT_BOUND.finditer(s)]
        # "(Good to Have)" after one item marks that item only, not a section
        pref = [m for m in PREF_HEAD.finditer(s)
                if not re.search(r"\(\s*$", s[max(0, m.start() - 3):m.start()]) and not s[m.end():m.end() + 2].lstrip().startswith(")")]
        self.heads = sorted([(m.start(), m.end(), "preferred") for m in pref]
                            + [(m.start(), m.end(), "mandatory") for m in MAND_HEAD.finditer(s)])
        self.head_starts = [h[0] for h in self.heads]

    @staticmethod
    def _around(bounds, s, e, n):
        i = bisect.bisect_left(bounds, s)
        a = bounds[i - 1] + 1 if i > 0 else 0
        j = bisect.bisect_left(bounds, e)
        b = bounds[j] if j < len(bounds) else n
        return a, b

    def subclause(self, s, e):
        return self._around(self.sub, s, e, len(self.s))

    def sentence(self, s, e):
        return self._around(self.sent, s, e, len(self.s))

    def heading(self, s):
        """(type, heading text) of the last heading before position s, if still in reach."""
        last = None
        for hs, he, kind in self.heads:
            if hs >= s:
                break
            last = (hs, he, kind)
        if not last:
            return None, ""
        hs, he, kind = last
        if kind == "preferred" and s - he > PREF_HEAD_REACH:
            return None, ""
        # "Good to have skills: PMP ... MTech 10-15 Years": a skills list says nothing about
        # whether the years are optional - leave them mandatory (the safe side)
        if kind == "preferred" and re.search(r"skill", self.s[hs:he + 12], re.I):
            return None, ""
        return kind, self.s[hs:he]


def _domain(t, e, b):
    """The skill or field a figure is tied to, or None for total experience."""
    d = _domain_raw(t, e, b)
    if d:
        d = re.sub(r"^(?:in|as|with|within|of|on)\s+", "", d.strip(" ,.;:'"), flags=re.I)
        d = re.sub(r"\s*\b(?:is\s+|are\s+)?(?:preferred|preferable|preferably|desirable|desired|required|mandatory"
                   r"|a\s+plus|an?\s+advantage|must)\b.*$", "", d, flags=re.I).strip(" ,.;:")
    return d or None


def _domain_raw(t, e, b):
    after = t.s[e:b]
    m = re.match(r"^['’]?\s*(?:of\s+)?([\w&/+.\s-]{0,60}?)\s*(?:experience|exp\b)\s*"
                 r"(?:(?:in|with|of|as|on|across|managing|leading|building|working|designing|delivering|developing"
                 r"|handling|using|within)\s+(.{2,60}))?$", after, re.I)
    if m:
        pre = (m.group(1) or "").strip()
        post = (m.group(2) or "").strip()
        if post and not GENERIC_FIELD.match(post):
            return post
        if pre and not GENERIC_FIELD.match(pre):
            return pre
        return None
    m = ROLE_AFTER.match(after)
    if m:
        rest = after.strip(" '’")
        rest = re.sub(r"^of\s+", "", rest, flags=re.I)
        if re.match(r"^(?:in|within)\s+(?:total|all|the\s+industry|industry|aggregate)\b", rest, re.I):
            return None
        return rest[:60] or None
    return None


def _requirement(t, s, e, kind, m_text):
    """Is the figure mandatory or preferred? Returns (requirement, signal)."""
    a, b = t.subclause(s, e)
    j = bisect.bisect_right(t.head_starts, e)          # a following heading ends the clause:
    if j < len(t.head_starts) and t.head_starts[j] < b:  # "... experience Preferred Qualifications ..."
        b = t.head_starts[j]
    before, after = t.s[a:s], t.s[e:b]
    clause = t.s[a:b]
    if kind == "min" or MAND_CUE.search(clause):
        return "mandatory", "required wording in the same clause"
    if PREF_BEFORE.search(before):
        return "preferred", "preferred wording before the figure"
    # "5 years with Python preferred" / "... would be an advantage": the cue closes the clause.
    # "7-12 years in sales, preferably with pharma experience" qualifies the add-on, not the years.
    tail = after.rstrip(" ,.;:)")
    m = None
    for m in PREF_AFTER.finditer(tail):
        pass
    if m and len(tail) - m.end() <= 25:
        return "preferred", "preferred wording after the figure"
    if PREF_TRAIL.match(t.s[b:b + 40]):
        return "preferred", "followed by '(preferred)'"
    head, htext = t.heading(s)
    if head == "preferred":
        return "preferred", f'under the heading "{htext.strip()}"'
    if head == "mandatory":
        return "mandatory", f'under the heading "{htext.strip()}"'
    return "mandatory", "stated with no preferred wording"


def _scan(text, source):
    t = _Text(normalise(text))
    taken, reqs, ignored = [], [], []
    for kind, pat in PATTERNS:
        for m in pat.finditer(t.s):
            s, e = m.span()
            if any(s < te and ts < e for ts, te in taken):
                continue
            unit = m.group(m.lastindex)
            nums = [g for g in m.groups()[:-1] if g is not None]
            vals = [_years(_num(x), unit) for x in nums]
            lo = vals[0]
            hi = vals[1] if kind == "range" and len(vals) > 1 else None
            if kind == "max":
                lo, hi = None, vals[0]
            quote_a, quote_b = t.subclause(s, e)
            quote = t.s[quote_a:quote_b].strip(" ;,")[:200]
            sa, sb = t.sentence(s, e)
            why_not = None
            top = hi if lo is None else lo
            if top is None or top > MAX_YEARS or (hi is not None and lo is not None and hi < lo):
                why_not = "number too large or not a range - company history or an ID"
            elif (not EXP_WORD.search(t.s[e:min(sb, e + 50)])      # "with over 5 years of experience" is a requirement
                  and (HIST_BEFORE.search(t.s[max(0, s - 60):e]) or HIST_AFTER.search(t.s[e:e + 60]))):
                why_not = "company history"
            elif NOT_REQ_AFTER.match(t.s[e:e + 30]) or NOT_REQ_BEFORE.search(t.s[max(0, s - 30):s]):
                why_not = "not an experience requirement (age, contract, period or plan)"
            elif kind == "plain" or unit.lower().startswith("month"):
                near = t.s[e:min(sb, e + 70)]
                prior = t.s[max(sa, s - 45):s]
                same_sentence = any(sa <= r["start"] < sb for r in reqs)     # "5 years in X, preferably 7 years"
                if not (EXP_WORD.search(near) or EXP_WORD.search(prior) or ROLE_AFTER.match(t.s[e:e + 30])
                        or (same_sentence and PREF_BEFORE.search(prior))):
                    why_not = "no experience wording near the figure"
            taken.append((s, e))
            if why_not:
                ignored.append({"quote": quote, "match": m.group(0), "why": why_not, "source": source,
                                "start": s, "end": e})
                continue
            requirement, signal = _requirement(t, s, e, kind, m.group(0))
            domain = _domain(t, e, quote_b)
            explicit = bool(EXP_WORD.search(t.s[max(sa, s - 45):min(sb, e + 70)]) or ROLE_AFTER.match(t.s[e:e + 30]))
            reqs.append({
                "quote": quote, "match": m.group(0), "min_years": lo, "max_years": hi,
                "unit": "months" if unit.lower().startswith("month") else "years", "kind": kind,
                "requirement": requirement, "signal": signal,
                "scope": "domain" if domain else "total", "domain": domain,
                "source": source, "start": s, "end": e,
                "confidence": 0.9 if explicit else 0.7,
            })
    reqs.sort(key=lambda r: r["start"])
    return reqs, ignored, len(t.s)


def assess(description, title=""):
    """Structured experience assessment of one job (see the module docstring)."""
    reqs, ignored, n = _scan(description, "description")
    if title:
        treqs, tign, _ = _scan(title, "title")
        for r in treqs:                      # a figure in a job title is a requirement
            r["requirement"], r["signal"] = "mandatory", "stated in the job title"
        reqs += treqs
        ignored += tign
    mand = [r for r in reqs if r["requirement"] == "mandatory"]
    pref = [r for r in reqs if r["requirement"] == "preferred"]
    mins = [r["min_years"] for r in mand if r["min_years"] is not None]
    maxs = [r["max_years"] for r in mand if r["max_years"] is not None]
    pmins = [r["min_years"] for r in pref if r["min_years"] is not None]
    pmaxs = [r["max_years"] for r in pref if r["max_years"] is not None]
    mandatory_min = max(mins) if mins else None
    out = {
        "experience_status": "ELIGIBLE",
        "mandatory_min_years": mandatory_min,
        "mandatory_max_years": min(maxs) if maxs else None,
        "preferred_min_years": max(pmins) if pmins else None,
        "preferred_max_years": max(pmaxs) if pmaxs else None,
        "domain_specific_experience": [{"domain": r["domain"], "min_years": r["min_years"],
                                        "max_years": r["max_years"], "requirement": r["requirement"],
                                        "quote": r["quote"]} for r in reqs if r["scope"] == "domain"],
        "experience_evidence": reqs,
        "ignored_mentions": ignored,
        "description_chars": n,
        "reason": "",
        "confidence": 0.0,
        "version": VERSION,
    }
    if mandatory_min is not None:
        decider = max((r for r in mand if r["min_years"] == mandatory_min), key=lambda r: r["confidence"])
        where = f"{decider['domain']} (domain-specific)" if decider["scope"] == "domain" else "total experience"
        if mandatory_min >= REJECT_AT_YEARS:
            out["experience_status"] = "REJECTED"
            out["reason"] = (f"requires a minimum of {mandatory_min:g} years ({where}); the limit is under "
                             f"{REJECT_AT_YEARS}: \"{decider['quote']}\"")
        else:
            out["reason"] = (f"requires a minimum of {mandatory_min:g} years ({where}), under the "
                             f"{REJECT_AT_YEARS}-year limit: \"{decider['quote']}\"")
        out["confidence"] = decider["confidence"]
    elif n < MIN_DESC_CHARS and not reqs:
        out["experience_status"] = "UNKNOWN"
        out["reason"] = (f"no description to read ({n} characters) and no years in the title - "
                         "experience not verified; kept")
        out["confidence"] = 0.2
    else:
        out["reason"] = ("only preferred experience is stated" if pref else
                         "no required years stated" if reqs else "experience not mentioned")
        if out["mandatory_max_years"] is not None:
            out["reason"] = f"asks for at most {out['mandatory_max_years']:g} years"
        out["confidence"] = 0.75 if reqs else 0.6
    return out


def label(a):
    """Short text for the shortlist's exp column."""
    m = a["mandatory_min_years"]
    if a["experience_status"] == "UNKNOWN":
        return "exp unknown (no description)"
    if m is None:
        p = a["preferred_min_years"]
        return "exp unstated" + (f" ({p:g}y preferred)" if p is not None else "")
    tag = " (stretch)" if m == STRETCH_YEARS else ""
    return f"{m:g}y{tag}"


# ----- backward-compatible helpers ------------------------------------------
def parse_exp(text):
    """Highest REQUIRED minimum in a text, or None. (Was: highest figure of any kind.)"""
    return assess(text)["mandatory_min_years"]


def years_found(text):
    """(highest required minimum, words showing it) - or (None, "")."""
    a = assess(text)
    m = a["mandatory_min_years"]
    if m is None:
        return None, ""
    r = next(r for r in a["experience_evidence"] if r["requirement"] == "mandatory" and r["min_years"] == m)
    return m, r["quote"]
