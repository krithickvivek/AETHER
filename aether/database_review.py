"""Database specialist: a read-only Reviewer capability for SQL schemas, migrations and the code that uses them.

It is not an agent of its own. The Reviewer calls it (review_files for generated projects, the EngineeringReviewer for a change to an imported
project) with the texts it has already read through the existing, workspace- or snapshot-bounded readers.

What it reads
  * .sql files: schema files (schema.sql, init.sql, ...) and migration folders (a folder named migrations/migrate/versions/..., or Flyway names
    like V2__add_x.sql; up.sql/down.sql pairs in a version folder are understood, down migrations are listed but not applied).
  * SQL written as string literals in Python: the CREATE TABLE a sqlite3 program runs, and its INSERT/UPDATE/SELECT/DELETE queries.
  * Database models: SQLAlchemy classes with __tablename__ (Column / mapped_column / Mapped[...]) and Django models with an explicit Meta.db_table.

What it never does: it never executes SQL, never opens or connects to a database, never imports or runs project code and never writes anything.
SQL is read by the small tokenizer and parser below, which understand the DDL subset that schemas are made of (CREATE/ALTER/DROP TABLE,
CREATE/DROP INDEX) and treat every other statement as text they do not interpret.

Each finding has a certainty:
  * confirmed  - the text itself shows the defect: applied as written, a statement fails or a reference points at nothing (a duplicate table, an
                 index on a column that does not exist, a foreign key to a missing table or column, a migration that uses a table only a later
                 migration creates, SQL that cannot be parsed because a parenthesis or quote is never closed).
  * warning    - very likely wrong, but it depends on something the files do not show (which database is used, which file is applied, data already present).
  * suggestion - worth improving, not wrong (a redundant index, a table whose only key is a UNIQUE constraint).
The Reviewer maps confirmed to severity "major" and warning/suggestion to "minor". A project with no database files is reported as state "none",
with no finding.
"""

import ast
import re
from collections import namedtuple
from dataclasses import dataclass, field
from pathlib import PurePosixPath

CONFIRMED, WARNING, SUGGESTION = "confirmed", "warning", "suggestion"
CERTAINTIES = (CONFIRMED, WARNING, SUGGESTION)
SEVERITY = {CONFIRMED: "major", WARNING: "minor", SUGGESTION: "minor"}
LABEL = {CONFIRMED: "Confirmed", WARNING: "Warning", SUGGESTION: "Suggestion"}
SCHEMA = 1

MAX_SQL_FILES = 200
MAX_PY_FILES = 400
MAX_TEXT_BYTES = 512_000
MAX_STATEMENTS = 20_000
MAX_FINDINGS = 80
MAX_SUMMARY_TABLES = 200
MAX_SUMMARY_COLUMNS = 100
MAX_QUERY_CHARS = 20_000

MIGRATION_DIRS = {"migrations", "migration", "migrate", "db_migrations", "sql_migrations", "schema_migrations", "changesets", "flyway", "versions"}
_OTHER_SCHEMAS_OK = {"main", "public", "dbo", "temp"}   # qualifiers that still name the project's own tables
_SYSTEM_TABLES = re.compile(r"^(?:sqlite_\w+|pg_\w+|information_schema|dual|generate_series|json_each|json_tree|unnest|values|lateral)$", re.I)
_PY_MARKERS = re.compile(r"__tablename__|db_table|mapped_column|Column\(|\b(?:CREATE|ALTER|INSERT|UPDATE|SELECT|DELETE)\b", re.I)
_SQL_START = re.compile(r"^\s*(?:CREATE|ALTER|DROP|INSERT|REPLACE|UPDATE|DELETE|SELECT|WITH|PRAGMA)\b")   # upper case: how code writes SQL
_SQL_LOWER = re.compile(r"^\s*(?:insert\s+(?:or\s+\w+\s+)?into\s+\w+\s*\(|update\s+\w+\s+set\s+\w+\s*=|delete\s+from\s+\w+\s*(?:where\b|$)|"
                        r"select\s+[\w\s,.*()]+?\s+from\s+\w+\s*(?:where\b|join\b|order\b|group\b|limit\b|$)|create\s+(?:table|unique\s+index|index)\s+(?:if\s+not\s+exists\s+)?\w+\s*(?:\(|on\b)|"
                        r"alter\s+table\s+\w+\s+(?:add|drop|rename)\b)", re.I)
_FROM_FUNCTIONS = {"EXTRACT", "SUBSTRING", "SUBSTR", "TRIM", "POSITION", "OVERLAY", "CAST"}
_DDL_START = re.compile(r"^\s*(?:CREATE|ALTER|DROP)\s", re.I)
_QUERY_START = re.compile(r"^\s*(?:INSERT|REPLACE|UPDATE|DELETE|SELECT|WITH)\b", re.I)
_VERSION = re.compile(r"^[Vv]?(\d+(?:[._]\d+)*)(?=__|[_\-.]|$)")
_FLYWAY = re.compile(r"^[VvUu]\d+(?:[._]\d+)*__")

# words that end a column's type and start its constraints
_COL_KEYWORDS = {"CONSTRAINT", "PRIMARY", "NOT", "NULL", "UNIQUE", "DEFAULT", "REFERENCES", "CHECK", "COLLATE", "GENERATED", "AUTOINCREMENT",
                 "AUTO_INCREMENT", "AS", "ON", "COMMENT", "IDENTITY", "CHARACTER", "UNSIGNED_NOT_A_TYPE"}
_TABLE_CONSTRAINTS = {"CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "KEY", "INDEX", "FULLTEXT", "SPATIAL", "EXCLUDE"}
_STATEMENT_WORDS = {"CREATE", "ALTER", "DROP", "INSERT", "UPDATE", "DELETE", "PRAGMA", "BEGIN", "COMMIT", "SELECT", "REPLACE", "WITH", "GRANT"}

_FAMILIES = (
    ("integer", re.compile(r"\b(?:INT|INTEGER|BIGINT|SMALLINT|TINYINT|MEDIUMINT|SERIAL|BIGSERIAL|SMALLSERIAL|INT2|INT4|INT8)\b")),
    ("uuid", re.compile(r"\bUUID\b")),
    ("text", re.compile(r"\b(?:TEXT|CHAR|VARCHAR|NCHAR|NVARCHAR|CLOB|STRING|CITEXT|CHARACTER)\b")),
    ("real", re.compile(r"\b(?:REAL|FLOAT|DOUBLE|NUMERIC|DECIMAL|FLOAT4|FLOAT8)\b")),
    ("blob", re.compile(r"\b(?:BLOB|BYTEA|BINARY|VARBINARY)\b")),
    ("boolean", re.compile(r"\b(?:BOOL|BOOLEAN)\b")),
    ("time", re.compile(r"\b(?:DATE|TIME|TIMESTAMP|TIMESTAMPTZ|DATETIME|INTERVAL)\b")),
)

Tok = namedtuple("Tok", "kind value line")   # kind: word | ident (quoted) | string | number | punct


# ------------------------------------------------------------------------------------------------ data

@dataclass
class DbFinding:
    certainty: str
    rule: str
    path: str
    line: int | None
    message: str
    recommendation: str
    subject: str = ""          # a line-independent key (rule + what it is about), used to tell new findings from old ones

    def key(self) -> tuple:
        return (self.rule, self.path, self.subject or self.message)


@dataclass
class Column:
    name: str
    type: str
    line: int
    primary: bool = False
    not_null: bool = False
    unique: bool = False
    has_default: bool = False
    autoincrement: str = ""            # "", "AUTOINCREMENT" (SQLite) or "AUTO_INCREMENT" (MySQL)
    references: tuple | None = None   # (qualifier, table, [columns] or None)


@dataclass
class ForeignKey:
    columns: list
    qualifier: str
    table: str
    ref_columns: list | None
    line: int


@dataclass
class Table:
    name: str
    qualifier: str
    path: str
    line: int
    columns: dict | None = field(default_factory=dict)   # None: CREATE TABLE ... AS SELECT, the columns are not known
    primary_key: list = field(default_factory=list)
    uniques: list = field(default_factory=list)
    foreign_keys: list = field(default_factory=list)
    inline_indexes: list = field(default_factory=list)   # MySQL KEY/INDEX inside CREATE TABLE
    if_not_exists: bool = False
    without_rowid: bool = False
    origin: str = "schema"       # schema | migration | python

    def signature(self) -> tuple:
        if self.columns is None:
            return ("<as select>",)
        return tuple(sorted((n, re.sub(r"\s+", " ", c.type.upper())) for n, c in self.columns.items()))

    def keys(self) -> list:
        """Column lists that are unique: the primary key and every UNIQUE constraint."""
        out = [self.primary_key] if self.primary_key else []
        out += [u for u in self.uniques if u]
        if self.columns:
            out += [[n] for n, c in self.columns.items() if c.unique or c.primary]
        return out


@dataclass
class Index:
    name: str
    table: str
    columns: list          # lowercase names; None entries are expressions
    unique: bool
    path: str
    line: int
    if_not_exists: bool = False


@dataclass
class Model:
    name: str
    table: str
    path: str
    line: int
    kind: str                       # sqlalchemy | django
    columns: dict = field(default_factory=dict)   # name -> {"line", "primary", "nullable", "fk": (table, column) | None}


@dataclass
class DatabaseReview:
    state: str                      # "none" | "analysed"
    findings: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    tables: dict = field(default_factory=dict, repr=False, compare=False)    # the final schema, for check_against_model
    indexes: list = field(default_factory=list, repr=False, compare=False)

    def counts(self) -> dict:
        return {c: sum(1 for f in self.findings if f.certainty == c) for c in CERTAINTIES}


# ------------------------------------------------------------------------------------------------ tokenizer

class SqlSyntaxError(ValueError):
    def __init__(self, line: int, message: str):
        super().__init__(message)
        self.line = line


_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_NUMBER = re.compile(r"\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")
_DOLLAR = re.compile(r"\$([A-Za-z_]\w*)?\$")


def tokenize(text: str, first_line: int = 1) -> list:
    """Tokens of SQL text. Comments are dropped. Raises SqlSyntaxError for a quote or comment that is never closed."""
    toks, i, n, line = [], 0, len(text), first_line
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
        elif c.isspace():
            i += 1
        elif text.startswith("--", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise SqlSyntaxError(line, "a /* comment is never closed")
            line += text.count("\n", i, j)
            i = j + 2
        elif c in "'\"`" or (c == "[" and i + 1 < n and text[i + 1] not in "]0123456789"):
            close = "]" if c == "[" else c
            j, parts = i + 1, []
            while True:
                k = text.find(close, j)
                if k < 0:
                    raise SqlSyntaxError(line, f"a {'string' if c == chr(39) else 'quoted name'} opened with {c} is never closed")
                if close != "]" and text.startswith(close * 2, k):
                    parts.append(text[j:k + 1])
                    j = k + 2
                    continue
                parts.append(text[j:k])
                break
            toks.append(Tok("string" if c == "'" else "ident", "".join(parts), line))
            line += text.count("\n", i, k)
            i = k + 1
        elif c == "$" and _DOLLAR.match(text, i):
            tag = _DOLLAR.match(text, i).group(0)
            k = text.find(tag, i + len(tag))
            if k < 0:
                raise SqlSyntaxError(line, f"a {tag} quoted body is never closed")
            toks.append(Tok("string", text[i + len(tag):k], line))
            line += text.count("\n", i, k)
            i = k + len(tag)
        elif _WORD.match(text, i):
            m = _WORD.match(text, i)
            toks.append(Tok("word", m.group(0), line))
            i = m.end()
        elif _NUMBER.match(text, i):
            m = _NUMBER.match(text, i)
            toks.append(Tok("number", m.group(0), line))
            i = m.end()
        else:
            toks.append(Tok("punct", c, line))
            i += 1
    return toks


def _is(tok, *words) -> bool:
    return tok is not None and tok.kind == "word" and tok.value.upper() in words


def split_statements(toks: list) -> tuple[list, list]:
    """(statements, errors). A statement is a list of tokens (without the ';'). errors: (line, message) for statements whose parentheses
    do not balance; such a statement is returned as None in its place so callers skip it."""
    out, errors, cur, depth, broken = [], [], [], 0, None
    i, n = 0, len(toks)

    def in_trigger_body() -> bool:
        return (len(cur) > 2 and _is(cur[0], "CREATE") and any(_is(t, "TRIGGER") for t in cur[1:4])
                and any(_is(t, "BEGIN") for t in cur) and not _is(cur[-1], "END"))

    while i < n:
        t = toks[i]
        if t.kind == "punct" and t.value == "(":
            depth += 1
        elif t.kind == "punct" and t.value == ")":
            depth -= 1
            if depth < 0 and broken is None:
                broken = (t.line, "a closing parenthesis has no matching opening one")
                depth = 0
        elif t.kind == "punct" and t.value == ";":
            ends = depth == 0 and not in_trigger_body()
            if depth > 0 and (i + 1 >= n or _is(toks[i + 1], *_STATEMENT_WORDS)):   # recover: the next statement starts here
                broken = broken or (cur[0].line if cur else t.line, "a parenthesis opened in this statement is never closed")
                ends = True
            if ends:
                if cur:
                    out.append(None if broken else cur)
                    if broken:
                        errors.append(broken)
                cur, depth, broken = [], 0, None
                i += 1
                continue
        cur.append(t)
        i += 1
    if cur:
        if depth > 0 and broken is None:
            broken = (cur[0].line, "a parenthesis opened in this statement is never closed")
        out.append(None if broken else cur)
        if broken:
            errors.append(broken)
    return out, errors


# ------------------------------------------------------------------------------------------------ parser

class _Cur:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self, k=0):
        j = self.i + k
        return self.t[j] if 0 <= j < len(self.t) else None

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def accept(self, *words):
        return self.take() if _is(self.peek(), *words) else None

    def accept_seq(self, *words) -> bool:
        if all(_is(self.peek(k), w) for k, w in enumerate(words)):
            self.i += len(words)
            return True
        return False

    def punct(self, value) -> bool:
        tok = self.peek()
        return tok is not None and tok.kind == "punct" and tok.value == value

    def name(self):
        """A possibly qualified name: (qualifier, name), both lowercase; None when there is no name here."""
        tok = self.peek()
        if tok is None or tok.kind not in ("word", "ident", "string"):
            return None
        parts = [self.take().value]
        while self.punct(".") and self.peek(1) is not None and self.peek(1).kind in ("word", "ident"):
            self.take()
            parts.append(self.take().value)
        return (parts[-2].lower() if len(parts) > 1 else "", parts[-1].lower())

    def group(self):
        """At '(': the comma-separated elements inside, as token lists; the cursor moves past ')'. None when not at '('."""
        if not self.punct("("):
            return None
        self.take()
        elements, cur, depth = [], [], 0
        while self.peek() is not None:
            tok = self.take()
            if tok.kind == "punct" and tok.value == "(":
                depth += 1
            elif tok.kind == "punct" and tok.value == ")":
                if depth == 0:
                    if cur:
                        elements.append(cur)
                    return elements
                depth -= 1
            elif tok.kind == "punct" and tok.value == "," and depth == 0:
                elements.append(cur)
                cur = []
                continue
            cur.append(tok)
        return elements

    def skip_group(self):
        if self.punct("("):
            self.group()


def _column_names(elements) -> list:
    """Column names in a key list; an element that is an expression gives None."""
    out = []
    for el in elements or []:
        words = [t for t in el if not _is(t, "ASC", "DESC", "COLLATE", "NOCASE", "BINARY", "RTRIM")]
        if words and words[0].kind in ("word", "ident") and (len(words) == 1 or (len(words) == 2 and words[1].kind == "number")):
            out.append(words[0].value.lower())
        else:
            out.append(None)
    return out


def _references(cur: _Cur):
    """After REFERENCES: (qualifier, table, columns or None)."""
    name = cur.name()
    if name is None:
        return None
    cols = _column_names(cur.group()) if cur.punct("(") else None
    return (name[0], name[1], cols)


def _parse_column(el: list, path: str):
    cur = _Cur(el)
    first = cur.take()
    col = Column(name=first.value.lower(), type="", line=first.line)
    type_parts = []
    while cur.peek() is not None and not _is(cur.peek(), *_COL_KEYWORDS):
        tok = cur.take()
        if tok.kind == "punct" and tok.value == "(":
            cur.i -= 1
            inner = cur.group() or []
            type_parts[-1:] = [(type_parts[-1] if type_parts else "") + "(" + ",".join("".join(t.value for t in e) for e in inner) + ")"]
            continue
        type_parts.append(tok.value)
    col.type = " ".join(type_parts)
    if re.search(r"\b(?:SERIAL|BIGSERIAL|SMALLSERIAL)\b", col.type, re.I):
        col.has_default = col.not_null = True
    while cur.peek() is not None:
        tok = cur.take()
        if _is(tok, "CONSTRAINT"):
            cur.name()
        elif _is(tok, "PRIMARY") and cur.accept("KEY"):
            col.primary = True
            cur.accept("ASC", "DESC")
        elif _is(tok, "NOT") and cur.accept("NULL"):
            col.not_null = True
        elif _is(tok, "UNIQUE"):
            col.unique = True
        elif _is(tok, "DEFAULT"):
            col.has_default = True
            cur.skip_group() if cur.punct("(") else cur.take()
        elif _is(tok, "AUTOINCREMENT", "AUTO_INCREMENT"):
            col.autoincrement, col.has_default = tok.value.upper(), True
        elif _is(tok, "GENERATED", "IDENTITY") or (_is(tok, "AS") and cur.punct("(")):
            col.has_default = True
        elif _is(tok, "REFERENCES"):
            col.references = _references(cur)
        elif _is(tok, "CHECK"):
            cur.skip_group()
    if col.primary and re.fullmatch(r"\s*INTEGER\s*", col.type, re.I):
        col.has_default = True   # INTEGER PRIMARY KEY is the rowid in SQLite (and gets a value when none is given)
    return col


def _is_table_constraint(el: list) -> bool:
    """Whether an entry of a CREATE TABLE list is a table constraint rather than a column. A column may be called key or index
    (`key TEXT`), so KEY/INDEX count as a constraint only in MySQL's `KEY name (cols)` / `KEY (cols)` form."""
    head = el[0]
    if head.kind != "word" or head.value.upper() not in _TABLE_CONSTRAINTS:
        return False
    if head.value.upper() in ("KEY", "INDEX", "FULLTEXT", "SPATIAL"):
        nxt = el[1] if len(el) > 1 else None
        if nxt is not None and nxt.kind == "punct" and nxt.value == "(":
            return True
        return (len(el) > 2 and nxt.kind in ("word", "ident") and _families(nxt.value) is None
                and el[2].kind == "punct" and el[2].value == "(") or _is(nxt, "KEY", "INDEX")
    return True


def _parse_create_table(cur: _Cur, path: str, line: int, origin: str):
    """After CREATE [TEMP] TABLE. Returns (Table, problems) or (None, reason) when the statement is not understood."""
    if_not_exists = cur.accept_seq("IF", "NOT", "EXISTS")
    name = cur.name()
    if name is None:
        return None, "the table name could not be read"
    table = Table(name=name[1], qualifier=name[0], path=path, line=line, if_not_exists=if_not_exists, origin=origin)
    problems = []
    if cur.accept("AS"):
        table.columns = None
        return table, problems
    if not cur.punct("("):
        if cur.peek() is None:
            problems.append((CONFIRMED, "db-malformed-sql", line, f"CREATE TABLE {name[1]} has no column list, so it is not valid SQL.", "Add the column definitions in parentheses."))
            table.columns = None
            return table, problems
        return None, "CREATE TABLE in a form this reader does not interpret"
    elements = cur.group()
    declared_pk = 0
    for el in elements:
        if not el:
            problems.append((CONFIRMED, "db-malformed-sql", line, f"CREATE TABLE {name[1]} has an empty entry in its column list (two commas, or a comma before ')').",
                             "Remove the extra comma."))
            continue
        if _is_table_constraint(el):
            sub = _Cur(el)
            if sub.accept("CONSTRAINT"):
                sub.name()
            if sub.accept_seq("PRIMARY", "KEY"):
                declared_pk += 1
                table.primary_key = [c for c in _column_names(sub.group()) if c]
            elif sub.accept("UNIQUE"):
                sub.accept("KEY", "INDEX")
                if not sub.punct("("):
                    sub.name()
                table.uniques.append([c for c in _column_names(sub.group()) if c])
            elif sub.accept_seq("FOREIGN", "KEY"):
                cols = [c for c in _column_names(sub.group()) if c]
                if sub.accept("REFERENCES"):
                    ref = _references(sub)
                    if ref:
                        table.foreign_keys.append(ForeignKey(cols, ref[0], ref[1], ref[2], el[0].line))
            elif sub.accept("KEY", "INDEX", "FULLTEXT", "SPATIAL"):
                sub.accept("KEY", "INDEX")
                if not sub.punct("("):
                    sub.name()
                table.inline_indexes.append([c for c in _column_names(sub.group()) if c])
            continue   # CHECK / EXCLUDE: not interpreted
        col = _parse_column(el, path)
        if table.columns is not None and col.name in table.columns:
            problems.append((CONFIRMED, "db-duplicate-column", col.line, f"Column {col.name} is defined twice in table {name[1]}; the statement fails.",
                             "Remove or rename one of the two definitions."))
            continue
        table.columns[col.name] = col
        if col.primary:
            declared_pk += 1
            table.primary_key = [col.name]
        if col.references:
            table.foreign_keys.append(ForeignKey([col.name], *col.references, col.line))
    if declared_pk > 1:
        problems.append((CONFIRMED, "db-multiple-primary-keys", line, f"Table {name[1]} declares PRIMARY KEY {declared_pk} times; a table can have only one, so the statement fails.",
                         "Keep one PRIMARY KEY; for a key over several columns use PRIMARY KEY (a, b)."))
    while cur.peek() is not None:
        if cur.accept_seq("WITHOUT", "ROWID"):
            table.without_rowid = True
        else:
            cur.take()
    return table, problems


# an operation: (kind, line, data)
def parse_statement(toks: list, path: str, origin: str):
    """Returns (op or None, problems, unparsed_reason or None)."""
    cur = _Cur(toks)
    line = toks[0].line
    if cur.accept("CREATE"):
        cur.accept("OR") and cur.accept("REPLACE")
        cur.accept("TEMP", "TEMPORARY", "UNLOGGED", "GLOBAL", "LOCAL")
        cur.accept("TEMP", "TEMPORARY")
        if cur.accept("TABLE"):
            table, problems = _parse_create_table(cur, path, line, origin)
            if table is None:
                return None, [], problems
            return ("create_table", line, table), problems, None
        unique = bool(cur.accept("UNIQUE"))
        cur.accept("FULLTEXT", "SPATIAL")
        if cur.accept("INDEX"):
            cur.accept("CONCURRENTLY")
            ine = cur.accept_seq("IF", "NOT", "EXISTS")
            name = None if _is(cur.peek(), "ON") else cur.name()
            if not cur.accept("ON"):
                return None, [], "CREATE INDEX without ON"
            cur.accept("ONLY")
            target = cur.name()
            if cur.accept("USING"):
                cur.take()
            cols = _column_names(cur.group()) if cur.punct("(") else None
            if target is None or cols is None:
                return None, [], "CREATE INDEX in a form this reader does not interpret"
            return ("create_index", line, Index(name=(name[1] if name else f"<unnamed index on {target[1]}>"), table=target[1], columns=cols,
                                                unique=unique, path=path, line=line, if_not_exists=ine)), [], None
        return ("other", line, None), [], None
    if cur.accept("ALTER"):
        if not cur.accept("TABLE"):
            return ("other", line, None), [], None
        cur.accept_seq("IF", "EXISTS")
        cur.accept("ONLY")
        target = cur.name()
        if target is None:
            return None, [], "ALTER TABLE without a table name"
        actions, part, depth = [], [], 0
        for tok in toks[cur.i:]:
            if tok.kind == "punct" and tok.value in "()":
                depth += 1 if tok.value == "(" else -1
            if tok.kind == "punct" and tok.value == "," and depth == 0:
                actions.append(part)
                part = []
                continue
            part.append(tok)
        if part:
            actions.append(part)
        parsed = []
        for act in actions:
            a = _Cur(act)
            if a.accept("ADD"):
                if _is(a.peek(), "CONSTRAINT", "PRIMARY", "FOREIGN", "UNIQUE", "CHECK", "INDEX", "KEY"):
                    holder, problems = _parse_create_table(_Cur([Tok("word", "x", line), Tok("punct", "(", line)] + act[1:] + [Tok("punct", ")", line)]), path, line, origin)
                    if holder is not None:
                        parsed.append(("add_constraint", holder))
                    continue
                a.accept("COLUMN")
                ine = a.accept_seq("IF", "NOT", "EXISTS")
                rest = act[a.i:]
                if not rest:
                    return None, [], "ALTER TABLE ADD without a column"
                parsed.append(("add_column", _parse_column(rest, path), ine))
            elif a.accept("DROP"):
                if a.accept("CONSTRAINT", "INDEX", "KEY") or a.accept_seq("PRIMARY", "KEY") or a.accept_seq("FOREIGN", "KEY"):
                    parsed.append(("other",))
                    continue
                a.accept("COLUMN")
                ie = a.accept_seq("IF", "EXISTS")
                col = a.name()
                if col:
                    parsed.append(("drop_column", col[1], ie, act[0].line))
            elif a.accept("RENAME"):
                if a.accept("TO") or a.accept("AS"):
                    new = a.name()
                    if new:
                        parsed.append(("rename_table", new[1]))
                else:
                    a.accept("COLUMN")
                    old = a.name()
                    if old and a.accept("TO"):
                        new = a.name()
                        if new:
                            parsed.append(("rename_column", old[1], new[1], act[0].line))
            else:
                parsed.append(("other",))
        return ("alter", line, (target, parsed)), [], None
    if cur.accept("DROP"):
        if cur.accept("TABLE"):
            ie = cur.accept_seq("IF", "EXISTS")
            names = []
            while True:
                name = cur.name()
                if name is None:
                    break
                names.append(name)
                if not cur.punct(","):
                    break
                cur.take()
            return ("drop_table", line, (names, ie)), [], None
        if cur.accept("INDEX"):
            cur.accept("CONCURRENTLY")
            ie = cur.accept_seq("IF", "EXISTS")
            name = cur.name()
            return ("drop_index", line, ((name[1] if name else ""), ie)), [], None
        return ("other", line, None), [], None
    query = parse_query(toks)
    if query:
        return ("query", line, query), [], None
    return ("other", line, None), [], None


def parse_query(toks: list) -> dict | None:
    """Tables and written columns of an INSERT/UPDATE/DELETE/SELECT: {"verb", "tables": [(name, line)], "insert": (table, [cols], line) | None,
    "update": (table, [cols], line) | None}. None for anything else."""
    if not toks or not _is(toks[0], "INSERT", "REPLACE", "UPDATE", "DELETE", "SELECT", "WITH"):
        return None
    ctes, tables, insert, update = set(), [], None, None
    cur = _Cur(toks)
    if cur.accept("WITH"):
        cur.accept("RECURSIVE")
        while True:
            name = cur.name()
            if name is None:
                break
            ctes.add(name[1])
            cur.skip_group()
            if not cur.accept("AS"):
                break
            cur.accept("NOT")
            cur.accept("MATERIALIZED")
            cur.skip_group()
            if not cur.punct(","):
                break
            cur.take()
    verb = (cur.peek().value.upper() if cur.peek() is not None and cur.peek().kind == "word" else "")
    openers, inside = [], []   # the word before each open parenthesis: FROM inside EXTRACT(... FROM ...) names no table
    for i, tok in enumerate(toks):
        if tok.kind == "punct" and tok.value == "(":
            openers.append(toks[i - 1].value.upper() if i > 0 and toks[i - 1].kind == "word" else "")
        elif tok.kind == "punct" and tok.value == ")" and openers:
            openers.pop()
        inside.append(bool(openers) and openers[-1] in _FROM_FUNCTIONS)
    for i, tok in enumerate(toks):
        if not _is(tok, "FROM", "JOIN", "INTO", "UPDATE"):
            continue
        if inside[i] or (_is(tok, "FROM") and i > 0 and _is(toks[i - 1], "DISTINCT")):
            continue
        if _is(tok, "UPDATE") and i > 0 and _is(toks[i - 1], "ON", "FOR", "DO"):
            continue   # ON CONFLICT DO UPDATE / FOR UPDATE / ON UPDATE
        c = _Cur(toks)
        c.i = i + 1
        if _is(tok, "UPDATE"):
            c.accept("OR") and c.take()
        name = c.name()
        if name is None or c.punct("(") and not _is(tok, "INTO"):
            continue
        if name[0] and name[0] not in _OTHER_SCHEMAS_OK:
            continue
        if name[1] in ctes or _SYSTEM_TABLES.match(name[1]) or name[1].upper() in ("SELECT", "VALUES", "LATERAL"):
            continue
        tables.append((name[1], tok.line))
        if _is(tok, "INTO") and c.punct("("):
            cols = _column_names(c.group())
            if _is(c.peek(), "VALUES", "SELECT", "DEFAULT", "WITH") and all(cols):
                insert = (name[1], cols, tok.line)
        if _is(tok, "UPDATE") and c.accept("SET") and update is None:
            cols, depth, expect = [], 0, True
            while c.peek() is not None and not (depth == 0 and _is(c.peek(), "WHERE", "RETURNING", "FROM", "ORDER", "LIMIT")):
                t = c.take()
                if t.kind == "punct" and t.value == "(":
                    depth += 1
                    if expect:   # (a, b) = (...) tuple assignment: not interpreted
                        cols = None
                        break
                elif t.kind == "punct" and t.value == ")":
                    depth -= 1
                elif t.kind == "punct" and t.value == "," and depth == 0:
                    expect = True
                    continue
                elif expect and t.kind in ("word", "ident"):
                    cols.append(t.value.lower())
                    expect = False
                    if c.punct("."):   # table.column = ...
                        c.take()
                        nxt = c.take()
                        if nxt is not None:
                            cols[-1] = nxt.value.lower()
                    continue
                expect = False
            if cols:
                update = (name[1], cols, tok.line)
    return {"verb": verb, "tables": tables, "insert": insert, "update": update}


# ------------------------------------------------------------------------------------------------ sources

@dataclass
class Migration:
    path: str
    set_dir: str
    version: tuple | None
    digits: str | None
    label: str
    down: bool


def migration_info(path: str) -> Migration | None:
    p = PurePosixPath(path)
    parts = [x.lower() for x in p.parts[:-1]]
    name = p.name
    stem = name[:-4] if name.lower().endswith(".sql") else name
    flyway = _FLYWAY.match(name)
    if not flyway and not any(x in MIGRATION_DIRS for x in parts):
        return None
    down = bool(re.search(r"(?:^|[._\-])(?:down|rollback|undo|revert)(?:[._\-]|$)", stem.lower())) or bool(flyway and name[0] in "Uu")
    label, set_dir = stem, str(p.parent)
    if stem.lower() in ("up", "down") and len(p.parts) >= 2:
        label, set_dir, down = p.parent.name, str(p.parent.parent), stem.lower() == "down"
    m = _VERSION.match(label)
    version = tuple(int(x) for x in re.split(r"[._]", m.group(1))) if m else None
    return Migration(path, set_dir, version, m.group(1) if m else None, label, down)


def _python_sql(path: str, text: str):
    """(ddl_strings, query_strings, models) found in a Python file: each string as (sql_text, first_line)."""
    try:
        tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return [], [], []
    ddl, queries, models = [], [], []
    fragments = set()   # docstrings, f-string pieces and the operands of + are not whole SQL statements
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            fragments.add(id(node.value))
        elif isinstance(node, ast.JoinedStr):
            fragments.update(id(v) for v in node.values)
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            fragments.update((id(node.left), id(node.right)))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in fragments and len(node.value) <= MAX_QUERY_CHARS
                and (_SQL_START.match(node.value) or _SQL_LOWER.match(node.value))):
            (ddl if _DDL_START.match(node.value) else queries).append((node.value, node.lineno))
        elif isinstance(node, ast.ClassDef):
            model = _model_of(node, path)
            if model:
                models.append(model)
    ddl.sort(key=lambda item: item[1])
    return ddl, queries, models


def _call_name(node) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _const(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _kw(call: ast.Call, name: str):
    for kw in call.keywords:
        if kw.arg == name:
            return kw.value
    return None


def _model_of(node: ast.ClassDef, path: str) -> Model | None:
    tablename, django = None, False
    for stmt in node.body:
        if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__tablename__" for t in stmt.targets):
            tablename = _const(stmt.value)
        if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
            for inner in stmt.body:
                if isinstance(inner, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "db_table" for t in inner.targets):
                    tablename, django = _const(inner.value), True
    if not tablename:
        return None
    model = Model(name=node.name, table=tablename.lower(), path=path, line=node.lineno, kind="django" if django else "sqlalchemy")
    for stmt in node.body:
        target, value, annotation = None, None, None
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            target, value = stmt.targets[0].id, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            target, value, annotation = stmt.target.id, stmt.value, stmt.annotation
        if target is None or target.startswith("__"):
            continue
        info = None
        if django and isinstance(value, ast.Call) and (_call_name(value).endswith("Field") or _call_name(value) in ("ForeignKey", "OneToOneField")):
            if _call_name(value) == "ManyToManyField":
                continue
            fk = _call_name(value) in ("ForeignKey", "OneToOneField")
            name = _const(_kw(value, "db_column")) or (target + "_id" if fk else target)
            null = _kw(value, "null")
            pk = _kw(value, "primary_key")
            info = (name, {"line": stmt.lineno, "primary": isinstance(pk, ast.Constant) and pk.value is True,
                           "nullable": isinstance(null, ast.Constant) and null.value is True, "fk": None})
        elif not django and isinstance(value, ast.Call) and _call_name(value) in ("Column", "mapped_column"):
            name = _const(value.args[0]) if value.args and _const(value.args[0]) else target
            fk = None
            for arg in list(value.args) + [k.value for k in value.keywords]:
                if isinstance(arg, ast.Call) and _call_name(arg) == "ForeignKey" and arg.args and _const(arg.args[0]):
                    ref = _const(arg.args[0]).lower().split(".")
                    fk = (ref[-2], ref[-1]) if len(ref) >= 2 else None
            pk = _kw(value, "primary_key")
            nullable = _kw(value, "nullable")
            info = (name, {"line": stmt.lineno, "primary": isinstance(pk, ast.Constant) and pk.value is True,
                           "nullable": None if nullable is None else (isinstance(nullable, ast.Constant) and nullable.value is True), "fk": fk})
        elif not django and value is None and annotation is not None and "Mapped" in ast.unparse(annotation):
            info = (target, {"line": stmt.lineno, "primary": False, "nullable": "Optional" in ast.unparse(annotation) or "None" in ast.unparse(annotation), "fk": None})
        if info:
            model.columns[info[0].lower()] = info[1]
    return model


# ------------------------------------------------------------------------------------------------ the analysis

class _State:
    def __init__(self, label: str):
        self.label = label
        self.tables: dict[str, Table] = {}
        self.indexes: dict[str, Index] = {}


class _Analysis:
    def __init__(self):
        self.findings: list[DbFinding] = []
        self.unparsed: list[dict] = []
        self.dialects: dict[str, tuple] = {}
        self.statements = 0

    def add(self, certainty, rule, path, line, message, recommendation, subject=""):
        if certainty is None:
            return
        self.findings.append(DbFinding(certainty, rule, path, line, message, recommendation, subject))

    # ---- dialect hints, from tokens and imports
    def hint(self, dialect: str, path: str, line: int):
        self.dialects.setdefault(dialect, (path, line))

    def scan_dialect(self, toks: list, path: str):
        for i, t in enumerate(toks):
            nxt = toks[i + 1] if i + 1 < len(toks) else None
            if _is(t, "AUTOINCREMENT") or (_is(t, "WITHOUT") and _is(nxt, "ROWID")):
                self.hint("sqlite", path, t.line)
            elif _is(t, "SERIAL", "BIGSERIAL", "SMALLSERIAL", "JSONB", "TIMESTAMPTZ", "BYTEA"):
                self.hint("postgresql", path, t.line)
            elif _is(t, "AUTO_INCREMENT") or (_is(t, "ENGINE") and nxt is not None and nxt.kind == "punct" and nxt.value == "="):
                self.hint("mysql", path, t.line)

    @property
    def dialect(self) -> str:
        found = set(self.dialects)
        return "unknown" if not found else (found.pop() if len(found) == 1 else "mixed")


def _parse_source(analysis: _Analysis, path: str, text: str, origin: str, first_line: int = 1) -> list:
    """The operations of one SQL text, in order; malformed statements become findings."""
    embedded = origin == "python"   # a string in code: what cannot be read is not claimed as a defect of the project's SQL
    try:
        toks = tokenize(text, first_line)
    except SqlSyntaxError as error:
        if embedded:
            analysis.unparsed.append({"path": path, "line": error.line, "reason": f"SQL in a string that could not be read ({error})"})
            return []
        analysis.add(CONFIRMED, "db-malformed-sql", path, error.line, f"The SQL cannot be read: {error}. Everything after this point is not analysed.",
                     "Close the quote or comment.", subject=f"tokenize:{error}")
        return []
    analysis.scan_dialect(toks, path)
    statements, errors = split_statements(toks)
    for line, message in errors:
        if embedded:
            analysis.unparsed.append({"path": path, "line": line, "reason": f"SQL in a string that could not be read ({message})"})
            continue
        analysis.add(CONFIRMED, "db-malformed-sql", path, line, f"This statement is not valid SQL: {message}.", "Balance the parentheses.", subject=f"parens:{message}")
    ops = []
    for stmt in statements:
        if stmt is None:
            continue
        analysis.statements += 1
        if analysis.statements > MAX_STATEMENTS:
            analysis.unparsed.append({"path": path, "line": stmt[0].line, "reason": f"more than {MAX_STATEMENTS} statements; the rest is not analysed"})
            break
        try:
            op, problems, reason = parse_statement(stmt, path, origin)
        except (IndexError, AttributeError, TypeError) as error:   # an odd statement must not stop the review of the others
            op, problems, reason = None, [], f"not interpreted ({type(error).__name__})"
        for certainty, rule, line, message, recommendation in problems:
            if embedded and certainty == CONFIRMED:
                certainty = WARNING
            analysis.add(certainty, rule, path, line, message, recommendation, subject=f"{rule}:{message}")
        if reason and op is None:
            analysis.unparsed.append({"path": path, "line": stmt[0].line, "reason": reason})
        if op is not None:
            ops.append((path, op))
    return ops


def _families(type_text: str) -> str | None:
    upper = type_text.upper()
    for family, pattern in _FAMILIES:
        if pattern.search(upper):
            return family
    return None


class _Applier:
    """Applies operations, in order, to a state, and reports what fails or conflicts on the way."""

    def __init__(self, analysis: _Analysis, state: _State, creators: dict, embedded: bool = False, migration: bool = False):
        self.a, self.s, self.creators, self.embedded, self.migration = analysis, state, creators, embedded, migration
        self.queries: list = []

    def certain(self, certainty):
        """Statements inside Python are often guarded (try/except around an upgrade): what would fail there is reported as a warning."""
        return WARNING if self.embedded and certainty == CONFIRMED else certainty

    def missing_table(self, name: str, qualifier: str, path: str, line: int, what: str, index: int):
        if qualifier and qualifier not in _OTHER_SCHEMAS_OK:
            return
        later = [c for c in self.creators.get(name, []) if c[2] > index]
        if later:
            p, l, _ = later[0]
            where = "later in this file" if p == path else f"only by {p}, which is applied later"
            self.a.add(self.certain(CONFIRMED), "db-migration-order" if self.migration else "db-statement-order", path, line,
                       f"{what} uses table {name}, which is created {where} (line {l}). Applied in order, this statement fails.",
                       "Move this statement (or migration) after the one that creates the table.", subject=f"order:{name}:{what}")
        elif self.migration and name in self.creators.get("<elsewhere>", {}):
            self.a.add(WARNING, "db-migration-dependency", path, line,
                       f"{what} uses table {name}, which no earlier migration in this folder creates (it is created in {self.creators['<elsewhere>'][name]}). "
                       "Applying these migrations to an empty database fails here.", "Create the table in an earlier migration.", subject=f"dependency:{name}:{what}")
        else:
            self.a.add(self.certain(CONFIRMED), "db-unknown-table", path, line,
                       f"{what} uses table {name}, but no SQL file, migration or model in the project creates it, so the statement fails.",
                       "Create the table first, or correct the name.", subject=f"unknown-table:{name}:{what}")

    def apply(self, path: str, op, index: int):
        kind, line, data = op
        s = self.s
        if kind == "create_table":
            table: Table = data
            old = s.tables.get(table.name)
            if old is not None:
                same = old.signature() == table.signature()
                where = f"{old.path} line {old.line}"
                if not table.if_not_exists:
                    self.a.add(self.certain(CONFIRMED), "db-duplicate-table", path, line,
                               f"Table {table.name} is created again (first at {where}); without IF NOT EXISTS this statement fails.",
                               "Remove one definition, or use ALTER TABLE for the change.", subject=f"dup-table:{table.name}")
                elif not same:
                    certainty = CONFIRMED if old.path == path and not self.embedded else WARNING
                    self.a.add(certainty, "db-conflicting-definition", path, line,
                               f"Table {table.name} is defined differently here and at {where}. With IF NOT EXISTS the later definition is silently skipped, "
                               f"so the table keeps the columns from {where}" + ("" if old.path == path else " if both are applied to the same database") + ".",
                               "Keep one definition and change the table with ALTER TABLE or a migration.", subject=f"conflict:{table.name}:{old.path}")
                elif old.path != path and not self.embedded and old.origin != "python":
                    self.a.add(SUGGESTION, "db-duplicate-definition", path, line,
                               f"Table {table.name} is defined identically here and at {where}: two places to keep in step.",
                               "Define the table in one place.", subject=f"dup-def:{table.name}:{old.path}")
                return
            s.tables[table.name] = table
            for cols in table.inline_indexes:
                s.indexes[f"<inline {table.name} {len(s.indexes)}>"] = Index(f"<inline key on {table.name}>", table.name, cols, False, path, line)
            self.check_table(table)
            return
        if kind == "create_index":
            ix: Index = data
            if ix.table not in s.tables:
                self.missing_table(ix.table, "", path, line, f"Index {ix.name}", index)
                return
            table = s.tables[ix.table]
            if table.columns is not None:
                for col in ix.columns:
                    if col is not None and col not in table.columns:
                        self.a.add(self.certain(CONFIRMED), "db-index-unknown-column", path, line,
                                   f"Index {ix.name} is on column {col}, which table {ix.table} does not have, so the statement fails.",
                                   "Correct the column name.", subject=f"index-col:{ix.name}:{col}")
            key = ix.name.lower()
            if key in s.indexes:
                old = s.indexes[key]
                if not ix.if_not_exists:
                    self.a.add(self.certain(CONFIRMED), "db-duplicate-index", path, line,
                               f"Index {ix.name} is created again (first at {old.path} line {old.line}); without IF NOT EXISTS the statement fails.",
                               "Remove one, or give them different names.", subject=f"dup-index-name:{ix.name}")
                elif (old.table, old.columns) != (ix.table, ix.columns):
                    self.a.add(WARNING, "db-conflicting-definition", path, line,
                               f"Index {ix.name} is defined differently here and at {old.path} line {old.line}; with IF NOT EXISTS this one is silently skipped.",
                               "Keep one definition.", subject=f"conflict-index:{ix.name}")
                return
            s.indexes[key] = ix
            return
        if kind == "drop_index":
            name, if_exists = data
            if name.lower() in s.indexes:
                del s.indexes[name.lower()]
            elif not if_exists and self.migration:
                self.a.add(self.certain(CONFIRMED), "db-unknown-index", path, line, f"DROP INDEX {name}: no earlier statement creates this index, so the statement fails.",
                           "Use DROP INDEX IF EXISTS, or correct the name.", subject=f"drop-index:{name}")
            return
        if kind == "drop_table":
            names, if_exists = data
            for qualifier, name in names:
                if name not in s.tables:
                    if not if_exists and self.migration:
                        self.missing_table(name, qualifier, path, line, "DROP TABLE", index)
                    continue
                del s.tables[name]
                for key in [k for k, ix in s.indexes.items() if ix.table == name]:
                    del s.indexes[key]
                users = sorted(t.name for t in s.tables.values() if any(fk.table == name for fk in t.foreign_keys))
                if users:
                    self.a.add(WARNING, "db-drop-referenced-table", path, line,
                               f"Table {name} is dropped while {', '.join(users)} still reference it with a foreign key.",
                               "Drop or change the referencing foreign keys first.", subject=f"drop-ref:{name}")
            return
        if kind == "alter":
            (qualifier, name), actions = data
            if name not in s.tables:
                self.missing_table(name, qualifier, path, line, f"ALTER TABLE {name}", index)
                return
            table = s.tables[name]
            for act in actions:
                if act[0] == "add_column":
                    col, ine = act[1], act[2]
                    if table.columns is None:
                        continue
                    if col.name in table.columns:
                        if not ine:
                            self.a.add(self.certain(CONFIRMED), "db-duplicate-column", path, col.line,
                                       f"ALTER TABLE {name} adds column {col.name}, which the table already has (from {table.path} line {table.columns[col.name].line}); the statement fails.",
                                       "Remove the ALTER, or add the column under another name.", subject=f"dup-col:{name}:{col.name}")
                        continue
                    if col.not_null and not col.has_default:
                        sqlite = self.a.dialect == "sqlite"
                        self.a.add(self.certain(CONFIRMED) if sqlite else WARNING, "db-not-null-without-default", path, col.line,
                                   f"ALTER TABLE {name} adds NOT NULL column {col.name} with no DEFAULT. "
                                   + ("SQLite refuses this, so the statement fails." if sqlite else "This fails as soon as the table holds rows."),
                                   "Give the column a DEFAULT, or add it as nullable and fill it before adding NOT NULL.", subject=f"notnull:{name}:{col.name}")
                    if self.a.dialect == "sqlite" and (col.primary or col.unique):
                        self.a.add(self.certain(CONFIRMED), "db-incompatible-alter", path, col.line,
                                   f"ALTER TABLE {name} adds {col.name} as {'PRIMARY KEY' if col.primary else 'UNIQUE'}; SQLite cannot add such a column, so the statement fails.",
                                   "Add the column without the constraint and create a UNIQUE INDEX, or rebuild the table.", subject=f"alter-key:{name}:{col.name}")
                    table.columns[col.name] = col
                    if col.references:
                        table.foreign_keys.append(ForeignKey([col.name], *col.references, col.line))
                elif act[0] == "drop_column":
                    col, ie, l = act[1], act[2], act[3]
                    if table.columns is None:
                        continue
                    if col not in table.columns:
                        if not ie:
                            self.a.add(self.certain(CONFIRMED), "db-unknown-column", path, l, f"ALTER TABLE {name} drops column {col}, which the table does not have; the statement fails.",
                                       "Correct the column name.", subject=f"drop-col:{name}:{col}")
                        continue
                    del table.columns[col]
                    table.foreign_keys = [fk for fk in table.foreign_keys if col not in fk.columns]
                elif act[0] == "rename_column":
                    old, new, l = act[1], act[2], act[3]
                    if table.columns is None:
                        continue
                    if old not in table.columns:
                        self.a.add(self.certain(CONFIRMED), "db-unknown-column", path, l, f"ALTER TABLE {name} renames column {old}, which the table does not have; the statement fails.",
                                   "Correct the column name.", subject=f"rename-col:{name}:{old}")
                        continue
                    table.columns[new] = table.columns.pop(old)
                    table.columns[new].name = new
                    table.primary_key = [new if c == old else c for c in table.primary_key]
                    for fk in table.foreign_keys:
                        fk.columns = [new if c == old else c for c in fk.columns]
                elif act[0] == "rename_table":
                    new = act[1]
                    s.tables[new] = s.tables.pop(name)
                    table.name = new
                    for ix in s.indexes.values():
                        if ix.table == name:
                            ix.table = new
                    name = new
                elif act[0] == "add_constraint":
                    holder = act[1]
                    if holder.primary_key:
                        if table.primary_key:
                            self.a.add(self.certain(CONFIRMED), "db-multiple-primary-keys", path, line, f"ALTER TABLE {name} adds a primary key, but the table already has one.",
                                       "Drop the old primary key first.", subject=f"add-pk:{name}")
                        table.primary_key = holder.primary_key
                    table.uniques += holder.uniques
                    table.foreign_keys += holder.foreign_keys
                    self.check_constraint_columns(table, path, line, holder)
            return
        if kind == "query":
            self.queries.append((path, line, data))

    def check_constraint_columns(self, table: Table, path: str, line: int, source: Table | None = None):
        src = source or table
        if table.columns is None:
            return
        groups = [("PRIMARY KEY", src.primary_key)] + [("UNIQUE", u) for u in src.uniques] + [("FOREIGN KEY", fk.columns) for fk in src.foreign_keys]
        for label, cols in groups:
            for col in cols:
                if col not in table.columns:
                    self.a.add(self.certain(CONFIRMED), "db-constraint-unknown-column", path, line,
                               f"Table {table.name} declares {label} on column {col}, which the table does not have; the statement fails.",
                               "Correct the column name.", subject=f"constraint-col:{table.name}:{label}:{col}")

    def check_table(self, table: Table):
        path, line = table.path, table.line
        if table.columns is None:
            return
        self.check_constraint_columns(table, path, line)
        for col in table.columns.values():
            if col.autoincrement == "AUTOINCREMENT" and not (col.primary and re.fullmatch(r"\s*INTEGER\s*", col.type, re.I)):
                    self.a.add(self.certain(CONFIRMED), "db-invalid-autoincrement", path, col.line,
                               f"Column {table.name}.{col.name} uses AUTOINCREMENT but is not declared exactly INTEGER PRIMARY KEY; SQLite refuses the statement.",
                               "Declare it as INTEGER PRIMARY KEY AUTOINCREMENT.", subject=f"autoinc:{table.name}:{col.name}")
        if table.without_rowid and not table.primary_key:
            self.a.add(self.certain(CONFIRMED), "db-no-primary-key", path, line, f"Table {table.name} is WITHOUT ROWID but has no PRIMARY KEY; SQLite refuses the statement.",
                       "Add a PRIMARY KEY.", subject=f"no-pk:{table.name}")


def _creators(ops: list) -> dict:
    """table -> [(path, line, position)] for every CREATE TABLE among the operations."""
    out: dict = {}
    for position, (path, op) in enumerate(ops):
        if op[0] == "create_table":
            out.setdefault(op[2].name, []).append((path, op[1], position))
    return out


def review_database(texts: dict) -> DatabaseReview:
    """The database review of a project's files (path -> text). Pure: reads nothing else, writes nothing, runs nothing, connects to nothing."""
    analysis = _Analysis()
    sql_paths = sorted(p for p in texts if p.lower().endswith(".sql"))
    py_paths = sorted(p for p in texts if p.endswith(".py"))
    skipped = []
    if len(sql_paths) > MAX_SQL_FILES:
        skipped += [{"path": p, "line": None, "reason": f"more than {MAX_SQL_FILES} SQL files; not analysed"} for p in sql_paths[MAX_SQL_FILES:]]
        sql_paths = sql_paths[:MAX_SQL_FILES]

    # 1. Python: embedded DDL, queries and models
    py_ddl, py_queries, models = {}, [], []
    for path in py_paths[:MAX_PY_FILES]:
        text = texts[path]
        if len(text) > MAX_TEXT_BYTES or not _PY_MARKERS.search(text):
            continue
        if re.search(r"^\s*import\s+sqlite3|^\s*from\s+sqlite3\b", text, re.M):
            analysis.hint("sqlite", path, 1)
        if re.search(r"^\s*(?:import|from)\s+(?:psycopg2?|asyncpg)\b", text, re.M):
            analysis.hint("postgresql", path, 1)
        if re.search(r"^\s*(?:import|from)\s+(?:pymysql|MySQLdb|mysql\.connector)\b", text, re.M):
            analysis.hint("mysql", path, 1)
        ddl, queries, found = _python_sql(path, text)
        if ddl:
            py_ddl[path] = ddl
        py_queries += [(path, sql, line) for sql, line in queries]
        models += found

    # 2. SQL files: schema files and migration sets
    schema_files, migration_sets, down = [], {}, []
    for path in sql_paths:
        if len(texts[path]) > MAX_TEXT_BYTES:
            skipped.append({"path": path, "line": None, "reason": f"larger than {MAX_TEXT_BYTES} bytes; not analysed"})
            continue
        info = migration_info(path)
        if info is None:
            schema_files.append(path)
        elif info.down:
            down.append(path)
        else:
            migration_sets.setdefault(info.set_dir, []).append(info)
    analysis.unparsed += skipped

    if not sql_paths and not py_ddl and not models:
        return DatabaseReview("none", [], {"schema": SCHEMA, "state": "none",
                                           "message": "No database files were found: no .sql file, migration, SQL table definition in code or database model. Nothing was checked.",
                                           "unparsed": skipped})

    parsed = {p: _parse_source(analysis, p, texts[p], "schema") for p in schema_files}
    for infos in migration_sets.values():
        for m in infos:
            parsed[m.path] = _parse_source(analysis, m.path, texts[m.path], "migration")
    py_ops = {}
    for path, strings in py_ddl.items():
        ops = []
        for sql, line in strings:
            ops += _parse_source(analysis, path, sql, "python", line)
        py_ops[path] = ops

    # 3. the schema: schema files in path order, then the DDL in Python files
    schema_state = _State("schema")
    schema_ops = [item for p in schema_files for item in parsed[p]]
    applier = _Applier(analysis, schema_state, _creators(schema_ops))
    for position, (path, op) in enumerate(schema_ops):
        applier.apply(path, op, position)
    queries = list(applier.queries)
    py_list = [item for p in sorted(py_ops) for item in py_ops[p]]
    embedded = _Applier(analysis, schema_state, _creators(py_list), embedded=True)
    for position, (path, op) in enumerate(py_list):
        embedded.apply(path, op, position)

    # 4. each migration set, in version order, on an empty database
    migration_rows, migration_states = [], []
    elsewhere = {name: t.path for name, t in schema_state.tables.items()}
    for set_dir, infos in sorted(migration_sets.items()):
        _check_migration_names(analysis, set_dir, infos)
        ordered = sorted(infos, key=lambda m: (m.version is None, m.version or (), m.label))
        state = _State(set_dir)
        ops = [item for m in ordered for item in parsed[m.path]]
        creators = _creators(ops)
        other_creators = dict(elsewhere)
        for other, infos_other in migration_sets.items():
            if other != set_dir:
                for m in infos_other:
                    for _, op in parsed[m.path]:
                        if op[0] == "create_table":
                            other_creators.setdefault(op[2].name, m.path)
        creators["<elsewhere>"] = other_creators
        mig = _Applier(analysis, state, creators, migration=True)
        for position, (path, op) in enumerate(ops):
            mig.apply(path, op, position)
        queries += mig.queries
        migration_states.append(state)
        migration_rows += [{"path": m.path, "folder": set_dir, "version": m.digits, "order": i + 1} for i, m in enumerate(ordered)]

    # 5. the final picture: the schema files' tables, plus tables only the migrations create
    tables: dict[str, Table] = dict(schema_state.tables)
    indexes: list[Index] = list(schema_state.indexes.values())
    for state in migration_states:
        for name, table in state.tables.items():
            if name not in tables:
                tables[name] = table
                indexes += [ix for ix in state.indexes.values() if ix.table == name]
            elif table.columns is not None and tables[name].columns is not None and set(table.columns) != set(tables[name].columns) and tables[name].origin == "schema":
                only_s = sorted(set(tables[name].columns) - set(table.columns))
                only_m = sorted(set(table.columns) - set(tables[name].columns))
                analysis.add(WARNING, "db-schema-migration-drift", tables[name].path, tables[name].line,
                             f"Table {name} differs between {tables[name].path} and the migrations in {state.label}"
                             + (f": only the schema file has {', '.join(only_s)}" if only_s else "") + (f"; only the migrations have {', '.join(only_m)}" if only_m else "") + ".",
                             "Bring the schema file and the migrations back in step.", subject=f"drift:{name}:{state.label}")
        if state.tables and schema_state.tables:
            for name in sorted(set(schema_state.tables) - set(state.tables)):
                if schema_state.tables[name].origin == "schema":
                    analysis.add(WARNING, "db-schema-migration-drift", schema_state.tables[name].path, schema_state.tables[name].line,
                                 f"Table {name} is in {schema_state.tables[name].path} but no migration in {state.label} creates it.",
                                 "Add a migration for it, or remove it from the schema file.", subject=f"drift-missing:{name}:{state.label}")

    _check_final(analysis, tables, indexes, models)
    _check_models(analysis, tables, models)
    for path, sql, line in py_queries:
        try:
            toks = tokenize(sql, line)
        except SqlSyntaxError:
            continue
        statements, _ = split_statements(toks)
        for stmt in statements:
            query = parse_query(stmt) if stmt else None
            if query:
                queries.append((path, stmt[0].line, query))
    _check_queries(analysis, tables, models, queries)

    if len(analysis.dialects) > 1:
        evidence = "; ".join(f"{d} ({p} line {l})" for d, (p, l) in sorted(analysis.dialects.items()))
        analysis.add(WARNING, "db-mixed-dialects", "", None, f"The database files use features of more than one database: {evidence}.",
                     "Pick one database and write the schema for it.", subject="mixed-dialects")

    findings = _dedupe(analysis.findings)
    order = {c: i for i, c in enumerate(CERTAINTIES)}
    findings.sort(key=lambda f: (order[f.certainty], f.path, f.line or 0, f.rule))
    truncated = len(findings) > MAX_FINDINGS
    findings = findings[:MAX_FINDINGS]
    review = DatabaseReview("analysed", findings, tables=tables, indexes=indexes)
    review.summary = _summary(analysis, review, tables, indexes, models, schema_files, migration_rows, down, sorted(py_ddl), truncated)
    return review


def _dedupe(findings: list) -> list:
    seen, out = set(), []
    for f in findings:
        key = (f.rule, f.path, f.line, f.message)
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


def _check_migration_names(analysis: _Analysis, set_dir: str, infos: list):
    by_version: dict = {}
    for m in infos:
        if m.version is None:
            analysis.add(WARNING, "db-migration-unversioned", m.path, None,
                         f"Migration {m.path} has no version number, so its place in the order is not defined (it is applied last here).",
                         "Name it with a version prefix, like the other migrations.", subject=f"unversioned:{m.path}")
        else:
            by_version.setdefault(m.version, []).append(m)
    for version, same in sorted(by_version.items()):
        if len(same) > 1:
            analysis.add(CONFIRMED, "db-migration-duplicate-version", same[1].path, None,
                         f"Migrations {', '.join(m.path for m in same)} share version {same[0].digits}; migration tools refuse two migrations with one version, or apply only one.",
                         "Give each migration its own version.", subject=f"dup-version:{set_dir}:{same[0].digits}")
    versioned = [m for m in infos if m.version is not None]
    by_number = [m.path for m in sorted(versioned, key=lambda m: m.version)]
    by_name = [m.path for m in sorted(versioned, key=lambda m: PurePosixPath(m.path).name)]
    if by_number != by_name and len({len(m.digits.split(".")[0].split("_")[0]) for m in versioned}) > 1:
        analysis.add(WARNING, "db-migration-name-order", set_dir, None,
                     f"In {set_dir} the version numbers are not zero-padded, so sorting the file names as text gives a different order than the numbers "
                     f"({PurePosixPath(by_name[0]).name} sorts first by name). A tool or script that sorts file names applies them out of order.",
                     "Zero-pad the version numbers (0001_, 0002_, ...).", subject=f"name-order:{set_dir}")


def _check_final(analysis: _Analysis, tables: dict, indexes: list, models: list):
    model_tables = {m.table for m in models}
    mysql = "mysql" in analysis.dialects
    for table in sorted(tables.values(), key=lambda t: (t.path, t.line)):
        if table.columns is None or table.name.startswith("sqlite_"):
            continue
        if not table.primary_key and not table.without_rowid:   # WITHOUT ROWID with no key is already confirmed when the table is created
            unique_not_null = [u for u in table.keys() if u and all(table.columns.get(c) and table.columns[c].not_null for c in u)]
            if unique_not_null:
                analysis.add(SUGGESTION, "db-no-primary-key", table.path, table.line,
                             f"Table {table.name} has no PRIMARY KEY; its UNIQUE NOT NULL column(s) {', '.join(unique_not_null[0])} could be the primary key.",
                             "Declare that key as the PRIMARY KEY.", subject=f"no-pk:{table.name}")
            else:
                analysis.add(WARNING, "db-no-primary-key", table.path, table.line,
                             f"Table {table.name} has no PRIMARY KEY, so its rows cannot be identified reliably and nothing stops duplicate rows.",
                             "Add a primary key (for example id INTEGER PRIMARY KEY).", subject=f"no-pk:{table.name}")
        for fk in table.foreign_keys:
            _check_fk(analysis, table, fk, tables, indexes, model_tables, mysql)
    by_table: dict = {}
    for ix in indexes:
        if ix.table not in tables or any(c is None for c in ix.columns):
            continue
        cols = tuple(ix.columns)
        if cols in by_table.get(ix.table, {}):
            other = by_table[ix.table][cols]
            analysis.add(WARNING, "db-duplicate-index", ix.path, ix.line,
                         f"Index {ix.name} covers the same columns of {ix.table} ({', '.join(cols)}) as {other.name} ({other.path} line {other.line}); every write maintains both.",
                         "Drop one of them.", subject=f"dup-index:{ix.table}:{cols}")
            continue
        by_table.setdefault(ix.table, {})[cols] = ix
        table = tables[ix.table]
        if table.primary_key and list(cols) == table.primary_key:
            analysis.add(SUGGESTION, "db-redundant-index", ix.path, ix.line,
                         f"Index {ix.name} repeats the primary key of {ix.table} ({', '.join(cols)}), which is already indexed.",
                         "Drop the index.", subject=f"redundant:{ix.table}:{cols}")


def _check_fk(analysis, table: Table, fk: ForeignKey, tables: dict, indexes: list, model_tables: set, mysql: bool):
    where = f"{table.name}({', '.join(fk.columns)})"
    if fk.qualifier and fk.qualifier not in _OTHER_SCHEMAS_OK:
        return   # a table in another schema (auth.users, ...): not in these files, nothing is claimed
    target = tables.get(fk.table)
    if target is None:
        if fk.table in model_tables:
            analysis.add(WARNING, "db-fk-unknown-table", table.path, fk.line,
                         f"Foreign key {where} references table {fk.table}, which only a model defines; no SQL file creates it.",
                         "Create the table in the SQL schema too.", subject=f"fk-table:{table.name}:{fk.table}")
        else:
            analysis.add(CONFIRMED, "db-fk-unknown-table", table.path, fk.line,
                         f"Foreign key {where} references table {fk.table}, which no SQL file, migration or model in the project creates.",
                         "Create that table or correct the name.", subject=f"fk-table:{table.name}:{fk.table}")
        return
    if target.columns is None:
        return
    ref = fk.ref_columns
    if ref is None:
        if not target.primary_key:
            analysis.add(CONFIRMED, "db-fk-no-target-key", table.path, fk.line,
                         f"Foreign key {where} names no column of {fk.table}, so it means {fk.table}'s primary key, but {fk.table} has none.",
                         f"Name the referenced column, or give {fk.table} a primary key.", subject=f"fk-nokey:{table.name}:{fk.table}")
            return
        ref = target.primary_key
    elif any(c is None for c in ref):
        return
    else:
        missing = [c for c in ref if c not in target.columns]
        if missing:
            analysis.add(CONFIRMED, "db-fk-unknown-column", table.path, fk.line,
                         f"Foreign key {where} references {fk.table}({', '.join(missing)}), but {fk.table} has no such column.",
                         "Correct the referenced column.", subject=f"fk-col:{table.name}:{fk.table}:{missing}")
            return
    if len(ref) != len(fk.columns):
        analysis.add(CONFIRMED, "db-fk-column-count", table.path, fk.line,
                     f"Foreign key {where} has {len(fk.columns)} column(s) but references {len(ref)} in {fk.table}.",
                     "Reference as many columns as the key has.", subject=f"fk-count:{table.name}:{fk.table}")
        return
    if not any(sorted(k) == sorted(ref) for k in target.keys()) and not any(sorted(ix.columns) == sorted(ref) and ix.unique for ix in indexes if ix.table == fk.table):
        analysis.add(WARNING if mysql else CONFIRMED, "db-fk-not-unique", table.path, fk.line,
                     f"Foreign key {where} references {fk.table}({', '.join(ref)}), which is neither the primary key nor UNIQUE. "
                     + ("MySQL accepts this, but a reference should identify one row." if mysql else
                        "SQLite reports a foreign key mismatch when it enforces keys, and PostgreSQL refuses to create it."),
                     f"Reference {fk.table}'s primary key, or make the referenced column(s) UNIQUE.", subject=f"fk-unique:{table.name}:{fk.table}:{ref}")
    if table.columns is not None:
        for child, parent in zip(fk.columns, ref):
            a = _families(table.columns[child].type) if child in table.columns else None
            b = _families(target.columns[parent].type) if parent in target.columns else None
            if a and b and a != b:
                analysis.add(WARNING, "db-fk-type-mismatch", table.path, fk.line,
                             f"Foreign key column {table.name}.{child} is {table.columns[child].type} but {fk.table}.{parent} is {target.columns[parent].type}; "
                             "values may never match, or match only after a conversion.", "Use the same type on both sides.",
                             subject=f"fk-type:{table.name}:{child}")
    if not mysql:
        lead = [c for c in fk.columns]
        covered = [k for k in [table.primary_key] + table.uniques + table.inline_indexes + [[n] for n, c in (table.columns or {}).items() if c.unique]
                   + [list(ix.columns) for ix in indexes if ix.table == table.name] if k and list(k[:len(lead)]) == lead]
        if not covered:
            analysis.add(WARNING, "db-fk-unindexed", table.path, fk.line,
                         f"Foreign key column(s) {where} have no index. Every lookup of {table.name} rows by {fk.table}, and every delete or key change "
                         f"in {fk.table}, scans all of {table.name}.",
                         f"CREATE INDEX idx_{table.name}_{'_'.join(fk.columns)} ON {table.name} ({', '.join(fk.columns)});",
                         subject=f"fk-index:{table.name}:{fk.columns}")


def _check_models(analysis: _Analysis, tables: dict, models: list):
    by_table: dict = {}
    for m in models:
        by_table.setdefault(m.table, []).append(m)
    for name, same in sorted(by_table.items()):
        if len(same) > 1:
            analysis.add(WARNING, "db-model-duplicate-table", same[1].path, same[1].line,
                         f"Models {', '.join(m.name for m in same)} all map to table {name}.", "Map each table to one model.", subject=f"model-dup:{name}")
    model_tables = {m.table: m for m in models}
    have_sql = bool(tables)
    for m in models:
        for col, info in m.columns.items():
            if info["fk"]:
                t, c = info["fk"]
                target_cols = (set(tables[t].columns or ()) if t in tables else set()) | (set(model_tables[t].columns) if t in model_tables else set())
                if t not in tables and t not in model_tables:
                    analysis.add(CONFIRMED, "db-model-fk-unknown-table", m.path, info["line"],
                                 f"Model {m.name}.{col} has ForeignKey to table {t}, which no model or SQL file defines; SQLAlchemy cannot resolve it.",
                                 "Correct the table name in ForeignKey(...).", subject=f"model-fk:{m.name}:{col}")
                elif c not in target_cols and (t not in tables or tables[t].columns is not None):
                    analysis.add(CONFIRMED, "db-model-fk-unknown-column", m.path, info["line"],
                                 f"Model {m.name}.{col} has ForeignKey to {t}.{c}, but table {t} has no column {c}.",
                                 "Correct the column name in ForeignKey(...).", subject=f"model-fk-col:{m.name}:{col}")
        if not have_sql:
            continue
        table = tables.get(m.table)
        if table is None:
            analysis.add(WARNING, "db-model-table-missing", m.path, m.line,
                         f"Model {m.name} maps to table {m.table}, which the project's SQL does not create. If the SQL is what builds the database, this model fails.",
                         "Add the table to the SQL schema, or correct __tablename__.", subject=f"model-table:{m.name}")
            continue
        if table.columns is None:
            continue
        for col, info in m.columns.items():
            if col not in table.columns:
                analysis.add(WARNING, "db-model-column-missing", m.path, info["line"],
                             f"Model {m.name} has column {col}, but table {m.table} in {table.path} does not; reads and writes of it fail on a database built from that SQL.",
                             "Add the column to the SQL (with a migration), or remove it from the model.", subject=f"model-col:{m.name}:{col}")
        if m.columns:
            for col, c in table.columns.items():
                if c.not_null and not c.has_default and not c.primary and col not in m.columns:
                    analysis.add(WARNING, "db-model-required-column-missing", m.path, m.line,
                                 f"Table {m.table} column {col} is NOT NULL with no default ({table.path} line {c.line}), but model {m.name} has no such field, "
                                 "so inserting through the model fails.", "Add the field to the model, or give the column a default.",
                                 subject=f"model-required:{m.name}:{col}")


def _check_queries(analysis: _Analysis, tables: dict, models: list, queries: list):
    if not tables:
        return
    model_tables = {m.table for m in models}
    reported = set()
    for path, line, q in queries:
        for name, l in q["tables"]:
            if name not in tables and name not in model_tables and (path, name) not in reported:
                reported.add((path, name))
                analysis.add(WARNING, "db-query-unknown-table", path, l,
                             f"A query uses table {name}, which the project's SQL does not create.",
                             "Correct the table name, or add the table to the schema.", subject=f"query-table:{name}")
        for kind in ("insert", "update"):
            if not q[kind]:
                continue
            name, cols, l = q[kind]
            table = tables.get(name)
            if table is None or table.columns is None:
                continue
            for col in cols:
                if col not in table.columns:
                    analysis.add(CONFIRMED, "db-query-unknown-column", path, l,
                                 f"{'INSERT INTO' if kind == 'insert' else 'UPDATE'} {name} writes column {col}, which table {name} ({table.path} line {table.line}) does not have; "
                                 "the statement fails with 'no such column'.", "Correct the column name, or add the column to the schema.",
                                 subject=f"query-col:{name}:{col}:{kind}")
            if kind == "insert":
                required = [c for c, info in table.columns.items() if info.not_null and not info.has_default and not info.primary and c not in cols]
                if required:
                    analysis.add(WARNING, "db-insert-missing-required", path, l,
                                 f"INSERT INTO {name} leaves out {', '.join(required)}, NOT NULL with no default, so the insert fails unless a trigger fills it.",
                                 "Insert a value for those columns, or give them a default.", subject=f"insert-required:{name}:{required}")


def _summary(analysis, review, tables, indexes, models, schema_files, migration_rows, down, py_ddl, truncated) -> dict:
    rows = []
    for table in sorted(tables.values(), key=lambda t: t.name)[:MAX_SUMMARY_TABLES]:
        rows.append({"name": table.name, "path": table.path, "line": table.line, "origin": table.origin,
                     "columns": [] if table.columns is None else [
                         {"name": c.name, "type": c.type, "primary": c.name in table.primary_key, "not_null": c.not_null, "unique": c.unique,
                          "references": f"{c.references[1]}({', '.join(x or '?' for x in c.references[2])})" if c.references and c.references[2] else (c.references[1] if c.references else None)}
                         for c in list(table.columns.values())[:MAX_SUMMARY_COLUMNS]],
                     "columns_known": table.columns is not None, "primary_key": list(table.primary_key),
                     "foreign_keys": [{"columns": fk.columns, "table": fk.table, "ref_columns": fk.ref_columns} for fk in table.foreign_keys]})
    not_checked = [
        "The SQL was read, never executed, and no database was opened or connected: whether it runs on a particular database version is not proven.",
        "Only the DDL subset of SQL is interpreted (tables, columns, keys, indexes, ALTER/DROP); views, triggers, functions and data are not analysed.",
        "Python migration frameworks (Alembic, Django migrations) are not read; Django models are checked only when Meta.db_table is set.",
        "Queries are checked only where they are plain string literals; SQL built at run time is not followed.",
    ]
    if truncated:
        not_checked.insert(0, f"Only the first {MAX_FINDINGS} database findings are listed.")
    return {
        "schema": SCHEMA, "state": "analysed", "dialect": analysis.dialect,
        "files": {"schema": list(schema_files), "migrations": migration_rows, "down_migrations": list(down), "python": list(py_ddl),
                  "models": sorted({m.path for m in models})},
        "statements": analysis.statements, "tables": rows,
        "indexes": [{"name": ix.name, "table": ix.table, "columns": [c or "<expression>" for c in ix.columns], "unique": ix.unique, "path": ix.path, "line": ix.line}
                    for ix in indexes if not ix.name.startswith("<inline")][:MAX_SUMMARY_TABLES],
        "models": [{"name": m.name, "table": m.table, "path": m.path, "line": m.line, "kind": m.kind, "columns": sorted(m.columns)} for m in models][:MAX_SUMMARY_TABLES],
        "counts": review.counts(), "unparsed": analysis.unparsed[:20], "not_checked": not_checked,
    }


# ------------------------------------------------------------------------------------------------ the Architect's data model

# which SQL type families (see _FAMILIES) store each data-model type without loss; a second set is accepted with a warning
_COMPATIBLE = {
    "integer": ({"integer"}, {"real"}), "text": ({"text"}, set()), "real": ({"real"}, {"integer"}), "decimal": ({"real"}, {"integer"}),
    "boolean": ({"boolean", "integer"}, set()), "date": ({"time", "text"}, {"integer", "real"}), "datetime": ({"time", "text"}, {"integer", "real"}),
    "blob": ({"blob"}, set()), "uuid": ({"uuid", "text", "blob"}, set()), "json": ({"text"}, set()),
}


def _schema_unique(table: Table, cols: list, indexes: list) -> bool:
    keys = [sorted(k) for k in table.keys()] + [sorted(ix.columns) for ix in indexes if ix.table == table.name and ix.unique and None not in ix.columns]
    return sorted(cols) in keys


def _schema_fk(table: Table, column: str, tables: dict):
    """(target table, target column) of the foreign key on `column`, or None."""
    for fk in table.foreign_keys:
        if fk.columns == [column]:
            ref = fk.ref_columns
            if ref is None:
                target = tables.get(fk.table)
                ref = target.primary_key if target is not None else [None]
            return fk.table, (ref[0] if ref else None)
    return None


def check_against_model(review: DatabaseReview, model) -> list:
    """Compare the Architect's data model (aether.data_model.DataModel) with the schema the project contains. Read only, like the rest
    of this module. Confirmed: the schema contradicts the design (a table, field, key, reference or required constraint the design has
    and the schema lacks or does differently). Warning: the schema adds what the design does not mention, a looser type, or a missing index.
    Suggestion: the schema is stricter than the design asks."""
    out: list[DbFinding] = []

    def add(certainty, rule, path, line, message, recommendation, subject):
        out.append(DbFinding(certainty, rule, path, line, message, recommendation, subject))

    tables = review.tables
    if not tables:
        if review.summary.get("models"):
            add(WARNING, "dm-schema-not-comparable", "", None, f"The Architect's data model has {len(model.tables)} table(s), but the project defines its tables only "
                "through ORM models, which are not compared with it.", "Check the models against the data model by hand.", "not-comparable")
        else:
            add(CONFIRMED, "dm-schema-missing", "", None, f"The Architect's data model has {len(model.tables)} table(s) ({', '.join(t.name for t in model.tables[:6])}), "
                "but the project creates no table: no SQL file, migration or SQL table definition in the code.",
                "Add the schema the data model describes.", "schema-missing")
        return out
    fk_reported = set()
    for t in model.tables:
        st = tables.get(t.name)
        if st is None:
            add(CONFIRMED, "dm-missing-table", "", None, f"The data model has table {t.name} ({t.entity}), but the schema does not create it.",
                f"Create table {t.name} as the data model describes.", f"table:{t.name}")
            continue
        if st.columns is None:
            continue
        where = (st.path, st.line)
        for f in t.fields:
            c = st.columns.get(f.name)
            if c is None:
                add(CONFIRMED, "dm-missing-field", *where, f"The data model has {t.name}.{f.name} ({f.type}), but table {t.name} has no such column.",
                    f"Add the column {f.name} to {t.name}.", f"field:{t.name}.{f.name}")
                continue
            family = _families(c.type)
            good, loose = _COMPATIBLE[f.type]
            if family is not None and family not in good:
                certainty = WARNING if family in loose else CONFIRMED
                add(certainty, "dm-type-mismatch", st.path, c.line, f"{t.name}.{f.name} is {f.type} in the data model but {c.type} in the schema.",
                    "Use a column type that matches the data model, or correct the model.", f"type:{t.name}.{f.name}")
            primary = f.name in st.primary_key
            if f.required and not (c.not_null or primary):
                add(CONFIRMED, "dm-not-null-missing", st.path, c.line, f"{t.name}.{f.name} is required in the data model, but the schema allows NULL.",
                    "Declare the column NOT NULL.", f"notnull:{t.name}.{f.name}")
            elif not f.required and c.not_null and not primary:
                add(WARNING, "dm-unexpected-not-null", st.path, c.line, f"{t.name}.{f.name} is optional in the data model, but the schema makes it NOT NULL.",
                    "Drop NOT NULL, or mark the field required in the data model.", f"optional:{t.name}.{f.name}")
            if f.unique and not _schema_unique(st, [f.name], review.indexes):
                fk_reported.add((t.name, f.name, "unique"))
                add(CONFIRMED, "dm-unique-missing", st.path, c.line, f"{t.name}.{f.name} is unique in the data model, but nothing in the schema enforces it.",
                    "Declare it UNIQUE or create a unique index.", f"unique:{t.name}.{f.name}")
            elif not f.unique and not primary and _schema_unique(st, [f.name], review.indexes) and not any(f.name in u for u in t.unique):
                add(SUGGESTION, "dm-unexpected-unique", st.path, c.line, f"{t.name}.{f.name} is unique in the schema but not in the data model.",
                    "Mark it unique in the data model, or drop the constraint.", f"extra-unique:{t.name}.{f.name}")
            actual = _schema_fk(st, f.name, tables)
            if f.references:
                want = tuple(f.references.split("."))
                if actual is None:
                    fk_reported.add((t.name, f.name))
                    add(CONFIRMED, "dm-foreign-key-missing", st.path, c.line, f"{t.name}.{f.name} references {f.references} in the data model, but the schema has no foreign key on it.",
                        f"Declare {f.name} REFERENCES {want[0]}({want[1]}).", f"fk:{t.name}.{f.name}")
                elif actual != want:
                    fk_reported.add((t.name, f.name))
                    add(CONFIRMED, "dm-foreign-key-mismatch", st.path, c.line,
                        f"{t.name}.{f.name} references {f.references} in the data model, but {actual[0]}({actual[1]}) in the schema.",
                        "Make the foreign key point where the data model says.", f"fk:{t.name}.{f.name}")
            elif actual is not None:
                add(WARNING, "dm-unexpected-foreign-key", st.path, c.line, f"The schema makes {t.name}.{f.name} a foreign key to {actual[0]}, which the data model does not.",
                    "Add the reference to the data model, or drop it from the schema.", f"extra-fk:{t.name}.{f.name}")
        for name, c in st.columns.items():
            if t.field_named(name) is None:
                add(WARNING, "dm-unexpected-field", st.path, c.line, f"Table {t.name} has column {name}, which the data model does not have.",
                    "Add it to the data model, or remove it from the schema.", f"extra-field:{t.name}.{name}")
        if sorted(st.primary_key) != sorted(t.primary_key):
            add(CONFIRMED, "dm-primary-key-mismatch", *where,
                f"The primary key of {t.name} is ({', '.join(t.primary_key)}) in the data model but " + (f"({', '.join(st.primary_key)})" if st.primary_key else "missing") + " in the schema.",
                "Declare the primary key the data model gives.", f"pk:{t.name}")
        for cols in t.unique:
            if not _schema_unique(st, cols, review.indexes):
                add(CONFIRMED, "dm-unique-missing", *where, f"The data model makes ({', '.join(cols)}) unique in {t.name}, but nothing in the schema enforces it.",
                    f"Add UNIQUE ({', '.join(cols)}).", f"unique:{t.name}.{cols}")
        for cols in t.indexes:
            candidates = [st.primary_key] + st.uniques + st.inline_indexes + [list(ix.columns) for ix in review.indexes if ix.table == t.name]
            if not any(list(k[:len(cols)]) == cols for k in candidates if k):
                add(WARNING, "dm-index-missing", *where, f"The data model indexes {t.name} ({', '.join(cols)}), but the schema has no index starting with those columns.",
                    f"CREATE INDEX idx_{t.name}_{'_'.join(cols)} ON {t.name} ({', '.join(cols)});", f"index:{t.name}.{cols}")
    for name, st in sorted(tables.items()):
        if model.table(name) is None and not name.startswith("sqlite_"):
            add(WARNING, "dm-unexpected-table", st.path, st.line, f"The schema creates table {name}, which the data model does not have.",
                "Add it to the data model, or remove it from the schema.", f"extra-table:{name}")
    for r in model.relationships:
        if r.cardinality == "many-to-many":
            join = tables.get(r.via)
            linked = {fk.table for fk in join.foreign_keys} if join is not None else set()
            if join is not None and not {r.from_table, r.to_table} <= linked:
                add(CONFIRMED, "dm-relationship-mismatch", join.path, join.line,
                    f"{r.from_table} and {r.to_table} are many-to-many through {r.via} in the data model, but {r.via} does not reference both in the schema.",
                    f"Give {r.via} foreign keys to {r.from_table} and {r.to_table}.", f"rel:{r.via}")
            continue
        child = tables.get(r.to_table)
        if child is None or child.columns is None or (r.to_table, r.field) in fk_reported or r.field not in child.columns:
            continue   # already reported as a missing table, field or foreign key
        actual = _schema_fk(child, r.field, tables)
        if actual is None or actual[0] != r.from_table:
            add(CONFIRMED, "dm-relationship-mismatch", child.path, child.columns[r.field].line,
                f"The data model links {r.from_table} {r.cardinality} {r.to_table} through {r.to_table}.{r.field}, but the schema does not make {r.field} reference {r.from_table}.",
                f"Declare {r.to_table}.{r.field} REFERENCES {r.from_table}.", f"rel:{r.to_table}.{r.field}")
            continue
        unique = r.field in child.primary_key and len(child.primary_key) == 1 or _schema_unique(child, [r.field], review.indexes)
        if r.cardinality == "one-to-one" and not unique and (r.to_table, r.field, "unique") not in fk_reported:
            add(CONFIRMED, "dm-relationship-mismatch", child.path, child.columns[r.field].line,
                f"{r.from_table} one-to-one {r.to_table} in the data model, but {r.to_table}.{r.field} is not unique in the schema, so one {r.from_table} can have many.",
                f"Make {r.to_table}.{r.field} UNIQUE.", f"rel:{r.to_table}.{r.field}")
        elif r.cardinality == "one-to-many" and unique:
            add(WARNING, "dm-relationship-mismatch", child.path, child.columns[r.field].line,
                f"{r.from_table} one-to-many {r.to_table} in the data model, but {r.to_table}.{r.field} is unique in the schema, which allows only one.",
                "Drop the uniqueness, or make the relationship one-to-one.", f"rel:{r.to_table}.{r.field}")
    order = {c: i for i, c in enumerate(CERTAINTIES)}
    out.sort(key=lambda f: (order[f.certainty], f.path, f.line or 0, f.rule))
    return out[:MAX_FINDINGS]


# ------------------------------------------------------------------------------------------------ for the Reviewer

def to_review_findings(review, finding_class) -> list:
    """The findings (of a DatabaseReview, or a list of DbFinding) as the Reviewer's Finding objects: confirmed -> major,
    warning/suggestion -> minor; the message starts with the certainty."""
    findings = review.findings if isinstance(review, DatabaseReview) else review
    return [finding_class(f.path, f.line, SEVERITY[f.certainty], f.rule, f"{LABEL[f.certainty]}: {f.message}", f.recommendation, f.certainty)
            for f in findings]


def is_database_path(path: str, text: str | None = None) -> bool:
    """Whether a file can affect the database review: a .sql file, or Python that defines models or holds SQL."""
    if path.lower().endswith(".sql"):
        return True
    return path.endswith(".py") and text is not None and bool(_PY_MARKERS.search(text))


def compare(before: DatabaseReview, after: DatabaseReview) -> tuple[list, int]:
    """(findings of `after` that `before` did not have, how many `after` findings were already there). Compared without line numbers."""
    old = {f.key() for f in before.findings}
    new = [f for f in after.findings if f.key() not in old]
    return new, len(after.findings) - len(new)
