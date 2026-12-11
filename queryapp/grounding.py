"""
Database-grounded transcript verification  (VoxQuery, Stage 2b)

The browser's confidence score is not always available (Microsoft Edge reports 0), and even
when it is available it says nothing about whether the words HEARD actually exist in the data.
This module checks the transcript against the real database BEFORE Gemini is called:

  * department / employee ids that do not exist        -> blocked, valid ids are listed
  * a heard word that is almost, but not exactly, a
    name stored in the database (Patel vs Patil)       -> "Did you mean ...?"
  * only a first or last name ("Priya")                -> "Did you mean Priya Menon?"
  * a capitalised name that matches nothing            -> "I couldn't find ...", closest names offered

It needs no audio and no model, costs no API quota, and is independent of the ASR engine.
"""

import re
from difflib import SequenceMatcher

from .models import Department, Employee

FUZZY_MIN = 0.80        # a heard word this similar to a stored word is treated as a likely mis-hearing
CANDIDATE_MIN = 0.50    # when nothing is that close, still offer the nearest names above this
MAX_OPTIONS = 3
MIN_WORD_LEN = 4        # shorter words are too ambiguous to judge

# A request that creates a new person ("insert user Sam") legitimately contains a name that
# is not in the database, so names are not checked in that case (department names still are).
NEW_ENTITY_CUES = re.compile(
    r"\b(insert|add|create|new|enter|hire|register|onboard)\b", re.IGNORECASE
)

DEPT_ID_RE = re.compile(
    r"\b(?:department|dept)\.?\s*(?:id|number|no\.?|#)?\s*:?\s*(\d+)\b", re.IGNORECASE
)
EMP_ID_RE = re.compile(
    r"\bemployee\s*(?:id|number|no\.?|#)\s*:?\s*(\d+)\b", re.IGNORECASE
)

# Ordinary query words that must never be "corrected" into a name.
STOP = {
    "show", "list", "give", "tell", "what", "which", "where", "when", "whose", "with", "from",
    "that", "this", "have", "many", "much", "each", "every", "average", "mean", "total", "count",
    "number", "highest", "lowest", "paid", "earners", "earner", "earns", "earning", "salary",
    "salaries", "amount", "employee", "employees", "department", "departments", "dept",
    "headcount", "person", "people", "staff", "user", "users", "name", "names", "date",
    "effective", "update", "delete", "remove", "insert", "change", "raise", "increase",
    "decrease", "increment", "hike", "make", "sets", "order", "group", "between", "greater",
    "less", "than", "more", "above", "below", "over", "under", "lakh", "lakhs", "crore",
    "crores", "rupees", "thousand", "hundred", "please", "could", "would", "should", "into",
    "also", "only", "then", "them", "their", "there", "here", "same", "like", "about", "after",
    "before", "since", "until", "join", "joined", "work", "works", "working", "create", "enter",
    "hire", "register", "onboard", "highest", "maximum", "minimum", "median", "sort", "sorted",
    "descending", "ascending", "first", "last", "top", "bottom", "rank", "ranked", "within",
    "across", "per", "table", "tables", "record", "records", "row", "rows", "data", "details",
    "information", "company", "currently", "current", "latest", "recent", "today", "year",
    "month", "annual", "yearly", "monthly", "pay", "pays", "paying", "cost", "costs", "spend",
}


def _norm(word: str) -> str:
    """lower-case letters only, doubled letters collapsed (Shaah/Shah, Sneeha/Sneha)."""
    w = re.sub(r"[^a-z]", "", word.lower())
    return re.sub(r"(.)\1+", r"\1", w)


def build_lexicon():
    depts = list(Department.objects.values_list("id", "name"))
    emps = list(Employee.objects.values_list("id", "name"))

    tokens = {}   # normalised word -> {"display", "kind", "owners"}
    for _id, name in emps:
        for part in re.findall(r"[A-Za-z]+", name):
            key = _norm(part)
            if len(key) < 2:
                continue
            entry = tokens.setdefault(key, {"display": part, "kind": "employee", "owners": set()})
            entry["owners"].add(name)
    for _id, name in depts:
        for part in re.findall(r"[A-Za-z]+", name):
            key = _norm(part)
            if len(key) < 2:
                continue
            tokens.setdefault(key, {"display": part, "kind": "department", "owners": {name}})

    return {
        "dept_ids": {i for i, _ in depts},
        "dept_rows": sorted(depts),
        "emp_ids": {i for i, _ in emps},
        "emp_names": [n for _, n in emps],
        "tokens": tokens,
    }


def _replace_at(text: str, start: int, old: str, new: str) -> str:
    return text[:start] + new + text[start + len(old):]


def _name_run(transcript: str, words: list, idx: int, first_start: int):
    """Span (start, end) of the run of adjacent capitalised words around words[idx]."""
    def cap(i):
        w, p = words[i]
        return w[:1].isupper() and p != first_start

    lo = hi = idx
    while lo > 0 and cap(lo - 1) and transcript[words[lo - 1][1] + len(words[lo - 1][0])] == " ":
        lo -= 1
    while hi + 1 < len(words) and cap(hi + 1) and transcript[words[hi][1] + len(words[hi][0])] == " ":
        hi += 1
    start = words[lo][1]
    end = words[hi][1] + len(words[hi][0])
    return start, end


def _label(entry) -> str:
    owners = sorted(entry["owners"])
    return owners[0] if entry["kind"] == "employee" and len(owners) == 1 else entry["display"]


def check(transcript: str) -> dict:
    """Return {"status": "ok"} or a clarification payload for the front end."""
    lex = build_lexicon()
    new_mode = bool(NEW_ENTITY_CUES.search(transcript))

    # ---- 1. numeric ids that do not exist ---------------------------------------------
    for m in DEPT_ID_RE.finditer(transcript):
        n = int(m.group(1))
        if n not in lex["dept_ids"]:
            valid = ", ".join(f"{i} = {name}" for i, name in lex["dept_rows"]) or "none"
            return {
                "status": "invalid",
                "kind": "invalid_id",
                "heard": m.group(0),
                "message": f"Department ID {n} doesn't exist. Valid departments: {valid}. "
                           f"Please say or type it again.",
                "options": [],
                "allow_override": False,
            }
    for m in EMP_ID_RE.finditer(transcript):
        n = int(m.group(1))
        if n not in lex["emp_ids"]:
            return {
                "status": "invalid",
                "kind": "invalid_id",
                "heard": m.group(0),
                "message": f"There is no employee with ID {n}. Please say or type it again.",
                "options": [],
                "allow_override": False,
            }

    # ---- 2. words that almost match, or do not match, stored names ---------------------
    tokens = lex["tokens"]
    if new_mode:   # a new person's name is expected to be unknown; keep only department names
        tokens = {k: v for k, v in tokens.items() if v["kind"] == "department"}
    if not tokens:
        return {"status": "ok"}

    words = [(m.group(0), m.start()) for m in re.finditer(r"[A-Za-z][A-Za-z'\-]*", transcript)]
    first_start = words[0][1] if words else -1
    partial = None          # a lone first/last name; reported only if no spelling problem is found

    for idx, (raw, pos) in enumerate(words):
        core = re.sub(r"'s$", "", raw).strip("'-")
        low = core.lower()
        if len(low) < MIN_WORD_LEN or low in STOP:
            continue
        key = _norm(core)

        if new_mode and key in lex["tokens"] and key not in tokens:
            continue                                   # an existing person's name inside an "insert" request

        entry = tokens.get(key)
        if entry is not None:
            if low == entry["display"].lower():
                # Exact word. But a lone first/last name ("Priya") is ambiguous and, in SQL,
                # would be compared with the FULL stored name ("Priya Menon") and match nothing.
                if partial is None and entry["kind"] == "employee" and not new_mode:
                    owners = sorted(entry["owners"])
                    if not any(o.lower() in transcript.lower() for o in owners):
                        options = [
                            {"label": o, "corrected": _replace_at(transcript, pos, core, o)}
                            for o in owners[:MAX_OPTIONS]
                        ]
                        many = len(owners) > 1
                        partial = {
                            "status": "clarify",
                            "kind": "partial",
                            "heard": core,
                            "message": (f"\"{core}\" matches more than one employee. Which one did you mean:"
                                        if many else
                                        f"I only heard \"{core}\". Did you mean:"),
                            "options": options,
                            "allow_override": True,
                        }
                continue                               # exact match -> fine
            close = [(1.0, key)]                       # same letters up to doubling/case: offer stored spelling
        else:
            scored = sorted(
                ((SequenceMatcher(None, key, k).ratio(), k) for k in tokens), reverse=True
            )[:MAX_OPTIONS]
            close = [(s, k) for s, k in scored if s >= FUZZY_MIN]

        if close:
            options = [
                {"label": _label(tokens[k]),
                 "corrected": _replace_at(transcript, pos, core, tokens[k]["display"])}
                for _, k in close
            ]
            what = "department" if tokens[close[0][1]]["kind"] == "department" else "employee"
            return {
                "status": "clarify",
                "kind": "fuzzy",
                "heard": core,
                "message": f"I heard \"{core}\", but no {what} is stored with that spelling. Did you mean:",
                "options": options,
                "allow_override": True,
            }

        capitalised = core[:1].isupper() and pos != first_start
        if capitalised and not new_mode:
            # Nothing is close. Compare the whole capitalised phrase ("Prerna Kapoor") with full names.
            start, end = _name_run(transcript, words, idx, first_start)
            phrase = transcript[start:end]
            pk = _norm(phrase)
            ranked = sorted(
                ((SequenceMatcher(None, pk, _norm(n)).ratio(), n) for n in lex["emp_names"]),
                reverse=True,
            )[:MAX_OPTIONS]
            options = [
                {"label": n, "corrected": transcript[:start] + n + transcript[end:]}
                for s, n in ranked if s >= CANDIDATE_MIN
            ]
            return {
                "status": "clarify",
                "kind": "unknown",
                "heard": phrase,
                "message": f"I couldn't find \"{phrase}\" in the database."
                           + (" Closest matches:" if options else ""),
                "options": options,
                "allow_override": True,
            }

    if partial is not None:
        return partial

    return {"status": "ok"}
