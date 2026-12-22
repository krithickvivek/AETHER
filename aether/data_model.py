"""The Architect's data model: a typed, validated description of the tables a project's database should have.

The Architect produces it as part of its ArchitectureSpec (key "data_model"), only when the request needs a database. It is
shown at Checkpoint A with the rest of the architecture, given to the Developer as the design to follow, and checked against
the schema the project actually contains by the Reviewer's database specialist (aether/database_review.check_against_model).

The structure is untrusted when it comes from a model or from storage, so model_from_dict validates all of it and raises
DataModelError with one plain reason: names are identifiers, types come from a small fixed vocabulary, every table has a
primary key, every reference points at a key of an existing table, and every relationship names the foreign key that
carries it.

A stored model is bound to the run it was made for (bind / data_model_status): the run id, the requirement, the approved
plan and the model's own fingerprint. If any of them no longer matches, the model is stale and is not used.
"""

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field

SCHEMA = 1
BINDING_KEY = "data_model_binding"
TYPES = ("integer", "text", "real", "decimal", "boolean", "date", "datetime", "blob", "uuid", "json")
_SYNONYMS = {"int": "integer", "bigint": "integer", "smallint": "integer", "serial": "integer", "string": "text", "str": "text",
             "varchar": "text", "char": "text", "float": "real", "double": "real", "number": "real", "numeric": "decimal",
             "money": "decimal", "bool": "boolean", "timestamp": "datetime", "time": "datetime", "bytes": "blob", "binary": "blob"}
CARDINALITIES = ("one-to-one", "one-to-many", "many-to-many")
MAX_TABLES, MAX_FIELDS, MAX_RELATIONSHIPS, MAX_GROUPS = 30, 40, 60, 20
_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


class DataModelError(ValueError):
    pass


@dataclass
class DataField:
    name: str
    type: str
    required: bool = True
    unique: bool = False
    references: str | None = None     # "table.field": a foreign key


@dataclass
class DataTable:
    name: str
    entity: str
    fields: list[DataField]
    primary_key: list[str]
    unique: list[list[str]] = field(default_factory=list)    # unique constraints over more than one field
    indexes: list[list[str]] = field(default_factory=list)

    def field_named(self, name: str) -> DataField | None:
        return next((f for f in self.fields if f.name == name), None)


@dataclass
class Relationship:
    from_table: str                   # the "one" side (for many-to-many, either side)
    to_table: str                     # the side that holds the foreign key (for many-to-many, the other side)
    cardinality: str
    field: str | None = None          # the foreign key field in to_table (one-to-one, one-to-many)
    via: str | None = None            # the join table (many-to-many)


@dataclass
class DataModel:
    tables: list[DataTable]
    relationships: list[Relationship] = field(default_factory=list)

    def to_dict(self) -> dict:
        """The same shape model_from_dict reads, so a stored model validates again unchanged."""
        return {"tables": [asdict(t) for t in self.tables],
                "relationships": [{"from": r.from_table, "to": r.to_table, "cardinality": r.cardinality, "field": r.field, "via": r.via}
                                  for r in self.relationships]}

    def fingerprint(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True).encode("utf-8")).hexdigest()

    def table(self, name: str) -> DataTable | None:
        return next((t for t in self.tables if t.name == name), None)


# ------------------------------------------------------------------------------------------------ validation

def _name(value, where: str) -> str:
    if not isinstance(value, str) or not _NAME.match(value.strip()):
        raise DataModelError(f"{where} must be a plain identifier (letters, digits, underscore), not {value!r}.")
    return value.strip().lower()


def _flag(value, where: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise DataModelError(f"{where} must be true or false.")
    return value


def _list(value, where: str, limit: int, minimum: int = 0) -> list:
    if value is None:
        value = []
    if not isinstance(value, list):
        raise DataModelError(f"{where} must be a list.")
    if len(value) > limit:
        raise DataModelError(f"{where} has more than {limit} entries.")
    if len(value) < minimum:
        raise DataModelError(f"{where} needs at least {minimum} entr{'y' if minimum == 1 else 'ies'}.")
    return value


def _type(value, where: str) -> str:
    if not isinstance(value, str):
        raise DataModelError(f"{where} must be one of {', '.join(TYPES)}.")
    t = re.sub(r"\(.*\)$", "", value.strip().lower()).strip()
    t = _SYNONYMS.get(t, t)
    if t not in TYPES:
        raise DataModelError(f"{where} is {value!r}; use one of {', '.join(TYPES)}.")
    return t


def _columns(value, table: DataTable, where: str) -> list[str]:
    cols = [_name(c, f"A column in {where}") for c in _list(value, where, MAX_FIELDS, minimum=1)]
    for c in cols:
        if table.field_named(c) is None:
            raise DataModelError(f"{where} names {c}, which table {table.name} does not have.")
    return cols


def model_from_dict(data) -> DataModel:
    """A validated DataModel from untrusted data. Raises DataModelError with one plain reason."""
    if not isinstance(data, dict):
        raise DataModelError("The data model must be an object with a 'tables' list.")
    tables: list[DataTable] = []
    for raw in _list(data.get("tables"), "tables", MAX_TABLES, minimum=1):
        if not isinstance(raw, dict):
            raise DataModelError("Every table must be an object.")
        name = _name(raw.get("name"), "A table name")
        if any(t.name == name for t in tables):
            raise DataModelError(f"Table {name} is defined twice.")
        entity = raw.get("entity") or name
        if not isinstance(entity, str) or len(entity) > 80:
            raise DataModelError(f"The entity name of table {name} must be short text.")
        fields: list[DataField] = []
        flagged_pk = []
        for f in _list(raw.get("fields"), f"The fields of table {name}", MAX_FIELDS, minimum=1):
            if not isinstance(f, dict):
                raise DataModelError(f"Every field of table {name} must be an object.")
            fname = _name(f.get("name"), f"A field name in table {name}")
            if any(x.name == fname for x in fields):
                raise DataModelError(f"Field {name}.{fname} is defined twice.")
            ref = f.get("references")
            if ref is not None:
                if not isinstance(ref, str) or not re.match(r"^[A-Za-z_]\w*\.[A-Za-z_]\w*$", ref.strip()):
                    raise DataModelError(f"{name}.{fname} references {ref!r}; write it as table.field.")
                ref = ref.strip().lower()
            if _flag(f.get("primary_key"), f"primary_key of {name}.{fname}", False):
                flagged_pk.append(fname)
            fields.append(DataField(fname, _type(f.get("type"), f"The type of {name}.{fname}"),
                                    _flag(f.get("required"), f"required of {name}.{fname}", True),
                                    _flag(f.get("unique"), f"unique of {name}.{fname}", False), ref))
        table = DataTable(name, " ".join(entity.split()), fields, [])
        pk = _columns(raw["primary_key"], table, f"The primary key of table {name}") if raw.get("primary_key") else flagged_pk
        if not pk:
            raise DataModelError(f"Table {name} has no primary key.")
        if flagged_pk and sorted(flagged_pk) != sorted(pk):
            raise DataModelError(f"Table {name} names two different primary keys.")
        table.primary_key = pk
        table.unique = [_columns(u, table, f"A unique constraint of table {name}") for u in _list(raw.get("unique"), f"The unique constraints of {name}", MAX_GROUPS)]
        table.indexes = [_columns(i, table, f"An index of table {name}") for i in _list(raw.get("indexes"), f"The indexes of {name}", MAX_GROUPS)]
        tables.append(table)
    model = DataModel(tables)
    for table in tables:
        for f in table.fields:
            if f.references:
                _check_reference(model, table, f)
    for raw in _list(data.get("relationships"), "relationships", MAX_RELATIONSHIPS):
        model.relationships.append(_relationship(model, raw))
    return model


def _is_key(table: DataTable, cols: list[str]) -> bool:
    single = [[f.name] for f in table.fields if f.unique]
    return sorted(cols) in [sorted(k) for k in [table.primary_key] + table.unique + single]


def _check_reference(model: DataModel, table: DataTable, f: DataField):
    target_name, target_field = f.references.split(".")
    target = model.table(target_name)
    if target is None:
        raise DataModelError(f"{table.name}.{f.name} references table {target_name}, which the data model does not define.")
    if target.field_named(target_field) is None:
        raise DataModelError(f"{table.name}.{f.name} references {target_name}.{target_field}, which does not exist.")
    if not _is_key(target, [target_field]):
        raise DataModelError(f"{table.name}.{f.name} references {target_name}.{target_field}, which is neither its primary key nor unique.")


def _relationship(model: DataModel, raw) -> Relationship:
    if not isinstance(raw, dict):
        raise DataModelError("Every relationship must be an object.")
    a, b = _name(raw.get("from"), "A relationship's 'from' table"), _name(raw.get("to"), "A relationship's 'to' table")
    cardinality = raw.get("cardinality")
    if cardinality not in CARDINALITIES:
        raise DataModelError(f"The relationship {a} -> {b} has cardinality {cardinality!r}; use one of {', '.join(CARDINALITIES)}.")
    for t in (a, b):
        if model.table(t) is None:
            raise DataModelError(f"The relationship {a} -> {b} names table {t}, which the data model does not define.")
    if cardinality == "many-to-many":
        via = _name(raw.get("via"), f"The join table ('via') of the relationship {a} <-> {b}")
        join = model.table(via)
        if join is None:
            raise DataModelError(f"The join table {via} of {a} <-> {b} is not defined.")
        targets = {(f.references or "").split(".")[0] for f in join.fields}
        if not {a, b} <= targets:
            raise DataModelError(f"The join table {via} must reference both {a} and {b}.")
        return Relationship(a, b, cardinality, None, via)
    child = model.table(b)
    fname = _name(raw["field"], f"The foreign key field of {a} -> {b}") if raw.get("field") else next(
        (f.name for f in child.fields if (f.references or "").split(".")[0] == a), None)
    f = child.field_named(fname) if fname else None
    if f is None or (f.references or "").split(".")[0] != a:
        raise DataModelError(f"The relationship {a} -> {b} needs a field in {b} that references {a}.")
    if cardinality == "one-to-one" and not _is_key(child, [f.name]):
        raise DataModelError(f"The one-to-one relationship {a} -> {b} needs {b}.{f.name} to be unique.")
    return Relationship(a, b, cardinality, f.name, None)


# ------------------------------------------------------------------------------------------------ binding to a run

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan_digest(plan) -> str:
    steps = [[s.phase, s.description] for s in plan.steps] if plan is not None else []
    return _sha(json.dumps(steps))


def bind(model: DataModel, context) -> str:
    """The binding note stored next to the architecture: what the model was made for."""
    return json.dumps({"schema": SCHEMA, "model_sha256": model.fingerprint(), "run_id": context.run_id,
                       "requirement_sha256": _sha(context.requirement), "plan_sha256": plan_digest(context.plan)}, sort_keys=True)


@dataclass
class ModelStatus:
    status: str                       # current | absent | not_required | stale | invalid
    reason: str
    model: DataModel | None = None


def data_model_status(context, raw_architecture: dict | None, model: DataModel | None) -> ModelStatus:
    """Whether the Architect's data model may be used for this run now. `raw_architecture` is the stored architecture
    note (parsed JSON or None); `model` is its validated data model, or None."""
    features = set(context.brief.features) if context.brief is not None else set()
    raw_model = raw_architecture.get("data_model") if isinstance(raw_architecture, dict) else None
    if model is None and raw_model not in (None, {}):
        try:
            model_from_dict(raw_model)
        except DataModelError as error:
            return ModelStatus("invalid", f"The stored data model is not valid ({error}); it was not used.")
    if model is None:
        if "database" not in features:
            return ModelStatus("not_required", "The request does not need a database, so the Architect made no data model.")
        return ModelStatus("absent", "No Architect data model is available for this run, so the schema was not compared with one (this is not a defect).")
    raw = context.notes.get(BINDING_KEY)
    try:
        binding = json.loads(raw) if raw else None
    except ValueError:
        binding = None
    if not isinstance(binding, dict) or binding.get("schema") != SCHEMA:
        return ModelStatus("stale", "The data model has no valid record of the run it was made for; it was not used.")
    checks = (("model_sha256", model.fingerprint(), "the data model was changed after the Architect made it"),
              ("run_id", context.run_id, "it was made for another run"),
              ("requirement_sha256", _sha(context.requirement), "the requirement changed since it was made"),
              ("plan_sha256", plan_digest(context.plan), "the approved plan changed since it was made"))
    for key, expected, why in checks:
        if binding.get(key) != expected:
            return ModelStatus("stale", f"The data model is stale: {why}. It was not used.")
    return ModelStatus("current", "The Architect's data model for this run, plan and requirement.", model)


def prompt_text(model: DataModel) -> str:
    """The model as the Developer is shown it: one line per table."""
    lines = []
    for t in model.tables:
        cols = []
        for f in t.fields:
            marks = [f.type] + (["PK"] if f.name in t.primary_key else []) + (["required"] if f.required else ["optional"]) \
                + (["unique"] if f.unique else []) + ([f"-> {f.references}"] if f.references else [])
            cols.append(f"{f.name} ({', '.join(marks)})")
        extra = "".join(f"; unique ({', '.join(u)})" for u in t.unique) + "".join(f"; index ({', '.join(i)})" for i in t.indexes)
        lines.append(f"- table {t.name}: {'; '.join(cols)}{extra}")
    for r in model.relationships:
        lines.append(f"- {r.from_table} {r.cardinality} {r.to_table}" + (f" via {r.via}" if r.via else f" ({r.to_table}.{r.field})"))
    return "\n".join(lines)


RESPONSE_SHAPE = (   # the data model on its own: what the Architect's separate data-model request asks for
    '{"tables": [{"name": str, "entity": str, "fields": [{"name": str, "type": one of '
    + json.dumps(list(TYPES)) + ', "required": bool, "unique": bool, "references": "table.field" or null}], '
    '"primary_key": [field names], "unique": [[field names]], "indexes": [[field names]]}], '
    '"relationships": [{"from": table, "to": table, "cardinality": "one-to-one|one-to-many|many-to-many", "field": the foreign key field in "to", "via": join table for many-to-many}]}'
)
PROMPT_SHAPE = '  "data_model": ' + RESPONSE_SHAPE + "\n"   # the same shape as one key of a larger object
