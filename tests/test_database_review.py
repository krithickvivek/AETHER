"""The Reviewer's database specialist (aether/database_review.py): schema, key, foreign-key, index, duplicate and migration checks, and the
model/query consistency checks. It reads text only: no SQL is executed and no database is opened.

Unit tests call review_database on texts. The Reviewer tests run the real ReviewerAgent on a workspace. The engineering tests run real
engineering runs through the API with the restricted test runner and a scripted code model, as tests/test_engineering_model.py does.
"""

import hashlib
import json
import sqlite3
import unittest
from pathlib import Path
from unittest import mock

from aether.context import DONE
from aether.database_review import (
    CONFIRMED, SUGGESTION, WARNING, compare, migration_info, review_database, split_statements, tokenize,
)
from aether.orchestration import AGENT_CATALOG
from aether.reviewer import NOTES_KEY, ReviewerAgent, report_from_json, review_files
from tests.verification_support import CLEAN, ProjectCase

VALID_SCHEMA = """-- shop schema (SQLite)
CREATE TABLE IF NOT EXISTS customers (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT    NOT NULL UNIQUE,
    name  TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    total       REAL    NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS order_tags (
    order_id INTEGER NOT NULL REFERENCES orders(id),
    tag      TEXT    NOT NULL,
    PRIMARY KEY (order_id, tag)
);

CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders (customer_id);
"""

VALID_STORE = '''"""Order storage."""
import sqlite3


def connect(path):
    """Open the database. Update the cache from the list when it changes."""
    return sqlite3.connect(path)


def add_order(conn, customer_id, total):
    conn.execute("INSERT INTO orders (customer_id, total) VALUES (?, ?)", (customer_id, total))


def totals_by_year(conn):
    return conn.execute("SELECT EXTRACT(YEAR FROM created_at), SUM(total) FROM orders GROUP BY 1").fetchall()


def recent(conn, table):
    return conn.execute(f"SELECT * FROM {table} WHERE id > ?", (1,)).fetchall()


def upsert_tag(conn, order_id, tag):
    conn.execute("INSERT INTO order_tags (order_id, tag) VALUES (?, ?) ON CONFLICT(order_id, tag) DO UPDATE SET tag = excluded.tag", (order_id, tag))


def tables(conn):
    return conn.execute("WITH names AS (SELECT name FROM sqlite_master) SELECT name FROM names").fetchall()
'''


def by_rule(review, rule):
    return [f for f in review.findings if f.rule == rule]


def certainty_of(review, rule):
    return {f.certainty for f in by_rule(review, rule)}


class ValidSchemaTests(unittest.TestCase):
    def test_a_valid_schema_with_its_queries_has_no_finding_and_is_described(self):
        review = review_database({"db/schema.sql": VALID_SCHEMA, "shop/store.py": VALID_STORE})
        self.assertEqual(review.state, "analysed")
        self.assertEqual(review.findings, [], [(f.rule, f.message) for f in review.findings])
        summary = review.summary
        self.assertEqual(summary["dialect"], "sqlite")
        tables = {t["name"]: t for t in summary["tables"]}
        self.assertEqual(set(tables), {"customers", "orders", "order_tags"})
        self.assertEqual([c["name"] for c in tables["orders"]["columns"]], ["id", "customer_id", "total", "created_at"])
        self.assertEqual(tables["orders"]["primary_key"], ["id"])
        self.assertEqual(tables["order_tags"]["primary_key"], ["order_id", "tag"])
        self.assertEqual(tables["orders"]["foreign_keys"], [{"columns": ["customer_id"], "table": "customers", "ref_columns": ["id"]}])
        self.assertEqual((tables["orders"]["path"], tables["orders"]["line"]), ("db/schema.sql", 8))
        self.assertEqual(summary["indexes"][0]["columns"], ["customer_id"])
        self.assertEqual(summary["counts"], {"confirmed": 0, "warning": 0, "suggestion": 0})

    def test_the_built_in_templates_have_no_finding(self):
        root = Path(__file__).resolve().parents[1] / "aether" / "templates"
        for name in ("library_api", "todo_web"):
            texts = {p.relative_to(root / name).as_posix()[:-5]: p.read_text(encoding="utf-8") for p in (root / name).rglob("*.tmpl")}
            review = review_database(texts)
            self.assertEqual(review.state, "analysed", name)
            self.assertEqual(review.findings, [], (name, [(f.rule, f.message) for f in review.findings]))


class PrimaryKeyTests(unittest.TestCase):
    def test_a_table_without_a_primary_key_is_a_warning_with_its_line(self):
        review = review_database({"schema.sql": "CREATE TABLE events (\n  at TEXT,\n  note TEXT\n);\n"})
        [finding] = by_rule(review, "db-no-primary-key")
        self.assertEqual((finding.certainty, finding.path, finding.line), (WARNING, "schema.sql", 1))

    def test_a_unique_not_null_key_makes_it_a_suggestion(self):
        review = review_database({"schema.sql": "CREATE TABLE codes (code TEXT NOT NULL UNIQUE, label TEXT);"})
        self.assertEqual(certainty_of(review, "db-no-primary-key"), {SUGGESTION})

    def test_without_rowid_and_no_key_or_two_keys_are_confirmed(self):
        review = review_database({"schema.sql": "CREATE TABLE a (x TEXT) WITHOUT ROWID;\n"
                                                "CREATE TABLE b (id INTEGER PRIMARY KEY, code TEXT PRIMARY KEY);\n"
                                                "CREATE TABLE c (id INTEGER PRIMARY KEY, name TEXT, name TEXT);\n"})
        self.assertEqual(certainty_of(review, "db-no-primary-key"), {CONFIRMED})
        self.assertEqual(certainty_of(review, "db-multiple-primary-keys"), {CONFIRMED})
        [dup] = by_rule(review, "db-duplicate-column")
        self.assertEqual((dup.certainty, dup.line), (CONFIRMED, 3))

    def test_a_key_on_a_column_the_table_does_not_have_is_confirmed(self):
        review = review_database({"schema.sql": "CREATE TABLE t (a INTEGER, b TEXT, PRIMARY KEY (a, c));"})
        [finding] = by_rule(review, "db-constraint-unknown-column")
        self.assertIn("column c", finding.message)

    def test_autoincrement_needs_integer_primary_key(self):
        review = review_database({"schema.sql": "CREATE TABLE t (id INT PRIMARY KEY AUTOINCREMENT);"})
        self.assertEqual(certainty_of(review, "db-invalid-autoincrement"), {CONFIRMED})


class ForeignKeyTests(unittest.TestCase):
    BASE = "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL, handle TEXT UNIQUE);\n"

    def review(self, sql, **extra):
        return review_database({"schema.sql": self.BASE + sql, **extra})

    def test_a_reference_to_a_missing_table_is_confirmed_at_its_line(self):
        review = self.review("CREATE TABLE posts (\n  id INTEGER PRIMARY KEY,\n  author_id INTEGER REFERENCES authors(id)\n);\nCREATE INDEX i ON posts (author_id);\n")
        [finding] = by_rule(review, "db-fk-unknown-table")
        self.assertEqual((finding.certainty, finding.line), (CONFIRMED, 4))
        self.assertIn("authors", finding.message)

    def test_a_reference_to_a_missing_column_is_confirmed(self):
        review = self.review("CREATE TABLE posts (id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(uid));\nCREATE INDEX i ON posts (user_id);")
        self.assertEqual(certainty_of(review, "db-fk-unknown-column"), {CONFIRMED})

    def test_a_reference_to_a_column_that_is_not_unique_is_confirmed_and_a_unique_one_is_not(self):
        review = self.review("CREATE TABLE posts (id INTEGER PRIMARY KEY, by_email TEXT REFERENCES users(email), by_handle TEXT REFERENCES users(handle));\n"
                             "CREATE INDEX i1 ON posts (by_email);\nCREATE INDEX i2 ON posts (by_handle);")
        findings = by_rule(review, "db-fk-not-unique")
        self.assertEqual(len(findings), 1)
        self.assertIn("users(email)", findings[0].message)
        self.assertEqual(findings[0].certainty, CONFIRMED)

    def test_an_implicit_reference_needs_a_primary_key_and_matching_column_counts(self):
        review = review_database({"schema.sql": "CREATE TABLE tags (label TEXT);\nCREATE TABLE t (id INTEGER PRIMARY KEY, tag TEXT REFERENCES tags);\n"
                                                "CREATE TABLE pairs (a INTEGER, b INTEGER, PRIMARY KEY (a, b));\n"
                                                "CREATE TABLE u (id INTEGER PRIMARY KEY, a INTEGER, FOREIGN KEY (a) REFERENCES pairs (a, b));\n"})
        self.assertEqual(certainty_of(review, "db-fk-no-target-key"), {CONFIRMED})
        self.assertEqual(certainty_of(review, "db-fk-column-count"), {CONFIRMED})

    def test_type_mismatch_is_a_warning(self):
        review = self.review("CREATE TABLE posts (id INTEGER PRIMARY KEY, user_id TEXT REFERENCES users(id));\nCREATE INDEX i ON posts (user_id);")
        self.assertEqual(certainty_of(review, "db-fk-type-mismatch"), {WARNING})

    def test_a_table_in_another_schema_is_not_claimed_and_a_model_only_table_is_a_warning(self):
        model = 'class Team(Base):\n    __tablename__ = "teams"\n    id = Column(Integer, primary_key=True)\n'
        review = self.review("CREATE TABLE posts (id INTEGER PRIMARY KEY, owner UUID REFERENCES auth.users(id), team_id INTEGER REFERENCES teams(id));\n"
                             "CREATE INDEX i1 ON posts (owner);\nCREATE INDEX i2 ON posts (team_id);", **{"models.py": model})
        self.assertEqual(certainty_of(review, "db-fk-unknown-table"), {WARNING})
        self.assertNotIn("auth", " ".join(f.message for f in review.findings))


class IndexTests(unittest.TestCase):
    def test_an_unindexed_foreign_key_is_a_warning_that_names_the_index_to_create(self):
        review = review_database({"schema.sql": "CREATE TABLE users (id INTEGER PRIMARY KEY);\n"
                                                "CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id));\n"})
        [finding] = by_rule(review, "db-fk-unindexed")
        self.assertEqual((finding.certainty, finding.line), (WARNING, 2))
        self.assertIn("CREATE INDEX idx_orders_user_id ON orders (user_id)", finding.recommendation)

    def test_a_leading_key_column_counts_as_indexed_and_a_second_one_does_not(self):
        review = review_database({"schema.sql": "CREATE TABLE a (id INTEGER PRIMARY KEY);\nCREATE TABLE b (id INTEGER PRIMARY KEY);\n"
                                                "CREATE TABLE ab (a_id INTEGER REFERENCES a(id), b_id INTEGER REFERENCES b(id), PRIMARY KEY (a_id, b_id));\n"})
        findings = by_rule(review, "db-fk-unindexed")
        self.assertEqual([f.message.split(" have")[0] for f in findings], ["Foreign key column(s) ab(b_id)"])

    def test_index_on_unknown_columns_tables_names_and_repeats(self):
        review = review_database({"schema.sql": "CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT, b TEXT);\n"
                                                "CREATE INDEX i_missing ON t (c);\n"
                                                "CREATE INDEX i_table ON nowhere (a);\n"
                                                "CREATE INDEX i_a ON t (a);\n"
                                                "CREATE INDEX i_a ON t (b);\n"
                                                "CREATE INDEX i_a_again ON t (a);\n"
                                                "CREATE UNIQUE INDEX i_pk ON t (id);\n"})
        self.assertEqual(certainty_of(review, "db-index-unknown-column"), {CONFIRMED})
        self.assertEqual(certainty_of(review, "db-unknown-table"), {CONFIRMED})
        self.assertEqual(certainty_of(review, "db-duplicate-index"), {CONFIRMED, WARNING})   # a reused name fails; the same columns twice is wasteful
        self.assertEqual(certainty_of(review, "db-redundant-index"), {SUGGESTION})
        lines = {f.line for f in by_rule(review, "db-index-unknown-column")}
        self.assertEqual(lines, {2})


class DuplicateDefinitionTests(unittest.TestCase):
    T1 = "CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT);\n"

    def test_the_same_table_twice_in_one_file_fails(self):
        review = review_database({"schema.sql": self.T1 + self.T1})
        [finding] = by_rule(review, "db-duplicate-table")
        self.assertEqual((finding.certainty, finding.line), (CONFIRMED, 2))

    def test_if_not_exists_with_a_different_definition_is_a_silent_conflict(self):
        review = review_database({"schema.sql": "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT);\n"
                                                "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT, pinned INTEGER);\n"})
        self.assertEqual(certainty_of(review, "db-conflicting-definition"), {CONFIRMED})

    def test_across_files_a_conflict_is_a_warning_and_an_identical_copy_a_suggestion(self):
        review = review_database({"a.sql": "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT);",
                                  "b.sql": "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, text TEXT);",
                                  "c.sql": "CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY, body TEXT);"})
        self.assertEqual(certainty_of(review, "db-conflicting-definition"), {WARNING})
        self.assertEqual(certainty_of(review, "db-duplicate-definition"), {SUGGESTION})


class MigrationTests(unittest.TestCase):
    def test_versions_and_folders_are_recognised(self):
        self.assertEqual(migration_info("db/migrations/0002_add_x.sql").version, (2,))
        self.assertEqual(migration_info("sql/V1_2__init.sql").version, (1, 2))
        self.assertTrue(migration_info("migrations/0003_x.down.sql").down)
        self.assertEqual(migration_info("migrations/20240101_create/up.sql").version, (20240101,))
        self.assertTrue(migration_info("migrations/20240101_create/down.sql").down)
        self.assertIsNone(migration_info("db/schema.sql"))

    def test_a_migration_that_uses_a_table_only_a_later_one_creates_is_confirmed(self):
        review = review_database({
            "migrations/0001_users_index.sql": "CREATE INDEX idx_users_email ON users (email);\n",
            "migrations/0002_users.sql": "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL);\n",
        })
        [finding] = by_rule(review, "db-migration-order")
        self.assertEqual((finding.certainty, finding.path, finding.line), (CONFIRMED, "migrations/0001_users_index.sql", 1))
        self.assertIn("migrations/0002_users.sql", finding.message)
        self.assertEqual([m["path"] for m in review.summary["files"]["migrations"]], ["migrations/0001_users_index.sql", "migrations/0002_users.sql"])

    def test_migrations_are_applied_in_version_order_not_name_order(self):
        review = review_database({
            "migrations/9_add_note.sql": "ALTER TABLE items ADD COLUMN note TEXT;\n",
            "migrations/10_more.sql": "ALTER TABLE items ADD COLUMN extra TEXT;\n",
            "migrations/1_items.sql": "CREATE TABLE items (id INTEGER PRIMARY KEY);\n",
        })
        self.assertEqual(by_rule(review, "db-migration-order"), [])
        self.assertEqual(certainty_of(review, "db-migration-name-order"), {WARNING})
        items = next(t for t in review.summary["tables"] if t["name"] == "items")
        self.assertEqual([c["name"] for c in items["columns"]], ["id", "note", "extra"])

    def test_duplicate_versions_unversioned_files_and_down_migrations(self):
        review = review_database({
            "migrations/0001_a.sql": "CREATE TABLE a (id INTEGER PRIMARY KEY);",
            "migrations/0001_b.sql": "CREATE TABLE b (id INTEGER PRIMARY KEY);",
            "migrations/cleanup.sql": "DROP TABLE IF EXISTS old_stuff;",
            "migrations/0002_c.down.sql": "DROP TABLE nothing_here;",
        })
        self.assertEqual(certainty_of(review, "db-migration-duplicate-version"), {CONFIRMED})
        self.assertEqual(certainty_of(review, "db-migration-unversioned"), {WARNING})
        self.assertEqual(review.summary["files"]["down_migrations"], ["migrations/0002_c.down.sql"])
        self.assertEqual(by_rule(review, "db-unknown-table"), [], "a down migration is listed, not applied")

    def test_column_changes_that_fail_when_applied(self):
        review = review_database({
            "migrations/001_init.sql": "CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT);",
            "migrations/002_alter.sql": "ALTER TABLE t ADD COLUMN name TEXT;\nALTER TABLE t ADD COLUMN code TEXT NOT NULL;\n"
                                        "ALTER TABLE t DROP COLUMN ghost;\nALTER TABLE t ADD COLUMN slug TEXT UNIQUE;\nALTER TABLE t ADD COLUMN ok TEXT NOT NULL DEFAULT '';\n",
        })
        self.assertEqual({(f.rule, f.line) for f in review.findings if f.path == "migrations/002_alter.sql"},
                         {("db-duplicate-column", 1), ("db-not-null-without-default", 2), ("db-unknown-column", 3), ("db-incompatible-alter", 4)})
        self.assertTrue(all(f.certainty == CONFIRMED for f in review.findings if f.path == "migrations/002_alter.sql"), "SQLite (AUTOINCREMENT) refuses each of them")

    def test_not_null_without_default_is_only_a_warning_when_the_database_is_not_known(self):
        review = review_database({"migrations/001.sql": "CREATE TABLE t (id INTEGER PRIMARY KEY);", "migrations/002.sql": "ALTER TABLE t ADD COLUMN code TEXT NOT NULL;"})
        self.assertEqual(certainty_of(review, "db-not-null-without-default"), {WARNING})

    def test_schema_file_and_migrations_that_disagree(self):
        review = review_database({
            "schema.sql": "CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT, extra TEXT);\nCREATE TABLE only_here (id INTEGER PRIMARY KEY);",
            "migrations/001.sql": "CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT);",
        })
        messages = [f.message for f in by_rule(review, "db-schema-migration-drift")]
        self.assertEqual(certainty_of(review, "db-schema-migration-drift"), {WARNING})
        self.assertTrue(any("only the schema file has extra" in m for m in messages), messages)
        self.assertTrue(any("only_here" in m for m in messages), messages)


class MalformedSqlTests(unittest.TestCase):
    def test_an_unclosed_parenthesis_is_confirmed_and_the_next_statement_is_still_read(self):
        review = review_database({"schema.sql": "CREATE TABLE a (id INTEGER PRIMARY KEY, name TEXT;\nCREATE TABLE b (id INTEGER PRIMARY KEY);\n"})
        [finding] = by_rule(review, "db-malformed-sql")
        self.assertEqual((finding.certainty, finding.line), (CONFIRMED, 1))
        self.assertEqual([t["name"] for t in review.summary["tables"]], ["b"])

    def test_an_unclosed_string_and_an_empty_column_entry(self):
        review = review_database({"a.sql": "CREATE TABLE a (id INTEGER PRIMARY KEY, name TEXT DEFAULT 'x);\n",
                                  "b.sql": "CREATE TABLE b (id INTEGER PRIMARY KEY,, name TEXT);\n"})
        self.assertEqual({(f.path, f.certainty) for f in by_rule(review, "db-malformed-sql")}, {("a.sql", CONFIRMED), ("b.sql", CONFIRMED)})

    def test_statements_it_does_not_interpret_never_break_the_review(self):
        sql = ("PRAGMA foreign_keys = ON;\nCREATE VIEW v AS SELECT 1;\nCREATE TRIGGER trg AFTER INSERT ON t BEGIN UPDATE t SET n = n + 1; END;\n"
               "CREATE TABLE t (id INTEGER PRIMARY KEY, n INTEGER, \"key\" TEXT, label TEXT DEFAULT 'a;b', [index] TEXT);\n"
               "INSERT INTO t (n) VALUES (1);\nCREATE FUNCTION f() RETURNS int AS $$ SELECT 1; $$ LANGUAGE sql;\nCREATE TABLEX nonsense;\n")
        review = review_database({"schema.sql": sql})
        self.assertEqual(by_rule(review, "db-malformed-sql"), [])
        table = review.summary["tables"][0]
        self.assertEqual([c["name"] for c in table["columns"]], ["id", "n", "key", "label", "index"])

    def test_tokenizer_and_splitter(self):
        statements, errors = split_statements(tokenize("SELECT ';' -- x;\n; /* ; */ SELECT 2;"))
        self.assertEqual(len(statements), 2)
        self.assertEqual(errors, [])


class ModelAndQueryTests(unittest.TestCase):
    SCHEMA = ("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT NOT NULL, created TEXT NOT NULL);\n"
              "CREATE TABLE posts (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), body TEXT);\nCREATE INDEX i ON posts (user_id);\n")

    def test_sqlalchemy_models_against_the_schema(self):
        models = ('from sqlalchemy import Column, ForeignKey, Integer, String\nfrom sqlalchemy.orm import Mapped, mapped_column\n\n\n'
                  'class User(Base):\n    __tablename__ = "users"\n    id = Column(Integer, primary_key=True)\n    email = Column(String)\n    nickname = Column(String)\n\n\n'
                  'class Post(Base):\n    __tablename__ = "posts"\n    id: Mapped[int] = mapped_column(primary_key=True)\n    user_id = Column(Integer, ForeignKey("users.id"))\n'
                  '    body: Mapped[str]\n    group_id = Column(Integer, ForeignKey("groups.id"))\n\n\n'
                  'class Comment(Base):\n    __tablename__ = "comments"\n    id = Column(Integer, primary_key=True)\n')
        review = review_database({"schema.sql": self.SCHEMA, "app/models.py": models})
        self.assertEqual(certainty_of(review, "db-model-column-missing"), {WARNING})
        self.assertEqual({f.message.split(" has column ")[1].split(",")[0] for f in by_rule(review, "db-model-column-missing")}, {"nickname", "group_id"})
        self.assertEqual(certainty_of(review, "db-model-required-column-missing"), {WARNING})   # users.created is NOT NULL and not in the model
        [fk] = by_rule(review, "db-model-fk-unknown-table")
        self.assertEqual((fk.certainty, fk.path, fk.line), (CONFIRMED, "app/models.py", 17))
        self.assertEqual(certainty_of(review, "db-model-table-missing"), {WARNING})
        self.assertEqual({m["name"] for m in review.summary["models"]}, {"User", "Post", "Comment"})

    def test_queries_in_code_against_the_schema(self):
        code = ('import sqlite3\n\n\ndef add(conn, email):\n    conn.execute("INSERT INTO users (email, nickname) VALUES (?, ?)", (email, email))\n\n\n'
                'def touch(conn, i):\n    conn.execute("UPDATE posts SET body = ?, edited = 1 WHERE id = ?", ("x", i))\n\n\n'
                'def missing(conn):\n    return conn.execute("SELECT * FROM archive").fetchall()\n')
        review = review_database({"schema.sql": self.SCHEMA, "app/store.py": code})
        unknown = by_rule(review, "db-query-unknown-column")
        self.assertEqual({(f.line, f.certainty) for f in unknown}, {(5, CONFIRMED), (9, CONFIRMED)})
        self.assertTrue(any("nickname" in f.message for f in unknown) and any("edited" in f.message for f in unknown))
        self.assertEqual(certainty_of(review, "db-insert-missing-required"), {WARNING})   # created is NOT NULL with no default
        [table] = by_rule(review, "db-query-unknown-table")
        self.assertEqual((table.certainty, table.line), (WARNING, 13))

    def test_tables_created_in_python_are_the_schema_and_guarded_upgrades_are_not_confirmed(self):
        code = ('import sqlite3\n\nSCHEMA = """\nCREATE TABLE IF NOT EXISTS tasks (\n    id INTEGER PRIMARY KEY AUTOINCREMENT,\n    title TEXT NOT NULL\n);\n"""\n\n\n'
                'def upgrade(conn):\n    try:\n        conn.execute("ALTER TABLE tasks ADD COLUMN title TEXT")\n    except sqlite3.OperationalError:\n        pass\n\n\n'
                'def add(conn, t):\n    conn.execute("INSERT INTO tasks (title, due) VALUES (?, ?)", (t, None))\n')
        review = review_database({"app/db.py": code})
        self.assertEqual([t["name"] for t in review.summary["tables"]], ["tasks"])
        self.assertEqual(review.summary["files"]["python"], ["app/db.py"])
        self.assertEqual(certainty_of(review, "db-duplicate-column"), {WARNING}, "a statement in code may be guarded: not confirmed")
        self.assertEqual(certainty_of(review, "db-query-unknown-column"), {CONFIRMED})


class FalsePositiveTests(unittest.TestCase):
    def test_text_that_only_looks_like_sql_is_not_read_as_sql(self):
        code = ('"""Select a user from the list. Update the cache from the file."""\n\n\ndef f(name, table):\n'
                '    """Create table rows from the input."""\n    print("Select the user from the menu")\n'
                '    q = "INSERT INTO t (a, " + name + ") VALUES (1, 2)"\n    r = f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, x TEXT"\n    return q, r\n')
        review = review_database({"schema.sql": "CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT);", "app.py": code})
        self.assertEqual(review.findings, [], [(f.rule, f.message) for f in review.findings])

    def test_keys_unique_targets_mysql_inline_keys_and_quoted_names(self):
        sql = ("CREATE TABLE `users` (`id` INT NOT NULL AUTO_INCREMENT, `email` VARCHAR(200) NOT NULL, PRIMARY KEY (`id`), UNIQUE KEY `uq_email` (`email`)) ENGINE=InnoDB;\n"
               "CREATE TABLE `orders` (`id` INT NOT NULL AUTO_INCREMENT, `user_id` INT NOT NULL, `key` VARCHAR(20), PRIMARY KEY (`id`), KEY `idx_user` (`user_id`),"
               " CONSTRAINT `fk_user` FOREIGN KEY (`user_id`) REFERENCES `users` (`id`)) ENGINE=InnoDB;\n")
        review = review_database({"schema.sql": sql})
        self.assertEqual(review.summary["dialect"], "mysql")
        self.assertEqual(review.findings, [], [(f.rule, f.message) for f in review.findings])
        orders = next(t for t in review.summary["tables"] if t["name"] == "orders")
        self.assertIn("key", [c["name"] for c in orders["columns"]])

    def test_postgres_schema_with_serial_and_qualified_names(self):
        sql = ("CREATE TABLE public.accounts (id BIGSERIAL PRIMARY KEY, owner UUID NOT NULL REFERENCES auth.users (id));\n"
               "CREATE INDEX accounts_owner_idx ON public.accounts USING btree (owner);\n"
               "CREATE TABLE public.entries (id BIGSERIAL PRIMARY KEY, account_id BIGINT NOT NULL REFERENCES public.accounts (id) ON DELETE CASCADE, amount NUMERIC(12, 2) NOT NULL);\n"
               "CREATE INDEX ON public.entries (account_id);\n")
        review = review_database({"db/schema.sql": sql})
        self.assertEqual(review.summary["dialect"], "postgresql")
        self.assertEqual(review.findings, [], [(f.rule, f.message) for f in review.findings])

    def test_mixed_dialects_are_reported_once(self):
        review = review_database({"a.sql": "CREATE TABLE a (id INTEGER PRIMARY KEY AUTOINCREMENT);", "b.sql": "CREATE TABLE b (id SERIAL PRIMARY KEY);"})
        self.assertEqual(len(by_rule(review, "db-mixed-dialects")), 1)
        self.assertEqual(review.summary["dialect"], "mixed")


class NoDatabaseTests(ProjectCase):
    def test_a_project_without_database_files_says_so_and_nothing_else_changes(self):
        review = review_database(CLEAN)
        self.assertEqual((review.state, review.findings), ("none", []))
        self.assertIn("No database files were found", review.summary["message"])
        report = review_files(self.make_run(CLEAN), CLEAN)
        self.assertEqual(report.verdict, "ok")
        self.assertEqual(report.counts(), {"blocker": 0, "major": 0, "minor": 0})
        self.assertEqual(report.database["state"], "none")
        self.assertNotIn("The SQL was read", " ".join(report.not_checked))

    def test_compare_reports_only_new_findings(self):
        old = review_database({"schema.sql": "CREATE TABLE a (x TEXT);"})
        new = review_database({"schema.sql": "CREATE TABLE a (x TEXT);\n\nCREATE TABLE b (id INTEGER PRIMARY KEY, a_id INTEGER REFERENCES missing(id));"})
        introduced, already = compare(old, new)
        self.assertEqual({f.rule for f in introduced}, {"db-fk-unknown-table"})
        self.assertEqual(already, 1)


class ReviewerIntegrationTests(ProjectCase):
    BROKEN = {**CLEAN, "db/schema.sql": "CREATE TABLE users (id INTEGER PRIMARY KEY);\n"
                                        "CREATE TABLE posts (id INTEGER PRIMARY KEY, author INTEGER REFERENCES authors(id));\nCREATE INDEX i ON posts (author);\n"}

    def test_confirmed_findings_are_major_with_their_certainty_and_the_verdict_follows(self):
        report = review_files(self.make_run(self.BROKEN), self.BROKEN)
        [finding] = [f for f in report.findings if f.rule == "db-fk-unknown-table"]
        self.assertEqual((finding.severity, finding.certainty, finding.path, finding.line), ("major", "confirmed", "db/schema.sql", 2))
        self.assertTrue(finding.message.startswith("Confirmed: "))
        self.assertEqual(report.verdict, "changes_requested")
        self.assertEqual(report.database["state"], "analysed")
        self.assertIn("The SQL was read, never executed", " ".join(report.not_checked))

    def test_warnings_alone_do_not_change_the_verdict(self):
        files = {**CLEAN, "schema.sql": "CREATE TABLE log (at TEXT, note TEXT);\n"}
        report = review_files(self.make_run(files), files)
        self.assertEqual(report.verdict, "ok")
        [finding] = [f for f in report.findings if f.rule == "db-no-primary-key"]
        self.assertEqual((finding.severity, finding.certainty), ("minor", "warning"))
        self.assertTrue(finding.message.startswith("Warning: "))

    def test_the_reviewer_agent_is_read_only_and_never_opens_a_database(self):
        files = {**self.BROKEN, "db/seed.sql": "DROP TABLE users;\nDELETE FROM posts;\n"}
        context = self.make_run(files)
        before = self.snapshot(context)
        with mock.patch.object(sqlite3, "connect", side_effect=AssertionError("the review must not open a database")):
            result = ReviewerAgent(self.store).run(context)
        self.assertEqual(result.status, DONE, result.detail)
        self.assertEqual(self.snapshot(context), before, "no file changed")
        report = report_from_json(result.notes[NOTES_KEY])
        finding = next(f for f in report.findings if f.rule == "db-fk-unknown-table")
        self.assertEqual(finding.certainty, "confirmed", "the certainty survives storage")
        self.assertEqual({t["name"] for t in report.database["tables"]}, {"posts"}, "the seed's DROP TABLE is read as text: users is gone after it")

    def test_the_api_shows_the_certainty_and_the_database_summary(self):
        from aether_api.presenters import review_view
        context = self.make_run(self.BROKEN)
        result = ReviewerAgent(self.store).run(context)
        context.notes.update(result.notes)
        view = review_view(context)
        finding = next(f for f in view.findings if f.rule == "db-fk-unknown-table")
        self.assertEqual(finding.certainty, "confirmed")
        self.assertEqual(view.database.state, "analysed")
        self.assertEqual(view.database.confirmed, 1)
        self.assertEqual({t.name for t in view.database.tables}, {"users", "posts"})
        self.assertEqual(view.database.schema_files, ["db/schema.sql"])
        clean = self.make_run(CLEAN)
        clean.notes.update(ReviewerAgent(self.store).run(clean).notes)
        self.assertEqual(review_view(clean).database.state, "none")

    def test_a_stored_report_without_database_data_still_loads(self):
        old = json.dumps({"schema": 1, "verdict": "ok", "files_reviewed": 1, "not_checked": [], "source": "x",
                          "findings": [{"path": "a.py", "line": 1, "severity": "minor", "rule": "r", "message": "m", "recommendation": "x"}]})
        report = report_from_json(old)
        self.assertIsNone(report.database)
        self.assertEqual(report.findings[0].certainty, "")

    def test_the_reviewer_catalogue_entry_names_the_specialist_and_no_agent_was_added(self):
        reviewer = next(a for a in AGENT_CATALOG if a["name"] == "Reviewer")
        self.assertTrue(any("Database specialist" in r for r in reviewer["responsibilities"]))
        self.assertTrue(any("migrations" in i for i in reviewer["inputs"]))
        self.assertTrue(any("Database summary" in o for o in reviewer["outputs"]))
        self.assertEqual(len(AGENT_CATALOG), 17)
        self.assertNotIn("Database", [a["name"] for a in AGENT_CATALOG])


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            digest.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes())
    return digest.hexdigest()


try:
    from test_engineering_model import ADDS_A_TEST, ModelCase, block
except ImportError as error:
    if "requirements-api.txt" in str(error):
        raise
    from tests.test_engineering_model import ADDS_A_TEST, ModelCase, block
try:
    from test_ingestion import write
except ImportError:
    from tests.test_ingestion import write


class DatabaseInTheEngineeringReviewTests(ModelCase):
    """A shop with a SQL schema and a sqlite3 store. .sql files cannot be edited in an engineering run, so the change is to the Python that uses
    the schema; the Reviewer checks it against the schema read from the snapshot."""

    EXTRA = {
        "shop/schema.sql": "CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL);\n"
                           "CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id), total REAL NOT NULL);\n"
                           "CREATE INDEX idx_orders_customer ON orders (customer_id);\n"
                           "CREATE TABLE audit_log (at TEXT, note TEXT);\n",   # already in the project: no primary key (a warning that is not this change's)
        "shop/store.py": '"""Order storage (SQLite)."""\n\n\ndef save_order(conn, customer_id, total):\n'
                         '    conn.execute("INSERT INTO orders (customer_id, total) VALUES (?, ?)", (customer_id, total))\n',
    }
    REQUEST = "Add a note argument to save_order in shop/store.py and store it with the order"
    ADDS_NOTE = block("shop/store.py",
                      'def save_order(conn, customer_id, total):\n    conn.execute("INSERT INTO orders (customer_id, total) VALUES (?, ?)", (customer_id, total))',
                      'def save_order(conn, customer_id, total, note=""):\n    conn.execute("INSERT INTO orders (customer_id, total, note) VALUES (?, ?, ?)", (customer_id, total, note))')

    def setUp(self):
        super().setUp()
        for path, text in self.EXTRA.items():
            write(self.project, path, text)
        token = self.preview(path=self.project).json()["preview_token"]
        imported = self.accept(token, path=self.project).json()
        self.project_id, self.snapshot_id = imported["project_id"], imported["snapshot"]["snapshot_id"]
        self.original_hash = _tree_hash(self.project)

    def db_findings(self, view):
        return [f for f in view["review"]["findings"] if f["rule"].startswith("db-")]

    def test_a_query_that_writes_a_column_the_schema_lacks_is_confirmed_sent_back_and_the_edit_is_not_kept(self):
        self.install(self.ADDS_NOTE + ADDS_A_TEST, "I cannot do that.")
        run = self.finished(self.REQUEST)
        events = [(e["agent"], e["action"], e.get("detail", "")) for e in self.get(f"/runs/{run['run_id']}").json()["events"]]
        first = next(d for a, act, d in events if a == "Reviewer" and act == "Independently review the change")
        self.assertTrue(first.startswith("1 blocking finding"), first)
        self.assertIn(("Developer", "Revise files after review"), [(a, act) for a, act, _ in events], "the confirmed finding went back to the Developer")
        correction = self.model.prompts[1]
        self.assertIn("Confirmed: INSERT INTO orders writes column note", correction)
        self.assertIn("(introduced by this change)", correction)
        self.assertNotIn("audit_log", correction, "a problem already in the snapshot is not blamed on the change")
        view = self.engineering(run["run_id"])
        self.assertEqual(self.db_findings(view), [], "the correction failed, so the edit was reverted and nothing of it remains")
        self.assertIn(("reverted", "shop/store.py"), [(f["rule"], f["path"]) for f in view["review"]["findings"]])
        self.assertEqual(_tree_hash(self.project), self.original_hash, "the user's project folder is untouched")

    def test_the_finding_is_in_the_stored_review_while_the_edit_stands(self):
        from aether.engineering import EngineeringReviewer, load_record
        from aether.context import RunStore
        self.install(self.ADDS_NOTE + ADDS_A_TEST, "I cannot do that.")
        run = self.finished(self.REQUEST)
        store = RunStore(self.runs)
        context = store.load(run["run_id"])
        record = load_record(self.runs, self.project_id, run["run_id"])
        copy = self.runs / "projects" / self.project_id / "engineering" / run["run_id"] / "copy"
        (copy / "shop" / "store.py").write_text((self.project / "shop" / "store.py").read_text(encoding="utf-8").replace(
            "(customer_id, total) VALUES (?, ?)\", (customer_id, total))", "(customer_id, totl) VALUES (?, ?)\", (customer_id, total))"), encoding="utf-8")
        for row in record["changes"]:   # make the record describe this edit, as the Developer's would
            if row["path"] == "shop/store.py":
                row["reverted"] = False
                row["after_sha256"] = hashlib.sha256((copy / "shop" / "store.py").read_bytes()).hexdigest()
        from aether.engineering import save_record
        save_record(self.runs, record)
        result = EngineeringReviewer(store).run(context)
        report = report_from_json(result.notes[NOTES_KEY])
        db = [f for f in report.findings if f.rule.startswith("db-")]
        self.assertEqual({(f.rule, f.certainty) for f in db}, {("db-query-unknown-column", "confirmed"), ("db-insert-missing-required", "warning")})
        finding = next(f for f in db if f.certainty == "confirmed")
        self.assertEqual((finding.rule, finding.severity, finding.certainty, finding.path, finding.line), ("db-query-unknown-column", "major", "confirmed", "shop/store.py", 5))
        self.assertIn("totl", finding.message)
        self.assertEqual(report.database["introduced"], 2)
        self.assertEqual(report.database["already_present"], 1, "audit_log's missing primary key was already in the snapshot")
        stored = load_record(self.runs, self.project_id, run["run_id"])["review"]
        self.assertEqual(stored["database"]["introduced"], 2)
        self.assertEqual(next(f for f in stored["findings"] if f["rule"].startswith("db-"))["certainty"], "confirmed")

    def test_the_correction_clears_the_finding(self):
        keeps_columns = block("shop/store.py", "INSERT INTO orders (customer_id, total, note) VALUES (?, ?, ?)\", (customer_id, total, note))",
                              "INSERT INTO orders (customer_id, total) VALUES (?, ?)\", (customer_id, total))")
        self.install(self.ADDS_NOTE + ADDS_A_TEST, keeps_columns)
        run = self.finished(self.REQUEST)
        view = self.engineering(run["run_id"])
        self.assertEqual(self.db_findings(view), [])
        self.assertEqual(view["review"]["blocking"], 0, view["review"])

    def test_a_change_to_code_without_sql_is_not_given_a_database_review(self):
        self.install(block("shop/pricing.py", "    return total - total * percent / 100", "    discount = total * percent / 100\n    return total - discount"))
        run = self.finished("Refactor apply_discount in shop/pricing.py to use a named local variable")
        view = self.engineering(run["run_id"])
        self.assertEqual(self.db_findings(view), [])
        from aether.engineering import load_record
        record = load_record(self.runs, self.project_id, run["run_id"])
        self.assertNotIn("database", record["review"])


if __name__ == "__main__":
    unittest.main()
