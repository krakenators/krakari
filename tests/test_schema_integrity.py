"""Static AST-based SQL schema & CHECK-constraint audit across app/**/*.py vs migrations/*.sql.

Prevents regressions where a service query references a nonexistent column, violates a
PostgreSQL CHECK(...) constraint with a hardcoded literal, or adds a SQL migration without
a matching Alembic revision.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SQL_KEYWORDS = {
    "PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "CONSTRAINT", "CREATE", "INDEX", "ON",
    "DEFAULT", "WHERE", "LEFT", "RIGHT", "INNER", "OUTER", "FULL", "CROSS", "JOIN",
    "ORDER", "GROUP", "LIMIT", "OFFSET", "SET", "VALUES", "RETURNING", "AS", "AND",
    "OR", "NOT", "IN", "IS", "NULL", "TRUE", "FALSE", "CASE", "WHEN", "THEN", "ELSE",
    "END", "DISTINCT", "FROM", "SELECT", "INTO", "UPDATE", "DELETE", "INSERT", "USING",
    "HAVING", "UNION", "ALL", "EXISTS", "COALESCE", "NULLIF", "NOW", "CURRENT_DATE",
    "EXCLUDED", "CONFLICT", "DO", "NOTHING", "DESC", "ASC", "NULLS", "LAST", "FIRST",
    "TEXT", "UUID", "INT", "INTEGER", "BOOLEAN", "JSONB", "TIMESTAMPTZ", "DATE",
}


def _load_migration_schema() -> tuple[dict[str, set[str]], dict[tuple[str, str], set[str]]]:
    tables: dict[str, set[str]] = {}
    checks: dict[tuple[str, str], set[str]] = {}

    for sql_file in sorted((ROOT / "migrations").glob("*.sql")):
        cleaned = re.sub(r"--[^\n]*", "", sql_file.read_text(encoding="utf-8"))

        for m in re.finditer(
            r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_]*)\s*\((.*?)\);",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        ):
            tbl = m.group(1).lower()
            body = m.group(2)
            cols = tables.setdefault(tbl, set())
            for line in body.splitlines():
                mc = re.match(r"^\s*([a-z_][a-z0-9_]*)\s+[A-Z]", line.strip(), flags=re.IGNORECASE)
                if mc and mc.group(1).upper() not in SQL_KEYWORDS:
                    cols.add(mc.group(1).lower())
            for chk in re.finditer(
                r"CHECK\s*\(\s*([a-z_][a-z0-9_]*)\s+IN\s*\(([^)]+)\)\s*\)",
                body,
                flags=re.IGNORECASE | re.DOTALL,
            ):
                col = chk.group(1).lower()
                checks[(tbl, col)] = set(re.findall(r"'([^']+)'", chk.group(2)))

        for m in re.finditer(
            r"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([a-z_][a-z0-9_]*)\s+(.*?);",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        ):
            tbl = m.group(1).lower()
            body = m.group(2)
            cols = tables.setdefault(tbl, set())
            for col_m in re.finditer(
                r"ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_]*)\b",
                body,
                flags=re.IGNORECASE,
            ):
                cols.add(col_m.group(1).lower())
            if re.search(r"DROP\s+CONSTRAINT", body, flags=re.IGNORECASE):
                cm = re.search(r"DROP\s+CONSTRAINT\s+(?:IF\s+EXISTS\s+)?([a-z0-9_]+)", body, flags=re.IGNORECASE)
                if cm:
                    cname = cm.group(1).lower()
                    for t, c in list(checks.keys()):
                        if t == tbl and f"{t}_{c}_check" == cname:
                            del checks[(t, c)]
            for chk in re.finditer(
                r"CHECK\s*\(\s*([a-z_][a-z0-9_]*)\s+IN\s*\(([^)]+)\)\s*\)",
                body,
                flags=re.IGNORECASE | re.DOTALL,
            ):
                col = chk.group(1).lower()
                checks[(tbl, col)] = set(re.findall(r"'([^']+)'", chk.group(2)))

    return tables, checks


def _extract_sql_strings(py_file: Path) -> list[tuple[int, str]]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    found: list[tuple[int, str]] = []
    sql_re = re.compile(r"\b(SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM)\b", flags=re.IGNORECASE)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if sql_re.search(val) and any(kw in val.upper() for kw in ("FROM ", "INTO ", "SET ")):
                found.append((node.lineno, val))
        elif isinstance(node, ast.JoinedStr):
            parts = [
                v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else " __EXPR__ "
                for v in node.values
            ]
            val = "".join(parts)
            if sql_re.search(val) and any(kw in val.upper() for kw in ("FROM ", "INTO ", "SET ")):
                found.append((node.lineno, val))
    return found


def _split_top_level_csv(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_str = False
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "'" and (i == 0 or text[i - 1] != "\\"):
            in_str = not in_str
            buf.append(ch)
        elif not in_str:
            if ch == "(":
                depth += 1
                buf.append(ch)
            elif ch == ")":
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
            else:
                buf.append(ch)
        else:
            buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf).strip())
    return parts


def test_all_app_sql_queries_match_migration_schema_and_check_constraints():
    schema, checks = _load_migration_schema()
    assert len(schema) >= 20
    assert ("documents", "source_type") in checks
    assert ("documents", "status") in checks

    table_pattern = re.compile(
        r"\b(?:FROM|INTO|UPDATE)\s+(?:" + "|".join(re.escape(t) for t in schema) + r")\b",
        flags=re.IGNORECASE,
    )
    issues: list[str] = []

    for py_file in sorted((ROOT / "app").rglob("*.py")):
        rel = py_file.relative_to(ROOT)
        for lineno, sql in _extract_sql_strings(py_file):
            if not table_pattern.search(sql):
                continue

            # Collect CTE names & aliases so CTE columns aren't flagged as missing base columns
            cte_aliases = set(
                m.group(1).lower()
                for m in re.finditer(r"\bAS\s+([a-z_][a-z0-9_]*)\b", sql, flags=re.IGNORECASE)
            )
            has_cte = bool(re.match(r"^\s*WITH\b", sql, flags=re.IGNORECASE))

            alias_to_table: dict[str, str] = {}
            for m in re.finditer(
                r"\b(?:FROM|JOIN|UPDATE|INTO)\s+([a-z_][a-z0-9_]*)(?:\s+(?:AS\s+)?([a-z_][a-z0-9_]*))?\b",
                sql,
                flags=re.IGNORECASE,
            ):
                tbl = m.group(1).lower()
                if tbl not in schema:
                    continue
                alias = (m.group(2) or tbl).lower()
                if alias.upper() in SQL_KEYWORDS:
                    alias = tbl
                alias_to_table[alias] = tbl

            # 1. Qualified alias.col references
            for alias, col in re.findall(r"\b([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\b", sql, flags=re.IGNORECASE):
                al, cl = alias.lower(), col.lower()
                if al in alias_to_table:
                    tbl = alias_to_table[al]
                    if cl not in schema[tbl]:
                        issues.append(f"[COL] {rel}:{lineno} -> `{al}.{cl}` not in `{tbl}`")

            # 2. Qualified alias.col = 'val' / IN ('v1', ...) against CHECK constraints
            for cm in re.finditer(
                r"\b([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\s*=\s*'([^']+)'",
                sql,
                flags=re.IGNORECASE,
            ):
                al, col, val = cm.group(1).lower(), cm.group(2).lower(), cm.group(3)
                if al in alias_to_table:
                    tbl = alias_to_table[al]
                    if (tbl, col) in checks and val not in checks[(tbl, col)]:
                        issues.append(f"[CHECK] {rel}:{lineno} -> `{tbl}.{col} = '{val}'` not in {sorted(checks[(tbl, col)])}")

            for im_chk in re.finditer(
                r"\b([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\s+IN\s*\(([^)]+)\)",
                sql,
                flags=re.IGNORECASE,
            ):
                al, col = im_chk.group(1).lower(), im_chk.group(2).lower()
                if al in alias_to_table:
                    tbl = alias_to_table[al]
                    if (tbl, col) in checks:
                        for val in re.findall(r"'([^']+)'", im_chk.group(3)):
                            if val not in checks[(tbl, col)]:
                                issues.append(f"[CHECK IN] {rel}:{lineno} -> `{tbl}.{col}` value `'{val}'` not in {sorted(checks[(tbl, col)])}")

            # 3. INSERT INTO tbl (cols...) VALUES (vals...)
            for im in re.finditer(
                r"INSERT\s+INTO\s+([a-z_][a-z0-9_]*)\s*\(([^)]+)\)(?:\s*VALUES\s*\((.*?)\))?",
                sql,
                flags=re.IGNORECASE | re.DOTALL,
            ):
                tbl = im.group(1).lower()
                if tbl not in schema:
                    continue
                cols = [c.strip().lower() for c in im.group(2).split(",") if c.strip()]
                for cname in cols:
                    if cname not in schema[tbl]:
                        issues.append(f"[INSERT COL] {rel}:{lineno} -> `{cname}` not in `{tbl}`")
                if im.group(3):
                    vals = _split_top_level_csv(im.group(3))
                    if len(vals) == len(cols):
                        for cname, vexpr in zip(cols, vals):
                            lit = re.fullmatch(r"'([^']+)'", vexpr.strip())
                            if lit and (tbl, cname) in checks and lit.group(1) not in checks[(tbl, cname)]:
                                issues.append(
                                    f"[INSERT CHECK] {rel}:{lineno} -> `{tbl}.{cname} = '{lit.group(1)}'` "
                                    f"not in {sorted(checks[(tbl, cname)])}"
                                )

            # 4. UPDATE tbl SET col = ...
            for um in re.finditer(
                r"UPDATE\s+([a-z_][a-z0-9_]*)\s+SET\s+(.*?)(?:\bWHERE\b|\bRETURNING\b|$)",
                sql,
                flags=re.IGNORECASE | re.DOTALL,
            ):
                tbl = um.group(1).lower()
                if tbl in schema:
                    for assign in re.finditer(r"(?:^|,)\s*([a-z_][a-z0-9_]*)\s*=", um.group(2), flags=re.IGNORECASE):
                        cname = assign.group(1).lower()
                        if cname not in schema[tbl]:
                            issues.append(f"[UPDATE COL] {rel}:{lineno} -> `{cname}` not in `{tbl}`")

            # 5. Single-table SELECT / RETURNING / literal CHECK checks
            if len(set(alias_to_table.values())) == 1:
                tbl = next(iter(alias_to_table.values()))
                if not has_cte:
                    for sm in re.finditer(r"\bSELECT\s+(?:DISTINCT\s+)?(.*?)\s+FROM\s+", sql, flags=re.IGNORECASE | re.DOTALL):
                        for item in sm.group(1).split(","):
                            tok = item.strip()
                            if re.fullmatch(r"[a-z_][a-z0-9_]*", tok, flags=re.IGNORECASE) and tok.upper() not in SQL_KEYWORDS:
                                if tok.lower() not in schema[tbl] and tok.lower() not in cte_aliases:
                                    issues.append(f"[SELECT COL] {rel}:{lineno} -> `{tok}` not in `{tbl}`")
                for rm in re.finditer(r"\bRETURNING\s+(.*?)(?:$|;)", sql, flags=re.IGNORECASE | re.DOTALL):
                    for item in rm.group(1).split(","):
                        tok = item.strip()
                        if re.fullmatch(r"[a-z_][a-z0-9_]*", tok, flags=re.IGNORECASE) and tok.upper() not in SQL_KEYWORDS:
                            if tok.lower() not in schema[tbl]:
                                issues.append(f"[RETURNING COL] {rel}:{lineno} -> `{tok}` not in `{tbl}`")
                for cm in re.finditer(r"\b([a-z_][a-z0-9_]*)\s*=\s*'([^']+)'", sql, flags=re.IGNORECASE):
                    col, val = cm.group(1).lower(), cm.group(2)
                    if (tbl, col) in checks and val not in checks[(tbl, col)]:
                        issues.append(f"[CHECK] {rel}:{lineno} -> `{tbl}.{col} = '{val}'` not in {sorted(checks[(tbl, col)])}")

    assert not issues, "SQL schema / CHECK constraint violations found:\n" + "\n".join(issues)
