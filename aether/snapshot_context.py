"""Existing-project requests, grounded in an accepted snapshot (Mission 2.6, Checkpoint B remediation).

An accepted snapshot is the only source AETHER uses for a request about existing code. This module is the one place that connects the two:

  * `pin_for_project` records, on a new run, WHICH snapshot of WHICH project the run is about (run id, project id, snapshot id and the
    manifest hash are then traceable together). The pin is taken from the project's own record, never from the request.
  * `build_context` turns a pinned run into grounded context: the files most relevant to the request and, for a request to explain the
    project or one of its components, a deterministic answer assembled from static inspection of the snapshot. It receives a store and a pin
    and reads through `SnapshotReader`; it has no way to name, open or list the original folder, and it never falls back to it. If the snapshot
    is missing, damaged, or belongs to another project, it raises and nothing is answered.

What this is NOT: an agent. No model is called and nothing is executed. Explaining is the only request AETHER can answer from a snapshot today;
reviewing code, finding bugs and changing code need an agent that analyses and edits code, which does not exist (Mission 2.7), so the
capability layer refuses those honestly and this module only supplies the grounded context for them.
"""

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

from aether import codeinspect, review_scope, reviewcheck
from aether.ingestion import SnapshotError, SnapshotNotFound, SnapshotStore, SnapshotTampered
from aether.projects import ORIGIN_IMPORTED, Project

NOTE_SNAPSHOT = "snapshot"   # run notes key: the pin (JSON), written by the Manager for a run that is about an imported project

STOPWORDS = frozenset("""a an and are as at be by can code codebase component components does do explain for from how i in is it its me module modules my of on or
please project repo repository service show tell that the this to understand what when where which who why with works work about app application
function functions class classes file files system way""".split())


@dataclass(frozen=True)
class SnapshotPin:
    project_id: str
    snapshot_id: str
    manifest_hash: str

    def to_note(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))


def pin_for_project(runs_root: Path, project: Project) -> SnapshotPin | None:
    """The pin for a project's *current* snapshot, or None when the project was not imported or has no readable current snapshot.
    Verified against the manifest on disk, so a pin can only ever name a snapshot that really belongs to this project."""
    if project.origin != ORIGIN_IMPORTED or not project.current_snapshot or project.current_snapshot not in project.snapshot_ids:
        return None
    try:
        manifest = SnapshotStore(Path(runs_root) / "projects").load_manifest(project.project_id, project.current_snapshot)
    except SnapshotError:
        return None
    return SnapshotPin(project.project_id, project.current_snapshot, str(manifest.get("manifest_hash", "")))


def stored_pin(context) -> SnapshotPin | None:
    """The pin stored with a run, or None (a run about no imported project, or a run made before snapshots existed)."""
    raw = None if context is None else context.notes.get(NOTE_SNAPSHOT)
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and all(isinstance(data.get(k), str) and data[k] for k in ("project_id", "snapshot_id")):
            return SnapshotPin(data["project_id"], data["snapshot_id"], str(data.get("manifest_hash", "")))
    except (ValueError, TypeError):
        pass
    return None


# ------------------------------------------------------------------ grounded context

def _terms(requirement: str) -> list[str]:
    seen, out = set(), []
    for word in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", requirement.lower()):
        if word not in STOPWORDS and word not in seen:
            seen.add(word)
            out.append(word)
    return out[:12]


def _tokens(text: str) -> set[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return {t for t in re.split(r"[^A-Za-z0-9]+", spaced.lower()) if len(t) >= 3}


def _score(facts, terms: list[str]) -> tuple[int, list[str]]:
    path_tokens = _tokens(facts.path)
    name_tokens = set()
    for item in facts.classes + facts.functions:
        name_tokens |= _tokens(item["name"])
    doc_tokens = _tokens(facts.doc)
    score, why = 0, []
    for term in terms:
        stem = term[:-1] if term.endswith("s") and len(term) > 4 else term
        if term in path_tokens or stem in path_tokens:
            score += 3
            why.append(f"“{term}” is in its file name")
        elif term in name_tokens or stem in name_tokens:
            score += 2
            why.append(f"it defines something named like “{term}”")
        elif term in doc_tokens or stem in doc_tokens:
            score += 1
            why.append(f"its docstring mentions “{term}”")
    return score, why


def _item(text: str, basis: str, evidence: list[dict], label: str | None = None) -> dict:
    return {"text": text, "basis": basis, "label": label, "evidence": [e for e in evidence if e.get("path")]}


def _project_answer(summary: dict, code: dict) -> dict:
    sections = []
    purpose = summary.get("purpose") or {}
    items = []
    if purpose.get("text"):
        basis = purpose.get("basis") or "observed"
        items.append(_item(f"{purpose['text']} (source: {purpose.get('source')}, {purpose.get('confidence')} confidence)", basis,
                           purpose.get("evidence") or ([{"path": purpose["source"], "line": None}] if purpose.get("source") and "/" not in str(purpose["source"]) or purpose.get("source", "").count(".") else [])))
    else:
        items.append(_item("The files do not state what this project is for, so no purpose is given.", "observed", []))
    sections.append({"heading": "What it is for", "items": items})

    items = []
    for t in summary.get("project_types", [])[:3]:
        items.append(_item(f"{t['name']} ({t['confidence']} confidence)", "observed", [{"path": p, "line": None} for p in t["evidence"][:3] if "/" in p or "." in p]))
    for f in summary.get("frameworks", [])[:8]:
        m = re.search(r"imported at (\S+?):(\d+)", f["evidence"])
        items.append(_item(f"Uses {f['name']} ({'imported in the code' if f.get('basis') == 'observed' else 'declared in a manifest only'})",
                           "observed", [{"path": m.group(1), "line": int(m.group(2))}] if m else []))
    langs = summary.get("languages", [])
    if langs:
        items.append(_item("Languages: " + ", ".join(f"{l['name']} {round(l['share'] * 100)}%" for l in langs[:4]) + " (by lines of code, from file extensions)", "observed", []))
    sections.append({"heading": "Technology", "items": items})

    items = [_item(f"{e['path']}: {e['kind']}", "observed", e["evidence"]) for e in code.get("entry_points", [])[:6]]
    items += [_item(f"{e['path']}: {e['kind']} ({e['evidence']})", "observed", []) for e in summary.get("entry_points", [])
              if e["path"] not in {c["path"] for c in code.get("entry_points", [])}][:4]
    sections.append({"heading": "How it starts", "items": items or [_item("No entry point was identified.", "observed", [])]})

    items = []
    for c in code.get("components", [])[:10]:
        line = f"{c['name']}/ ({c['files']} files)" + (f": {c['responsibility']}" if c["responsibility"] else "")
        if c["depends_on"]:
            line += f"; depends on {', '.join(c['depends_on'][:3])}"
        items.append(_item(line, c["responsibility_basis"] or "inferred", c["evidence"]))
    for r in code.get("relationships", [])[:6]:
        items.append(_item(f"{r['from']} imports from {r['to']} ({r['imports']}×)", "observed", r["evidence"]))
    sections.append({"heading": "Components and how they relate", "items": items or [_item("No components or relationships could be read from the code.", "observed", [])]})

    routes = code.get("routes", [])
    if routes:
        sections.append({"heading": f"HTTP routes ({len(routes)})", "items": [_item(f"{r['method']} {r['path']}" + (f" → {r['handler']}" if r["handler"] else "")
                                                                               + (f" ({r['framework']})" if r["framework"] else ""), "observed", r["evidence"]) for r in routes[:15]]})
    env = code.get("env_vars", [])
    if env:
        sections.append({"heading": "Configuration read by the code (names only)", "items": [
            _item(f"{e['name']}" + (" (has a default)" if e["has_default"] else " (no default seen)"), "observed", e["evidence"]) for e in env[:12]]})
    patterns = code.get("patterns", [])
    if patterns:
        sections.append({"heading": "Architectural patterns", "items": [_item(f"{p['name']}: {p['reasoning']}" + (f" ({p['confidence']} confidence)" if p["confidence"] else ""), p["basis"], p["evidence"]) for p in patterns]})
    sections.append({"heading": "What is not known", "items": [_item(u, "observed", []) for u in summary.get("uncertainty", [])[:10]]})
    return {"kind": "project", "title": "How this project is put together", "sections": sections}


def _component_answer(path: str, facts, analysis: codeinspect.CodeAnalysis, imported_by: list[dict]) -> dict:
    sections = []
    items = []
    if facts.doc:
        items.append(_item(facts.doc, "observed", [{"path": path, "line": facts.doc_line}]))
    if facts.role:
        items.append(_item(f"Role: {facts.role}", facts.role_basis or "inferred", [{"path": path, "line": facts.role_line}] if facts.role_line else []))
    sections.append({"heading": f"{path}: what it is responsible for", "items": items or [_item("The file states no purpose and its constructs show no clear role.", "observed", [])]})
    contents = [_item(f"{c['kind']} {c['name']}", "observed", [{"path": path, "line": c["line"]}]) for c in facts.classes[:10]]
    contents += [_item(f"function {f['name']}", "observed", [{"path": path, "line": f["line"]}]) for f in facts.functions[:10]]
    if contents:
        sections.append({"heading": "What it defines", "items": contents})
    if facts.routes:
        sections.append({"heading": "Routes it serves", "items": [_item(f"{r['method']} {r['path']}" + (f" → {r['handler']}" if r["handler"] else ""), "observed", [{"path": path, "line": r["line"]}]) for r in facts.routes[:12]]})
    if facts.resolved:
        sections.append({"heading": "It depends on (inside the project)", "items": [_item(e["to"], "observed", [{"path": path, "line": e["line"]}]) for e in facts.resolved[:12]]})
    if facts.external:
        sections.append({"heading": "Outside libraries it imports", "items": [_item(name, "observed", [{"path": path, "line": line}]) for name, line in sorted(facts.external.items())[:10]]})
    if imported_by:
        sections.append({"heading": "It is used by", "items": [_item(e["from"], "observed", [{"path": e["from"], "line": e["line"]}]) for e in imported_by[:12]]})
    if facts.env:
        sections.append({"heading": "Environment variables it reads (names only)", "items": [_item(e["name"], "observed", [{"path": path, "line": e["line"]}]) for e in facts.env[:10]]})
    return {"kind": "component", "title": f"{PurePosixPath(path).name}", "sections": sections}


def _related_path(path: str, terms: list[str]) -> bool:
    """A file or folder name that is a stem of a requested word ("auth" for "authentication"): a component is usually named by its short form."""
    tokens = _tokens(path)
    return any(len(t) >= 4 and (term.startswith(t) or t.startswith(term)) for term in terms for t in tokens)


def _review_answer(requirement: str, analysis: codeinspect.CodeAnalysis, reader, code: dict, ranked: list) -> tuple[dict, list]:
    """A read-only review: potential problems found by static pattern inspection, each with file:line evidence, every one labelled a potential issue
    (never a confirmed bug) beside the confirmed observation it rests on. Returns (answer, extra limitations)."""
    component = review_scope.named_component(requirement)
    focus, scope_note = None, "the whole project"
    notes = []
    if component:
        terms = _terms(component)
        hits = sorted(path for path, facts in analysis.files.items() if terms and (_score(facts, terms)[0] >= 2 or _related_path(facts.path, terms)))
        if not hits:
            hits_text = ", ".join(terms) or component
            return ({"kind": "review", "title": f"Review of “{component}”", "sections": [
                {"heading": "Scope", "items": [_item(f"No file in the snapshot matches “{hits_text}” by file name, folder, defined names or docstring, so there is nothing to review "
                                                     "for it. AETHER did not fall back to reviewing something else or to the original folder.", "observed", [], "confirmed observation")]}]},
                    [])
        focus, scope_note = set(hits), f"{len(hits)} file(s) matching “{component}”"
    result = reviewcheck.review(reader, analysis.files, not_inspected=code.get("not_inspected", []), unreadable=code.get("unreadable", []), focus=focus)
    sections = [{"heading": "What this is", "items": [
        _item(f"A read-only review of {scope_note}: {result['files_scanned']} file(s) scanned with {result['rules']} fixed rules. No bug is confirmed. Each potential issue below "
              "rests on a confirmed observation (a construct present at the cited line) plus an inference about what it could cause.", "observed", [], "confirmed observation")]}]
    if component and focus:
        sections[0]["items"].append(_item("Files reviewed: " + ", ".join(sorted(focus)[:8]) + (" …" if len(focus) > 8 else ""), "observed",
                                          [{"path": p, "line": None} for p in sorted(focus)[:4]], "confirmed observation"))
    findings = result["findings"]
    if findings:
        items = []
        for f in findings:
            items.append(_item(f"{f['title']}. Observed: {f['observation']} Potential issue: {f['potential_issue']} (confidence {f['confidence']}; not confirmed). To confirm: {f['to_confirm']}",
                               "inferred", f["evidence"], "potential issue"))
        extra = result["total_matches"] - len(findings)
        sections.append({"heading": f"Potential issues ({result['total_matches']} match{'es' if result['total_matches'] != 1 else ''}; none confirmed)", "items": items})
        if extra > 0:
            sections[-1]["items"].append(_item(f"{extra} further match(es) of the same rules are not listed here.", "observed", [], "confirmed observation"))
        sections.append({"heading": "Matches by rule", "items": [_item(f"{r['title']}: {r['count']} in {r['files']} file(s)", "observed", [], "confirmed observation") for r in result["rule_summary"]]})
    else:
        sections.append({"heading": "Potential issues", "items": [_item("No rule matched in the scanned files. That means none of this review's fixed patterns was found, not that the code has no bugs.",
                                                                          "observed", [], "confirmed observation")]})
    if result["observations"]:
        sections.append({"heading": "Other confirmed observations", "items": [_item(o["statement"], "observed", o["evidence"], "confirmed observation") for o in result["observations"]]})
    if component and focus:   # for a named component, say what in it is security-relevant by name (a fact about names, not a verdict)
        names = [(p, c) for p in sorted(focus) for c in analysis.files[p].classes + analysis.files[p].functions if _AUTHISH.search(c["name"])]
        if names:
            sections.append({"heading": "Security-relevant names in these files", "items": [_item(f"{c['name']} (defined in {p})", "observed", [{"path": p, "line": c["line"]}], "confirmed observation") for p, c in names[:10]]})
    if result["not_analysed"]:
        sections.append({"heading": "Not analysed", "items": [_item(text, "observed", [], "not analysed") for text in result["not_analysed"]]})
    return {"kind": "review", "title": "Review of the project" if not component else f"Review of “{component}”", "sections": sections}, result["limitations"]


_AUTHISH = re.compile(r"auth|login|logout|token|passw|session|jwt|permission|credential|oauth", re.I)


def build_context(runs_root: Path, pin: SnapshotPin, requirement: str, intent: str, answerable: bool, mode: str | None = None) -> dict:
    """The grounded context for a pinned run, read from the snapshot only. Raises `SnapshotNotFound` / `SnapshotError` / `SnapshotTampered` when the
    snapshot is missing, does not belong to the pinned project, changed since the run was created, or no longer matches its manifest: then
    nothing is answered (there is no fallback to anything else)."""
    store = SnapshotStore(Path(runs_root) / "projects")
    manifest = store.load_manifest(pin.project_id, pin.snapshot_id)   # also refuses a manifest that names another project
    if pin.manifest_hash and manifest.get("manifest_hash") != pin.manifest_hash:
        raise SnapshotError("The snapshot is not the one this run was created against.")
    integrity = store.verify(pin.project_id, pin.snapshot_id)
    if not integrity["ok"]:
        raise SnapshotTampered("The stored snapshot no longer matches its manifest.")
    reader = store.reader(pin.project_id, pin.snapshot_id)
    summary = store.load_summary(pin.project_id, pin.snapshot_id)
    analysis = codeinspect.analyse_code(reader, max_file_bytes=int(manifest.get("limits", {}).get("max_file_bytes", codeinspect.DEFAULT_MAX_FILE_BYTES)))
    code = analysis.public

    terms = _terms(requirement)
    ranked = []
    for path, facts in sorted(analysis.files.items()):
        score, why = _score(facts, terms)
        if score:
            ranked.append((score, path, why))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    relevant = [{"path": path, "why": "; ".join(why[:3]), "score": score, "evidence": [{"path": path, "line": (analysis.files[path].doc_line or analysis.files[path].role_line)}]}
                for score, path, why in ranked[:6]]

    imported_by: dict[str, list[dict]] = {}
    for path, facts in analysis.files.items():
        for edge in facts.resolved:
            imported_by.setdefault(edge["to"], []).append({"from": path, "line": edge["line"]})
    answer = None
    limitations = []
    if answerable and mode == review_scope.REVIEW_KIND:
        answer, extra_limits = _review_answer(requirement, analysis, reader, code, ranked)
        limitations.append("This review was assembled from static inspection of the snapshot's files (no AI model was used, nothing was run, the original folder was not read, "
                           "and no file was changed). It lists potential issues only; none is a confirmed bug.")
        limitations += extra_limits
    elif answerable:
        if ranked and ranked[0][0] >= 3:
            best = ranked[0][1]
            answer = _component_answer(best, analysis.files[best], analysis, sorted(imported_by.get(best, []), key=lambda e: e["from"]))
        else:
            answer = _project_answer(summary, code)
        limitations.append("This answer was assembled from static inspection of the snapshot's files (no AI model was used and nothing was run). "
                           "Items marked inferred are conclusions drawn from observations; check them against the cited files.")
    else:
        limitations.append("AETHER cannot yet change code, fix bugs or run it to reproduce a problem: that needs an agent that edits and tests code (planned, Mission 2.7). "
                           "What it can do now is explain or review the project, read-only; the files below are the ones in the snapshot most relevant to your request.")
    limitations += code.get("uncertainty", [])[:6]
    return {"mode": mode if answerable else None, "integrity": integrity, "manifest_hash": manifest.get("manifest_hash", ""), "answer": answer, "relevant_files": relevant, "limitations": limitations,
            "matched_terms": terms}
