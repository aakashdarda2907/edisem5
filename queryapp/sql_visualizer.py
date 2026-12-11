import re
import sqlparse
from sqlparse import tokens as T
from sqlparse.sql import (
    Comparison,
    Function,
    Identifier,
    IdentifierList,
    Parenthesis,
    Where,
)

from .models import Department, Employee, Salary


SCHEMA_MODELS = (Department, Employee, Salary)

_JOIN_KEYWORDS = {
    "JOIN",
    "INNER JOIN",
    "LEFT JOIN",
    "LEFT OUTER JOIN",
    "RIGHT JOIN",
    "RIGHT OUTER JOIN",
    "FULL JOIN",
    "FULL OUTER JOIN",
    "CROSS JOIN",
    "NATURAL JOIN",
}

_CLAUSE_STOP_KEYWORDS = {
    "WHERE",
    "GROUP BY",
    "HAVING",
    "ORDER BY",
    "LIMIT",
    "OFFSET",
}

_UNSUPPORTED_KEYWORDS = {
    "WITH",
    "UNION",
    "UNION ALL",
    "INTERSECT",
    "EXCEPT",
    "OVER",
}

_AGGREGATE_FUNCS = {"COUNT", "AVG", "SUM", "MIN", "MAX", "TOTAL", "GROUP_CONCAT"}


def get_schema_metadata() -> dict:
    """
    Build schema metadata from Django models without hitting the database.
    Returns {table_name: {"columns": [...], "primary_key": "id", "foreign_keys": [...]}}.
    """
    schema = {}
    for model in SCHEMA_MODELS:
        table_name = model._meta.db_table
        columns = []
        foreign_keys = []
        pk_col = model._meta.pk.column if model._meta.pk else "id"

        for field in model._meta.concrete_fields:
            col_name = field.column
            columns.append(col_name)
            if field.is_relation and field.related_model is not None:
                foreign_keys.append(
                    {
                        "column": col_name,
                        "references_table": field.related_model._meta.db_table,
                        "references_column": field.target_field.column,
                    }
                )

        schema[table_name] = {
            "columns": columns,
            "primary_key": pk_col,
            "foreign_keys": foreign_keys,
        }
    return schema


def _strip_quotes(name: str) -> str:
    if not name:
        return ""
    name = name.strip()
    if len(name) >= 2 and name[0] == name[-1] and name[0] in ('"', "'", "`"):
        return name[1:-1]
    if name.startswith("[") and name.endswith("]"):
        return name[1:-1]
    return name


def _normalize_kw(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().upper())


def _is_whitespace_or_comment(token) -> bool:
    return token.is_whitespace or token.ttype in T.Comment


def _detect_unsupported_sql(stmt) -> str | None:
    """Return an explanation string if the parsed SQL uses unsupported constructs."""
    if stmt.get_type() != "SELECT":
        return "Only SELECT queries can be visualized step-by-step."

    select_seen = False
    flat_tokens = [tok for tok in stmt.flatten() if not _is_whitespace_or_comment(tok)]

    for idx, tok in enumerate(flat_tokens):
        if tok.ttype in T.Literal.String:
            continue

        upper_val = _normalize_kw(tok.value)

        if tok.ttype in (T.Keyword, T.Keyword.DML, T.Keyword.CTE):
            if upper_val == "SELECT":
                if select_seen:
                    return "Queries with nested subqueries are not supported by the step visualizer."
                select_seen = True
            elif upper_val in _UNSUPPORTED_KEYWORDS or upper_val.startswith("UNION"):
                if upper_val == "WITH":
                    return "Queries using CTEs (WITH clauses) are not supported by the step visualizer."
                if upper_val == "OVER":
                    return "Queries using window functions (OVER) are not supported by the step visualizer."
                return f"Queries using {upper_val} are not supported by the step visualizer."
        elif upper_val == "OVER" and idx + 1 < len(flat_tokens) and flat_tokens[idx + 1].value == "(":
            return "Queries using window functions (OVER) are not supported by the step visualizer."

    if not select_seen:
        return "Only SELECT queries can be visualized step-by-step."

    return None


def _split_top_level_tokens(tokens) -> list:
    return [tok for tok in tokens if not _is_whitespace_or_comment(tok)]


def _parse_table_ref(tokens) -> tuple[str | None, str | None]:
    """Parse `<table_name> [AS] [<alias>]` from a small token list."""
    clean = [
        tok
        for tok in tokens
        if not _is_whitespace_or_comment(tok)
        and tok.ttype not in T.Punctuation
    ]
    if not clean:
        return None, None

    if len(clean) == 1 and isinstance(clean[0], Identifier):
        ident = clean[0]
        real_name = _strip_quotes(ident.get_real_name() or "").lower()
        alias = _strip_quotes(ident.get_alias() or "").lower() or None
        return real_name, alias

    words = []
    for tok in clean:
        if isinstance(tok, Identifier):
            real_name = _strip_quotes(tok.get_real_name() or "")
            alias = _strip_quotes(tok.get_alias() or "")
            if real_name:
                words.append(real_name)
            if alias:
                words.append(alias)
        elif _normalize_kw(tok.value) != "AS":
            words.append(_strip_quotes(tok.value))

    if not words:
        return None, None
    table_name = words[0].lower()
    alias = words[1].lower() if len(words) > 1 else None
    return table_name, alias


def _resolve_col_ref(
    raw_ref: str,
    alias_to_table: dict[str, str],
    referenced_tables: list[str],
    schema: dict,
) -> tuple[str | None, str | None]:
    """Resolve `e.name` or `name` to `(table_name, column_name)` without guessing."""
    raw_ref = raw_ref.strip()
    if "." in raw_ref:
        parts = raw_ref.split(".", 1)
        prefix = _strip_quotes(parts[0]).lower()
        col = _strip_quotes(parts[1]).lower()
        table = alias_to_table.get(prefix)
        if not table and prefix in schema:
            table = prefix
        return table, col

    col = _strip_quotes(raw_ref).lower()
    matching_tables = [
        t for t in referenced_tables if col in schema.get(t, {}).get("columns", [])
    ]
    if len(matching_tables) == 1:
        return matching_tables[0], col
    return None, col


def _parse_join_on_condition(
    on_text: str,
    left_candidates: list[str],
    right_table: str,
    right_alias: str | None,
    alias_to_table: dict[str, str],
    referenced_tables: list[str],
    schema: dict,
) -> list[dict]:
    joins = []
    # Split on AND in case of composite ON conditions
    parts = re.split(r"\bAND\b", on_text, flags=re.IGNORECASE)
    for part in parts:
        m = re.match(
            r"^\s*([`\"\[]?[a-zA-Z_][a-zA-Z0-9_]*[`\"\]]?(?:\s*\.\s*[`\"\[]?[a-zA-Z_][a-zA-Z0-9_]*[`\"\]]?)?)\s*=\s*([`\"\[]?[a-zA-Z_][a-zA-Z0-9_]*[`\"\]]?(?:\s*\.\s*[`\"\[]?[a-zA-Z_][a-zA-Z0-9_]*[`\"\]]?)?)\s*$",
            part.strip(),
        )
        if not m:
            continue

        lhs_raw = re.sub(r"\s*\.\s*", ".", m.group(1))
        rhs_raw = re.sub(r"\s*\.\s*", ".", m.group(2))
        t1, c1 = _resolve_col_ref(lhs_raw, alias_to_table, referenced_tables, schema)
        t2, c2 = _resolve_col_ref(rhs_raw, alias_to_table, referenced_tables, schema)

        if not (t1 and t2):
            continue

        if t1 == right_table and t2 in left_candidates:
            left_t, left_c, right_t, right_c = t2, c2, t1, c1
        else:
            left_t, left_c, right_t, right_c = t1, c1, t2, c2

        joins.append(
            {
                "left_table": left_t,
                "left_column": left_c,
                "right_table": right_t,
                "right_column": right_c,
                "condition": part.strip(),
                "relationship": f"{left_t}.{left_c} = {right_t}.{right_c}",
            }
        )
    return joins


def _parse_from_and_joins(tokens: list, schema: dict) -> tuple[list[dict], list[dict], dict[str, str], str | None]:
    """
    Parse FROM and JOIN clauses from top-level statement tokens.
    Returns (tables, joins, alias_to_table, error_message).
    """
    from_idx = None
    for idx, tok in enumerate(tokens):
        if tok.ttype in T.Keyword and _normalize_kw(tok.value) == "FROM":
            from_idx = idx
            break

    if from_idx is None:
        return [], [], {}, "Query does not reference a FROM table."

    # Slice tokens from after FROM until WHERE/GROUP BY/HAVING/ORDER BY/LIMIT
    clause_tokens = []
    for tok in tokens[from_idx + 1 :]:
        if isinstance(tok, Where):
            break
        if tok.ttype in T.Keyword and _normalize_kw(tok.value) in _CLAUSE_STOP_KEYWORDS:
            break
        clause_tokens.append(tok)

    if not clause_tokens:
        return [], [], {}, "Could not identify source tables in FROM clause."

    # Split into FROM segment and JOIN segments
    segments = []
    current_role = "FROM"
    current_join_type = None
    buf = []

    for tok in clause_tokens:
        norm = _normalize_kw(tok.value) if tok.ttype in T.Keyword else ""
        if norm in _JOIN_KEYWORDS:
            if buf:
                segments.append((current_role, current_join_type, buf))
            current_role = "JOIN"
            current_join_type = "INNER JOIN" if norm == "JOIN" else norm
            buf = []
        else:
            buf.append(tok)
    if buf:
        segments.append((current_role, current_join_type, buf))

    tables = []
    alias_to_table: dict[str, str] = {}
    referenced_tables: list[str] = []
    pending_joins = []

    for role, join_type, seg_tokens in segments:
        # Check for ON or USING inside JOIN segment
        on_idx = None
        using_idx = None
        for idx, tok in enumerate(seg_tokens):
            if tok.ttype in T.Keyword:
                norm = _normalize_kw(tok.value)
                if norm == "ON" and on_idx is None:
                    on_idx = idx
                elif norm == "USING" and using_idx is None:
                    using_idx = idx

        split_idx = on_idx if on_idx is not None else using_idx
        table_tokens = seg_tokens[:split_idx] if split_idx is not None else seg_tokens

        # Handle comma-separated tables in FROM if present
        if role == "FROM" and len(table_tokens) == 1 and isinstance(table_tokens[0], IdentifierList):
            sub_idents = [id_tok for id_tok in table_tokens[0].get_identifiers()]
            for sub_i, id_tok in enumerate(sub_idents):
                tname, talias = _parse_table_ref([id_tok])
                if not tname or tname not in schema:
                    return [], [], {}, f"Table '{tname or '?'}' is outside the supported schema."
                if talias:
                    alias_to_table[talias] = tname
                alias_to_table[tname] = tname
                referenced_tables.append(tname)
                tables.append(
                    {
                        "name": tname,
                        "alias": talias,
                        "role": "FROM" if sub_i == 0 else "CROSS JOIN",
                        "join_type": None if sub_i == 0 else "COMMA JOIN",
                    }
                )
            continue

        tname, talias = _parse_table_ref(table_tokens)
        if not tname or tname not in schema:
            return [], [], {}, f"Table '{tname or '?'}' is outside the supported schema."

        if talias:
            alias_to_table[talias] = tname
        alias_to_table[tname] = tname

        left_candidates = list(referenced_tables)
        referenced_tables.append(tname)
        tables.append(
            {
                "name": tname,
                "alias": talias,
                "role": role,
                "join_type": join_type,
            }
        )

        if role == "JOIN":
            if on_idx is not None:
                on_text = " ".join(t.value for t in seg_tokens[on_idx + 1 :]).strip()
                pending_joins.append(
                    (join_type, left_candidates, tname, talias, on_text, None)
                )
            elif using_idx is not None:
                using_text = " ".join(t.value for t in seg_tokens[using_idx + 1 :]).strip()
                pending_joins.append(
                    (join_type, left_candidates, tname, talias, None, using_text)
                )
            else:
                pending_joins.append(
                    (join_type, left_candidates, tname, talias, None, None)
                )

    joins = []
    for join_type, left_candidates, right_t, right_alias, on_text, using_text in pending_joins:
        if on_text:
            parsed_ons = _parse_join_on_condition(
                on_text, left_candidates, right_t, right_alias, alias_to_table, referenced_tables, schema
            )
            for pj in parsed_ons:
                pj["join_type"] = join_type
                joins.append(pj)
            if not parsed_ons and left_candidates:
                joins.append(
                    {
                        "join_type": join_type,
                        "left_table": left_candidates[-1],
                        "left_column": None,
                        "right_table": right_t,
                        "right_column": None,
                        "condition": on_text,
                        "relationship": on_text,
                    }
                )
        elif using_text:
            col = _strip_quotes(using_text.strip("() ")).lower()
            left_t = next(
                (t for t in left_candidates if col in schema.get(t, {}).get("columns", [])),
                left_candidates[-1] if left_candidates else None,
            )
            joins.append(
                {
                    "join_type": join_type,
                    "left_table": left_t,
                    "left_column": col,
                    "right_table": right_t,
                    "right_column": col,
                    "condition": f"USING ({col})",
                    "relationship": f"{left_t}.{col} = {right_t}.{col}" if left_t else col,
                }
            )
        else:
            joins.append(
                {
                    "join_type": join_type,
                    "left_table": left_candidates[-1] if left_candidates else None,
                    "left_column": None,
                    "right_table": right_t,
                    "right_column": None,
                    "condition": "CROSS JOIN",
                    "relationship": f"{left_candidates[-1]} × {right_t}" if left_candidates else right_t,
                }
            )

    return tables, joins, alias_to_table, None


def _extract_col_refs_from_expr(
    expr: str,
    alias_to_table: dict[str, str],
    referenced_tables: list[str],
    schema: dict,
) -> list[tuple[str | None, str]]:
    """Find schema column references inside a SQL expression string."""
    # Remove single-quoted string literals so words inside strings aren't matched
    cleaned = re.sub(r"'([^']|'')*'", " ", expr)
    refs = []
    seen = set()

    # Qualified refs first: alias.col
    for m in re.finditer(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*\.\s*([a-zA-Z_][a-zA-Z0-9_]*)\b", cleaned):
        prefix = m.group(1).lower()
        col = m.group(2).lower()
        table = alias_to_table.get(prefix)
        if table and col in schema.get(table, {}).get("columns", []):
            key = (table, col)
            if key not in seen:
                seen.add(key)
                refs.append(key)

    # Remove qualified refs before scanning unqualified column names
    unqual_text = re.sub(r"\b[a-zA-Z_][a-zA-Z0-9_]*\s*\.\s*[a-zA-Z_][a-zA-Z0-9_]*\b", " ", cleaned)
    # Remove SQL function names before identifier check (word followed by '(')
    unqual_text = re.sub(r"\b[a-zA-Z_][a-zA-Z0-9_]*\s*\(", " (", unqual_text)

    all_schema_cols = {
        col
        for t in referenced_tables
        for col in schema.get(t, {}).get("columns", [])
    }

    for m in re.finditer(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b", unqual_text):
        ident = m.group(1).lower()
        if ident in all_schema_cols:
            table, col = _resolve_col_ref(ident, alias_to_table, referenced_tables, schema)
            key = (table, col)
            if key not in seen:
                seen.add(key)
                refs.append(key)

    return refs


def _parse_select_items(
    tokens: list,
    alias_to_table: dict[str, str],
    referenced_tables: list[str],
    schema: dict,
    result_columns: list[str] | None,
) -> tuple[list[dict], bool]:
    """Parse SELECT projection list into structured column descriptors."""
    select_idx = None
    from_idx = None
    for idx, tok in enumerate(tokens):
        if tok.ttype in (T.Keyword.DML, T.Keyword) and _normalize_kw(tok.value) == "SELECT" and select_idx is None:
            select_idx = idx
        elif tok.ttype in T.Keyword and _normalize_kw(tok.value) == "FROM" and select_idx is not None:
            from_idx = idx
            break

    if select_idx is None or from_idx is None:
        return [], False

    proj_tokens = tokens[select_idx + 1 : from_idx]
    distinct = False
    filtered_proj = []
    for tok in proj_tokens:
        if tok.ttype in T.Keyword and _normalize_kw(tok.value) == "DISTINCT":
            distinct = True
            continue
        if tok.ttype in T.Keyword and _normalize_kw(tok.value) == "ALL":
            continue
        filtered_proj.append(tok)

    raw_items = []
    if len(filtered_proj) == 1 and isinstance(filtered_proj[0], IdentifierList):
        raw_items = list(filtered_proj[0].get_identifiers())
    else:
        # Join tokens if needed or split on commas at top level
        buf = []
        for tok in filtered_proj:
            if isinstance(tok, IdentifierList):
                raw_items.extend(list(tok.get_identifiers()))
            elif tok.ttype is T.Punctuation and tok.value == ",":
                if buf:
                    raw_items.append(buf)
                    buf = []
            else:
                buf.append(tok)
        if buf:
            raw_items.append(buf[0] if len(buf) == 1 else buf)

    select_items = []
    for idx, item in enumerate(raw_items):
        if isinstance(item, list):
            raw_str = " ".join(t.value for t in item).strip()
            item_obj = None
        else:
            raw_str = item.value.strip()
            item_obj = item

        # Extract alias if present
        alias = None
        expr_str = raw_str
        if isinstance(item_obj, Identifier):
            alias_candidate = item_obj.get_alias()
            if alias_candidate:
                alias = _strip_quotes(alias_candidate)
                # Strip trailing `AS alias` or `alias`
                m_as = re.match(r"^(.*?)\s+AS\s+[`\"\[]?" + re.escape(alias_candidate) + r"[`\"\]]?\s*$", raw_str, re.IGNORECASE | re.DOTALL)
                if m_as:
                    expr_str = m_as.group(1).strip()
                else:
                    m_sp = re.match(r"^(.*?)\s+[`\"\[]?" + re.escape(alias_candidate) + r"[`\"\]]?\s*$", raw_str, re.DOTALL)
                    if m_sp:
                        expr_str = m_sp.group(1).strip()
        else:
            m_as = re.match(r"^(.*?)\s+AS\s+([`\"\[]?[a-zA-Z_][a-zA-Z0-9_]*[`\"\]]?)\s*$", raw_str, re.IGNORECASE | re.DOTALL)
            if m_as:
                expr_str = m_as.group(1).strip()
                alias = _strip_quotes(m_as.group(2))

        expr_clean = re.sub(r"\s*\.\s*", ".", expr_str).strip()

        # Wildcard handling (* or alias.*)
        if expr_clean == "*" or re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*\.\*$", expr_clean):
            if expr_clean == "*":
                target_tables = referenced_tables
            else:
                prefix = expr_clean.split(".", 1)[0].lower()
                t = alias_to_table.get(prefix)
                target_tables = [t] if t else []

            for t in target_tables:
                for col in schema.get(t, {}).get("columns", []):
                    select_items.append(
                        {
                            "raw": expr_clean,
                            "expression": f"{t}.{col}",
                            "alias": None,
                            "output_column": col,
                            "table": t,
                            "column": col,
                            "aggregate": None,
                            "is_wildcard": True,
                            "referenced_columns": [{"table": t, "column": col}],
                        }
                    )
            continue

        # Aggregate check
        aggregate = None
        m_agg = re.match(r"^([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", expr_clean)
        if m_agg and m_agg.group(1).upper() in _AGGREGATE_FUNCS:
            aggregate = m_agg.group(1).upper()

        refs = _extract_col_refs_from_expr(expr_clean, alias_to_table, referenced_tables, schema)
        primary_table = refs[0][0] if len(refs) == 1 else None
        primary_col = refs[0][1] if len(refs) == 1 else None

        output_col = alias
        if not output_col:
            if result_columns and idx < len(result_columns):
                output_col = result_columns[idx]
            elif primary_col:
                output_col = primary_col
            else:
                output_col = expr_clean

        select_items.append(
            {
                "raw": raw_str,
                "expression": expr_clean,
                "alias": alias,
                "output_column": output_col,
                "table": primary_table,
                "column": primary_col,
                "aggregate": aggregate,
                "is_wildcard": False,
                "referenced_columns": [
                    {"table": t, "column": c} for t, c in refs
                ],
            }
        )

    return select_items, distinct


def _split_where_conditions(where_body: str) -> list[tuple[str | None, str]]:
    """
    Split a WHERE body into [(connector, condition_text), ...] respecting
    quotes, parentheses, and BETWEEN ... AND ... expressions.
    """
    tokens = []
    i = 0
    n = len(where_body)
    depth = 0
    in_quote = None
    last_start = 0
    expect_between_and = False
    pending_connector = None

    while i < n:
        ch = where_body[i]
        if in_quote:
            if ch == in_quote:
                if i + 1 < n and where_body[i + 1] == in_quote:
                    i += 2
                    continue
                in_quote = None
            i += 1
            continue

        if ch in ("'", '"'):
            in_quote = ch
            i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            i += 1
            continue

        if depth == 0 and (ch.isalpha() or ch == "_"):
            j = i
            while j < n and (where_body[j].isalnum() or where_body[j] == "_"):
                j += 1
            word = where_body[i:j].upper()
            prev_ok = i == 0 or not (where_body[i - 1].isalnum() or where_body[i - 1] == "_")
            next_ok = j == n or not (where_body[j].isalnum() or where_body[j] == "_")

            if prev_ok and next_ok:
                if word == "BETWEEN":
                    expect_between_and = True
                elif word in ("AND", "OR"):
                    if word == "AND" and expect_between_and:
                        expect_between_and = False
                    else:
                        cond_text = where_body[last_start:i].strip()
                        if cond_text:
                            tokens.append((pending_connector, cond_text))
                        pending_connector = word
                        last_start = j
            i = j
            continue

        i += 1

    tail = where_body[last_start:].strip()
    if tail:
        tokens.append((pending_connector, tail))

    return tokens


def _parse_single_condition(
    connector: str | None,
    raw_cond: str,
    alias_to_table: dict[str, str],
    referenced_tables: list[str],
    schema: dict,
) -> dict:
    # Strip balanced outer parens for inspection while keeping raw
    stripped = raw_cond.strip()
    while stripped.startswith("(") and stripped.endswith(")"):
        # verify matching outer parens
        depth = 0
        balanced = True
        for idx, ch in enumerate(stripped):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(stripped) - 1:
                    balanced = False
                    break
        if balanced:
            stripped = stripped[1:-1].strip()
        else:
            break

    lhs = None
    operator = None
    value = None

    patterns = [
        (r"^(.+?)\s+(IS\s+NOT\s+NULL|IS\s+NULL)\s*$", True),
        (r"^(.+?)\s+(NOT\s+BETWEEN|BETWEEN)\s+(.+?)\s*$", False),
        (r"^(.+?)\s+(NOT\s+IN|IN)\s+(\(.+\))\s*$", False),
        (r"^(.+?)\s+(NOT\s+LIKE|LIKE|ILIKE)\s+(.+?)\s*$", False),
        (r"^(.+?)\s*(<=|>=|<>|!=|=|<|>)\s*(.+?)\s*$", False),
    ]

    for pat, unary in patterns:
        m = re.match(pat, stripped, re.IGNORECASE | re.DOTALL)
        if m:
            lhs = m.group(1).strip()
            operator = _normalize_kw(m.group(2))
            value = None if unary else m.group(3).strip()
            break

    table = None
    column = None
    if lhs:
        lhs_clean = re.sub(r"\s*\.\s*", ".", lhs)
        if re.match(r"^[`\"\[]?[a-zA-Z_][a-zA-Z0-9_]*[`\"\]]?(?:\.[`\"\[]?[a-zA-Z_][a-zA-Z0-9_]*[`\"\]]?)?$", lhs_clean):
            table, column = _resolve_col_ref(lhs_clean, alias_to_table, referenced_tables, schema)
        else:
            refs = _extract_col_refs_from_expr(lhs_clean, alias_to_table, referenced_tables, schema)
            if refs:
                table, column = refs[0]

    return {
        "raw": raw_cond.strip(),
        "connector": connector,
        "lhs": lhs,
        "table": table,
        "column": column,
        "operator": operator,
        "value": value,
    }


def _parse_where_clause(
    tokens: list,
    alias_to_table: dict[str, str],
    referenced_tables: list[str],
    schema: dict,
) -> list[dict]:
    where_tok = next((t for t in tokens if isinstance(t, Where)), None)
    if where_tok is None:
        return []

    raw_where = where_tok.value.strip()
    # Strip leading WHERE keyword
    raw_body = re.sub(r"^WHERE\b", "", raw_where, count=1, flags=re.IGNORECASE).strip()
    if not raw_body:
        return []

    parts = _split_where_conditions(raw_body)
    return [
        _parse_single_condition(conn, cond, alias_to_table, referenced_tables, schema)
        for conn, cond in parts
    ]


def _parse_trailing_clauses(
    tokens: list,
    alias_to_table: dict[str, str],
    referenced_tables: list[str],
    schema: dict,
) -> dict:
    """Extract GROUP BY, HAVING, ORDER BY, and LIMIT clauses."""
    clauses = {"group_by": [], "having": None, "order_by": [], "limit": None}

    # Gather text per trailing keyword
    active = None
    buffers = {"GROUP BY": [], "HAVING": [], "ORDER BY": [], "LIMIT": []}

    in_trailing = False
    for tok in tokens:
        if isinstance(tok, Where):
            in_trailing = True
            active = None
            continue
        if tok.ttype in T.Keyword:
            norm = _normalize_kw(tok.value)
            if norm in buffers:
                in_trailing = True
                active = norm
                continue
        if in_trailing and active:
            buffers[active].append(tok.value)

    group_text = " ".join(buffers["GROUP BY"]).strip()
    if group_text:
        for item in group_text.split(","):
            item_clean = re.sub(r"\s*\.\s*", ".", item.strip())
            t, c = _resolve_col_ref(item_clean, alias_to_table, referenced_tables, schema)
            clauses["group_by"].append({"raw": item.strip(), "table": t, "column": c})

    having_text = " ".join(buffers["HAVING"]).strip()
    if having_text:
        clauses["having"] = having_text

    order_text = " ".join(buffers["ORDER BY"]).strip()
    if order_text:
        for item in order_text.split(","):
            parts = item.strip().split()
            if not parts:
                continue
            direction = "ASC"
            col_expr = item.strip()
            if len(parts) >= 2 and parts[-1].upper() in ("ASC", "DESC"):
                direction = parts[-1].upper()
                col_expr = " ".join(parts[:-1]).strip()
            t, c = _resolve_col_ref(re.sub(r"\s*\.\s*", ".", col_expr), alias_to_table, referenced_tables, schema)
            clauses["order_by"].append(
                {"raw": item.strip(), "expression": col_expr, "direction": direction, "table": t, "column": c}
            )

    limit_text = " ".join(buffers["LIMIT"]).strip()
    if limit_text:
        m = re.match(r"^(\d+)", limit_text)
        clauses["limit"] = int(m.group(1)) if m else limit_text

    return clauses


def _build_execution_steps(
    tables: list[dict],
    joins: list[dict],
    conditions: list[dict],
    select_items: list[dict],
    trailing: dict,
    row_count: int,
) -> list[dict]:
    """Build dynamic step-by-step execution descriptors matching the actual SQL."""
    from_tables = [t["name"] for t in tables if t["role"] == "FROM"]
    steps = [
        {
            "step": 1,
            "key": "tables",
            "title": "Table Identification",
            "detail": f"Load {', '.join(from_tables)}" if from_tables else "Identify source tables",
            "active": True,
        }
    ]

    if joins:
        join_desc = "; ".join(j["relationship"] for j in joins)
        steps.append(
            {
                "step": 2,
                "key": "joins",
                "title": "JOIN Tables",
                "detail": f"Combine records via {join_desc}",
                "active": True,
            }
        )
    else:
        steps.append(
            {
                "step": 2,
                "key": "joins",
                "title": "JOIN Check",
                "detail": "Single-table query — no JOIN required",
                "active": False,
            }
        )

    if conditions:
        cond_desc = " ".join(
            f"{c['connector'] + ' ' if c['connector'] else ''}{c['raw']}"
            for c in conditions
        )
        steps.append(
            {
                "step": 3,
                "key": "conditions",
                "title": "Filter Conditions",
                "detail": f"Apply WHERE {cond_desc}",
                "active": True,
            }
        )
    else:
        steps.append(
            {
                "step": 3,
                "key": "conditions",
                "title": "Filter Conditions",
                "detail": "No WHERE filter — all rows pass",
                "active": False,
            }
        )

    proj_names = [item["output_column"] for item in select_items]
    has_agg = any(item["aggregate"] for item in select_items) or bool(trailing["group_by"])
    agg_note = []
    if trailing["group_by"]:
        agg_note.append("GROUP BY " + ", ".join(g["raw"] for g in trailing["group_by"]))
    elif has_agg:
        agg_note.append("Aggregate values")
    if trailing["order_by"]:
        agg_note.append("ORDER BY " + ", ".join(o["raw"] for o in trailing["order_by"]))
    if trailing["limit"] is not None:
        agg_note.append(f"LIMIT {trailing['limit']}")

    step4_detail = f"Project {', '.join(proj_names)}" if proj_names else "Project columns"
    if agg_note:
        step4_detail += f" ({' · '.join(agg_note)})"

    steps.append(
        {
            "step": 4,
            "key": "columns",
            "title": "Column Projection",
            "detail": step4_detail,
            "active": True,
        }
    )

    steps.append(
        {
            "step": 5,
            "key": "results",
            "title": "Final Results",
            "detail": f"Returned {row_count} matching {'row' if row_count == 1 else 'rows'}",
            "active": True,
        }
    )

    return steps


def analyze_sql_for_visualization(
    sql: str,
    columns: list[str] | None = None,
    rows: list[list] | None = None,
    response_time_ms: float | None = None,
) -> dict:
    """
    Parse an executed SQL query dynamically against the Django schema and attach
    structured metadata for the Live Schema & SQL Query Execution Visualizer.
    """
    schema = get_schema_metadata()
    sql_clean = (sql or "").strip().rstrip(";").strip()
    row_list = rows or []
    col_list = columns or []

    if not sql_clean:
        return {
            "supported": False,
            "sql": sql or "",
            "unsupported_reason": "No SQL query was provided.",
            "schema": schema,
            "row_count": len(row_list),
            "columns": col_list,
            "response_time_ms": response_time_ms,
        }

    parsed_stmts = [s for s in sqlparse.parse(sql_clean) if s.value.strip()]
    if len(parsed_stmts) != 1:
        return {
            "supported": False,
            "sql": sql_clean,
            "unsupported_reason": "Only single SQL SELECT statements can be visualized.",
            "schema": schema,
            "row_count": len(row_list),
            "columns": col_list,
            "response_time_ms": response_time_ms,
        }

    stmt = parsed_stmts[0]
    unsupported = _detect_unsupported_sql(stmt)
    if unsupported:
        return {
            "supported": False,
            "sql": sql_clean,
            "unsupported_reason": unsupported,
            "schema": schema,
            "row_count": len(row_list),
            "columns": col_list,
            "response_time_ms": response_time_ms,
        }

    top_tokens = _split_top_level_tokens(stmt.tokens)
    tables, joins, alias_to_table, from_err = _parse_from_and_joins(top_tokens, schema)
    if from_err:
        return {
            "supported": False,
            "sql": sql_clean,
            "unsupported_reason": from_err,
            "schema": schema,
            "row_count": len(row_list),
            "columns": col_list,
            "response_time_ms": response_time_ms,
        }

    referenced_tables = [t["name"] for t in tables]
    select_items, distinct = _parse_select_items(
        top_tokens, alias_to_table, referenced_tables, schema, col_list
    )
    if not select_items:
        return {
            "supported": False,
            "sql": sql_clean,
            "unsupported_reason": "Could not identify selected columns for visualization.",
            "schema": schema,
            "row_count": len(row_list),
            "columns": col_list,
            "response_time_ms": response_time_ms,
        }

    conditions = _parse_where_clause(top_tokens, alias_to_table, referenced_tables, schema)
    trailing = _parse_trailing_clauses(top_tokens, alias_to_table, referenced_tables, schema)

    # Annotate each table card with its highlighted columns
    selected_by_table = {t: set() for t in referenced_tables}
    for item in select_items:
        for ref in item.get("referenced_columns", []):
            if ref["table"] in selected_by_table:
                selected_by_table[ref["table"]].add(ref["column"])

    join_cols_by_table = {t: set() for t in referenced_tables}
    for j in joins:
        if j.get("left_table") in join_cols_by_table and j.get("left_column"):
            join_cols_by_table[j["left_table"]].add(j["left_column"])
        if j.get("right_table") in join_cols_by_table and j.get("right_column"):
            join_cols_by_table[j["right_table"]].add(j["right_column"])

    cond_cols_by_table = {t: set() for t in referenced_tables}
    for c in conditions:
        if c.get("table") in cond_cols_by_table and c.get("column"):
            cond_cols_by_table[c["table"]].add(c["column"])

    enriched_tables = []
    seen_tables = set()
    for t in tables:
        tname = t["name"]
        if tname in seen_tables:
            continue
        seen_tables.add(tname)
        meta = schema[tname]
        enriched_tables.append(
            {
                "name": tname,
                "alias": t["alias"],
                "role": t["role"],
                "join_type": t["join_type"],
                "all_columns": meta["columns"],
                "primary_key": meta["primary_key"],
                "foreign_keys": meta["foreign_keys"],
                "selected_columns": [
                    col for col in meta["columns"] if col in selected_by_table[tname]
                ],
                "join_columns": [
                    col for col in meta["columns"] if col in join_cols_by_table[tname]
                ],
                "condition_columns": [
                    col for col in meta["columns"] if col in cond_cols_by_table[tname]
                ],
            }
        )

    execution_steps = _build_execution_steps(
        enriched_tables, joins, conditions, select_items, trailing, len(row_list)
    )

    return {
        "supported": True,
        "sql": sql_clean,
        "distinct": distinct,
        "tables": enriched_tables,
        "select_items": select_items,
        "conditions": conditions,
        "joins": joins,
        "group_by": trailing["group_by"],
        "having": trailing["having"],
        "order_by": trailing["order_by"],
        "limit": trailing["limit"],
        "execution_steps": execution_steps,
        "results_summary": {
            "columns": col_list,
            "row_count": len(row_list),
            "preview_rows": row_list[:10],
            "truncated": len(row_list) > 10,
            "response_time_ms": response_time_ms,
        },
        "schema": schema,
    }

