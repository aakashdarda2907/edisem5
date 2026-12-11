import json
import re
import time
from decimal import Decimal

from django.conf import settings
from django.db import connection
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import ensure_csrf_cookie

from google import genai
from google.genai import types

from . import grounding
from .models import QueryLog, APIUsage, GroundingEvent
from .sql_visualizer import analyze_sql_for_visualization
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo


DB_PATH = str(settings.DATABASES['default']['NAME'])

ALLOWED_TABLES = {
    "employees",
    "departments",
    "salaries"
}

# Table names that follow FROM / JOIN (reads) and UPDATE / INTO (writes).
# (DELETE FROM ... is already covered by "from".)
TABLE_REF = re.compile(
    r"\b(?:from|join|update|into)\s+([a-zA-Z_][a-zA-Z0-9_]*)",
    re.IGNORECASE
)


def uses_allowed_tables(sql: str) -> bool:
    referenced = TABLE_REF.findall(sql)

    return (
        len(referenced) > 0
        and all(t.lower() in ALLOWED_TABLES for t in referenced)
    )


def get_readonly_connection():
    # mode=ro opens the SQLite file such that write attempts fail
    # at the database layer itself.
    return sqlite3.connect(
        f"file:{DB_PATH}?mode=ro",
        uri=True,
        timeout=20
    )


def get_write_connection():
    # Used ONLY for statements that passed is_safe_write() and the table allow-list.
    # Raw sqlite3 connections do not enforce foreign keys unless asked to.
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# ---------------------------------------------------------
# Gemini setup
# ---------------------------------------------------------

GEMINI_MODEL = "gemini-3.5-flash-lite"

_client = None


def get_client():
    global _client

    if _client is None:
        _client = genai.Client(
            api_key=settings.GEMINI_API_KEY
        )

    return _client


# ---------------------------------------------------------
# Schema context
# ---------------------------------------------------------

SCHEMA_CONTEXT = """Tables (SQLite):
departments(id, name)
employees(id, name, department_id -> departments.id, REQUIRED)
salaries(id, employee_id -> employees.id, amount, effective_date)

Rules:
1. Output EXACTLY ONE SQLite statement: SELECT, INSERT, UPDATE or DELETE.
2. UPDATE and DELETE must ALWAYS have a WHERE clause.
3. Never use CTEs (WITH ...). SQLite does not support data-modifying CTEs.
4. employees.department_id is REQUIRED. Never invent an id. Look the department up by name with a subquery:
   INSERT INTO employees (name, department_id) VALUES ('Rakesh', (SELECT id FROM departments WHERE name = 'Engineering'))
   If the user states a numeric department id, use exactly that number.
5. To add a salary for an EXISTING employee, look up employee_id with a subquery:
   INSERT INTO salaries (employee_id, amount, effective_date) VALUES ((SELECT id FROM employees WHERE name = 'Sneha'), 500000, CURRENT_DATE)
   If asked to create a NEW employee AND a salary together, generate only the employees INSERT and say in the explanation that the salary needs a second query.
6. Strictly FORBIDDEN: DROP, ALTER, TRUNCATE, CREATE, GRANT, ATTACH, PRAGMA, REPLACE.
7. No semicolons, no comments, no markdown.
8. For SELECT, alias every selected column with a short snake_case name (e.g. department_name, avg_salary).
9. Reply ONLY with raw JSON: {"sql": "...", "query_type": "read" | "write", "explanation": "..."} - explanation is one short sentence, under 20 words."""


# ---------------------------------------------------------
# SQL safety
# ---------------------------------------------------------

# Read path: nothing that modifies data or structure.
FORBIDDEN = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|grant|attach|pragma|replace)\b",
    re.IGNORECASE,
)

# Write path: data changes (INSERT/UPDATE/DELETE) are allowed, but structure-changing
# and administrative statements stay permanently blocked.
WRITE_FORBIDDEN = re.compile(
    r"\b(drop|alter|truncate|create|grant|attach|pragma|replace)\b",
    re.IGNORECASE,
)

WHERE_RE = re.compile(r"\bwhere\b", re.IGNORECASE)


def clean_sql(sql: str) -> str:
    """Strip markdown fences and one trailing semicolon."""
    sql = (sql or "").strip()
    if sql.startswith("```"):
        sql = re.sub(r"^```(?:sql)?\n?", "", sql, flags=re.IGNORECASE)
        sql = re.sub(r"\n?```$", "", sql)
    return sql.strip().rstrip(";").strip()


def is_safe_select(sql: str) -> bool:

    sql_stripped = clean_sql(sql)

    if not sql_stripped.lower().startswith("select"):
        return False

    if ";" in sql_stripped:
        return False

    if "--" in sql_stripped or "/*" in sql_stripped or "*/" in sql_stripped:
        return False

    if FORBIDDEN.search(sql_stripped):
        return False

    return True


def is_safe_write(sql: str) -> bool:
    """A separate, stricter path for data-modifying statements (not a loosened read check)."""

    sql_stripped = clean_sql(sql)
    lowered = sql_stripped.lower()

    # exactly one INSERT / UPDATE / DELETE statement
    if not lowered.startswith(("insert", "update", "delete")):
        return False

    # no statement stacking, no comment tricks
    if ";" in sql_stripped or "--" in sql_stripped or "/*" in sql_stripped or "*/" in sql_stripped:
        return False

    # structure-changing / administrative keywords are never allowed
    if WRITE_FORBIDDEN.search(sql_stripped):
        return False

    # UPDATE and DELETE must be targeted: a missing WHERE would hit every row
    if lowered.startswith(("update", "delete")) and not WHERE_RE.search(sql_stripped):
        return False

    return True


def classify(sql: str):
    """Return 'read', 'write', or None if the statement is not allowed."""
    if is_safe_select(sql):
        return "read"
    if is_safe_write(sql):
        return "write"
    return None


# ---------------------------------------------------------
# Feature 1: API Usage Meter
# ---------------------------------------------------------

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")


def record_gemini_usage():

    today = datetime.now(PACIFIC_TZ).date()

    usage, created = APIUsage.objects.get_or_create(
        date=today,
        defaults={"count": 0},
    )

    APIUsage.objects.filter(pk=usage.pk).update(
        count=F("count") + 1
    )


def ask_gemini(prompt: str) -> dict:

    response = get_client().models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SCHEMA_CONTEXT,
            response_mime_type="application/json",
            max_output_tokens=300,
            thinking_config=types.ThinkingConfig(
                thinking_level="minimal"
            ),
        ),
    )

    # Feature 1:
    # Count every successful Gemini API call.
    record_gemini_usage()

    return json.loads(response.text)


# ---------------------------------------------------------
# Views
# ---------------------------------------------------------

@ensure_csrf_cookie
def index(request):
    return render(
        request,
        "queryapp/index.html"
    )


# ---------------------------------------------------------
# Generate SQL
# ---------------------------------------------------------

@require_POST
@csrf_protect
def generate_query(request):

    body = json.loads(request.body)

    transcript = body.get(
        "transcript",
        ""
    ).strip()

    if not transcript:
        return JsonResponse(
            {"error": "No transcript received."},
            status=400
        )

    # --- Stage 2b: database-grounded check (runs BEFORE the cache and BEFORE Gemini) ---
    # Records what the user decided about an earlier clarification (for the evaluation).
    event_id = body.get("grounding_event_id")
    choice = body.get("grounding_choice")
    if event_id and choice in ("accepted", "overridden"):
        GroundingEvent.objects.filter(pk=event_id).update(
            outcome=choice, chosen=str(body.get("grounding_chosen") or "")[:100]
        )

    if not body.get("skip_grounding"):
        g = grounding.check(transcript)
        if g["status"] != "ok":
            ev = GroundingEvent.objects.create(
                transcript=transcript,
                kind=g["kind"],
                heard=g.get("heard", "")[:100],
                options=json.dumps([o["label"] for o in g["options"]]),
            )
            return JsonResponse({
                "status": "needs_clarification",
                "event_id": ev.id,
                "kind": g["kind"],
                "message": g["message"],
                "options": g["options"],
                "allow_override": g["allow_override"],
            })

    # Query reuse (Sanika). Reads only: a data-changing request is always generated fresh.
    cached = (
        QueryLog.objects
        .filter(normalized_transcript=QueryLog.normalize(transcript), was_confirmed=True)
        .order_by('-created_at')
        .first()
    )
    if cached and is_safe_select(cached.generated_sql):
        return JsonResponse({
            "sql": cached.generated_sql,
            "query_type": "read",
            "explanation": "Reused from a previously confirmed query.",
        })

    try:
        result = ask_gemini(
            f'The user asked, by voice: "{transcript}"'
        )

    except Exception as e:

        return JsonResponse(
            {
                "error": f"Could not generate a query: {e}"
            },
            status=502
        )

    sql = clean_sql(result.get("sql", ""))

    # query_type is decided from the SQL itself, never trusted from the model
    query_type = classify(sql)

    if query_type is None:

        return JsonResponse(
            {
                "error": "Generated query failed the safety check."
            },
            status=400
        )

    return JsonResponse(
        {
            "sql": sql,
            "query_type": query_type,
            "explanation": result.get(
                "explanation",
                ""
            ),
        }
    )


# ---------------------------------------------------------
# Revise SQL
# ---------------------------------------------------------

@require_POST
@csrf_protect
def revise_query(request):

    body = json.loads(request.body)

    previous_sql = body.get(
        "previous_sql",
        ""
    )

    correction = body.get(
        "correction",
        ""
    ).strip()

    if not correction:

        return JsonResponse(
            {
                "error": "No correction received."
            },
            status=400
        )

    prompt = (
        f"You previously wrote this SQL:\n{previous_sql}\n\n"
        f"The user said that was NOT what they meant. "
        f'Their correction: "{correction}"\n'
        f"Write a new SELECT, INSERT, UPDATE or DELETE statement that fixes this."
    )

    try:
        result = ask_gemini(prompt)

    except Exception as e:

        return JsonResponse(
            {
                "error": f"Could not revise the query: {e}"
            },
            status=502
        )

    sql = clean_sql(result.get("sql", ""))
    query_type = classify(sql)

    if query_type is None:

        return JsonResponse(
            {
                "error": "Revised query failed the safety check."
            },
            status=400
        )

    return JsonResponse(
        {
            "sql": sql,
            "query_type": query_type,
            "explanation": result.get(
                "explanation",
                ""
            ),
        }
    )


# ---------------------------------------------------------
# Run SQL
# ---------------------------------------------------------

def _friendly_db_error(e: Exception) -> str:
    msg = str(e)
    if "FOREIGN KEY" in msg:
        return ("Blocked by a relationship: that department/employee id does not exist, "
                "or other rows (for example salaries) still reference this record.")
    if "NOT NULL" in msg:
        return "A required column was missing (for example, an employee needs a department)."
    if "UNIQUE" in msg:
        return "That value already exists and must be unique."
    return f"Database rule violated: {e}"


@require_POST
@csrf_protect
def run_query(request):
    body = json.loads(request.body)

    sql = clean_sql(body.get("sql", ""))
    transcript = body.get("transcript", "")
    correction = body.get("correction", "")

    # Re-validate here: this endpoint must never trust that the SQL it receives
    # is the same statement that was approved earlier.
    query_type = classify(sql)

    if query_type is None:
        return JsonResponse(
            {"error": "Query failed the safety check and was not run."},
            status=400
        )

    if not uses_allowed_tables(sql):
        return JsonResponse(
            {"error": "Query references a table outside the allowed schema."},
            status=400
        )

    try:
        start_time = time.perf_counter()

        if query_type == "read":
            # Reads use a read-only connection: SQLite itself refuses any write.
            conn = get_readonly_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(sql)
                columns = [col[0] for col in cursor.description]
                rows = cursor.fetchmany(200)
            finally:
                conn.close()

            def clean(v):
                return float(v) if isinstance(v, Decimal) else v

            rows = [[clean(v) for v in row] for row in rows]
            row_count = len(rows)

        else:
            # Writes: writable connection with foreign keys enforced; roll back on any failure.
            conn = get_write_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(sql)
                conn.commit()
                row_count = cursor.rowcount
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

            columns = ["status", "rows_affected"]
            rows = [["Success", row_count]]

        response_time_ms = round(
            (time.perf_counter() - start_time) * 1000,
            2
        )

    except sqlite3.IntegrityError as e:
        return JsonResponse(
            {"error": _friendly_db_error(e)},
            status=400
        )

    except Exception as e:
        return JsonResponse(
            {"error": f"Query failed to run: {e}"},
            status=400
        )

    QueryLog.objects.create(
        raw_transcript=transcript,
        generated_sql=sql,
        was_confirmed=True,
        correction_text=correction or None,
        row_count=row_count,
        response_time_ms=response_time_ms,
    )

    try:
        visualization = analyze_sql_for_visualization(
            sql=sql,
            columns=columns,
            rows=rows,
            response_time_ms=response_time_ms,
        )
    except Exception:
        visualization = {
            "supported": False,
            "sql": sql,
            "unsupported_reason": "Unable to generate step visualization for this query.",
        }

    return JsonResponse({
        "columns": columns,
        "rows": rows,
        "row_count": row_count,
        "response_time_ms": response_time_ms,
        "query_type": query_type,
        "visualization": visualization,
    })


# ---------------------------------------------------------
# Feature 1: API Usage endpoint
# ---------------------------------------------------------

def api_usage(request):

    today = datetime.now(
        PACIFIC_TZ
    ).date()

    usage = APIUsage.objects.filter(
        date=today
    ).first()

    count = usage.count if usage else 0

    return JsonResponse(
        {
            "count": count,
        }
    )