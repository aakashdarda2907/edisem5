"""
python manage.py eval_grounding            -> prints a results table and writes evaluation/grounding_eval.csv

Measures the database-grounded check (queryapp/grounding.py) against SIMULATED speech-recognition errors.
No audio, no Gemini calls, no API quota: it only needs the seeded database.

What it measures (all counts come from your own database):
  * false alarms       - clean, correctly heard requests that the check wrongly stops
  * detection rate     - requests with an injected error that the check stops
  * top-1 repair rate  - the first suggestion restores the original request exactly
  * any repair rate    - one of the offered suggestions restores the original request
Without the check, every one of these erroneous requests would go straight to Gemini.
"""

import csv
import random
from pathlib import Path

from django.core.management.base import BaseCommand

from queryapp import grounding
from queryapp.models import Department, Employee

NAME_TEMPLATES = [
    "What is {x}'s salary?",
    "Show salary of {x}",
    "Give {x} a raise to 18 lakhs",
    "Delete employee {x}",
    "Update {x} salary to 1500000",
    "Which department does {x} work in?",
]
DEPT_TEMPLATES = [
    "How many employees are in {x}?",
    "Who is the highest paid person in {x}?",
    "List all employees in {x}",
    "What is the average salary in {x}?",
]
ID_TEMPLATE = "insert user Sam with department ID {x}"

# typical confusions of Indian-English speech recognition (sound-alike letter groups)
SUBS = [("ee", "i"), ("th", "t"), ("sh", "s"), ("ph", "f"), ("a", "e"), ("e", "a"), ("i", "e"),
        ("o", "u"), ("u", "o"), ("v", "w"), ("w", "v"), ("t", "d"), ("d", "t"), ("k", "c"),
        ("c", "k"), ("s", "z"), ("z", "s"), ("j", "g"), ("y", "i")]


def corrupt(word, rng, edits):
    """Apply `edits` ASR-style character edits to a word; returns a different word."""
    w = word.lower()
    for _ in range(edits):
        op = rng.choice(["sub", "sub", "del", "dup", "swap"])
        if op == "sub":
            hits = [(a, b) for a, b in SUBS if a in w]
            if hits:
                a, b = rng.choice(hits)
                i = rng.choice([j for j in range(len(w)) if w.startswith(a, j)])
                w = w[:i] + b + w[i + len(a):]
                continue
            op = "del"
        if op == "del" and len(w) > 3:
            i = rng.randrange(1, len(w))
            w = w[:i] + w[i + 1:]
        elif op == "dup":
            i = rng.randrange(1, len(w))
            w = w[:i] + w[i] + w[i:]
        elif len(w) > 3:
            i = rng.randrange(1, len(w) - 1)
            w = w[:i] + w[i + 1] + w[i] + w[i + 2:]
    return w[:1].upper() + w[1:] if word[:1].isupper() else w


def case_variant(text, entity, lower):
    return text.replace(entity, entity.lower()) if lower else text


class Command(BaseCommand):
    help = "Evaluate the database-grounded transcript check with simulated ASR errors (offline)."

    def add_arguments(self, parser):
        parser.add_argument("--seed", type=int, default=42)
        parser.add_argument("--repeats", type=int, default=3, help="corruptions per clean request")
        parser.add_argument("--csv", default="evaluation/grounding_eval.csv")

    def handle(self, *args, **opts):
        rng = random.Random(opts["seed"])
        emps = list(Employee.objects.values_list("name", flat=True))
        depts = list(Department.objects.values_list("name", flat=True))
        dept_ids = set(Department.objects.values_list("id", flat=True))

        rows = []

        def record(category, condition, n, detected, top1, anyrep, false_alarm=None):
            rows.append({
                "category": category, "condition": condition, "n": n,
                "detected_pct": "" if detected is None else round(100 * detected / n, 1),
                "top1_repair_pct": "" if top1 is None else round(100 * top1 / n, 1),
                "any_repair_pct": "" if anyrep is None else round(100 * anyrep / n, 1),
                "false_alarm_pct": "" if false_alarm is None else round(100 * false_alarm / n, 1),
            })

        # ---------------- clean requests: false alarms -----------------------------------
        for lower in (False, True):
            cond = "lowercase" if lower else "capitalised"
            clean = [(t.format(x=case_variant(e, e, lower))) for t in NAME_TEMPLATES for e in emps]
            clean += [(t.format(x=case_variant(d, d, lower))) for t in DEPT_TEMPLATES for d in depts]
            clean += [ID_TEMPLATE.format(x=i) for i in sorted(dept_ids)]
            fa = sum(grounding.check(c)["status"] != "ok" for c in clean)
            record("clean (no error)", cond, len(clean), None, None, None, fa)

        # ---------------- injected name / department errors ------------------------------
        for cat, templates, pool in (("name error", NAME_TEMPLATES, emps),
                                      ("department-name error", DEPT_TEMPLATES, depts)):
            for lower in (False, True):
                for edits in (1, 2):
                    n = det = top1 = anyr = 0
                    for tpl in templates:
                        for ent in pool:
                            clean = tpl.format(x=case_variant(ent, ent, lower))
                            for _ in range(opts["repeats"]):
                                parts = ent.split()
                                k = rng.randrange(len(parts))
                                bad_part = corrupt(parts[k], rng, edits)
                                if bad_part.lower() == parts[k].lower():
                                    continue
                                parts2 = list(parts)
                                parts2[k] = bad_part
                                bad_ent = " ".join(parts2)
                                noisy = tpl.format(x=case_variant(bad_ent, bad_ent, lower))
                                n += 1
                                r = grounding.check(noisy)
                                if r["status"] == "ok":
                                    continue
                                det += 1
                                corrected = [o["corrected"].lower() for o in r["options"]]
                                top1 += bool(corrected) and corrected[0] == clean.lower()
                                anyr += clean.lower() in corrected
                    record(cat, f"{'lowercase' if lower else 'capitalised'}, {edits} edit(s)",
                           n, det, top1, anyr)

        # ---------------- first-name-only requests ("delete Priya") ----------------------
        for lower in (False, True):
            n = det = top1 = anyr = 0
            for tpl in NAME_TEMPLATES:
                for ent in emps:
                    first = ent.split()[0]
                    noisy = tpl.format(x=case_variant(first, first, lower))
                    clean = tpl.format(x=case_variant(ent, ent, lower))
                    n += 1
                    r = grounding.check(noisy)
                    if r["status"] == "ok":
                        continue
                    det += 1
                    corrected = [o["corrected"].lower() for o in r["options"]]
                    top1 += bool(corrected) and corrected[0] == clean.lower()
                    anyr += clean.lower() in corrected
            record("first name only", "lowercase" if lower else "capitalised", n, det, top1, anyr)

        # ---------------- injected id errors ---------------------------------------------
        bad_ids = [i for i in range(1, 2000) if i not in dept_ids]
        sample = rng.sample(bad_ids, min(100, len(bad_ids)))
        det = sum(grounding.check(ID_TEMPLATE.format(x=i))["status"] == "invalid" for i in sample)
        record("non-existent department ID", "-", len(sample), det, None, None)

        # ---------------- print + save ----------------------------------------------------
        hdr = f"{'category':<28}{'condition':<26}{'n':>5}{'detected%':>11}{'top-1 fix%':>12}{'any fix%':>10}{'false alarm%':>14}"
        self.stdout.write(hdr)
        self.stdout.write("-" * len(hdr))
        for r in rows:
            self.stdout.write(
                f"{r['category']:<28}{r['condition']:<26}{r['n']:>5}{str(r['detected_pct']):>11}"
                f"{str(r['top1_repair_pct']):>12}{str(r['any_repair_pct']):>10}{str(r['false_alarm_pct']):>14}")

        path = Path(opts["csv"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        self.stdout.write(f"\nSaved {path}.  Without the check, every erroneous request above reaches Gemini unchecked.")
