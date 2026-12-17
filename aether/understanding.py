"""Task understanding: what is being asked, of what, and which project it belongs to.

This is a deterministic, offline analyser (no model, no network, nothing executed). It does not look for example prompts or
fill templates. It reads a request the way a grammar does:

  1. **Sentences and clauses.** The text is split into sentences, bullets and list items; each clause is analysed on its own.
  2. **Mood.** A clause is a question (wh-word, auxiliary inversion, "?"), a request ("can you ...", "I want to ...", "please ..."),
     an imperative, or a statement of a problem ("it crashes when ...").
  3. **Predicate and object.** The main verb is found after any polite or desire lead-in, reduced to its lemma by morphology
     (built, builds, building -> build) and placed in a *semantic class* (create, modify, fix, review, explain, design, ...). The verb's
     object noun phrase is taken up to the next clause marker.
  4. **Reference.** The object is *new* ("a ...", "an ...", bare) or *existing* ("my", "our", "this", "the existing", "the" + code
     noun, a file path, pasted code or an error trace). A new thing built for the first time and a change to an existing thing are
     different tasks even when the verb is the same ("add a login page" in an existing project is a change; "add" alone cannot tell).
  5. **Context.** The same words mean different things with and without a project (an "add" with a project in context is an extension;
     without any, the request refers to something AETHER cannot see). Context is passed in, never guessed.
  6. **Evidence and confidence.** Every intent receives a score from named pieces of evidence, which are returned, so a person can see
     *why* AETHER read the request that way. When the best reading is weak or tied the intent is `unclear` rather than a guess.

Follow-up detection (`match_projects`) compares the request with each existing project's own history (its name, its first request
and its tasks) with TF-IDF cosine similarity over word stems, plus a name mention, continuation cues ("also", "now", "the login page")
and the project in context. It continues a project only on strong evidence, asks only when the answer matters and is unclear, and
otherwise starts a new project.

What this is not: it is not a language model. It understands the grammar of software requests well enough to separate the intents
above, but it cannot interpret long, ambiguous, domain-heavy prose, so it reports low confidence rather than guessing, and it
returns the clauses it extracted so nothing is hidden.
"""

import math
import re
from collections import Counter
from dataclasses import asdict, dataclass, field

from aether.feature_detection import detect_features

# ---------------------------------------------------------------- intents

BUILD_NEW = "build_new"            # make something that does not exist yet
EXTEND = "extend_existing"         # change or add to something that exists
FIX = "fix_defect"                 # debug, repair
REVIEW = "review"                  # inspect, audit, assess existing code
EXPLAIN = "explain"                # explain how existing code or a concept works
DESIGN = "design_only"             # a design (schema, architecture, API shape), not code
STATUS = "status_question"         # a question about this project's tasks, progress or results
UNCLEAR = "unclear"
OUT_OF_SCOPE = "out_of_scope"      # not a software-engineering request at all
INTENTS = (BUILD_NEW, EXTEND, FIX, REVIEW, EXPLAIN, DESIGN, STATUS, UNCLEAR, OUT_OF_SCOPE)
EXISTING_CODE_INTENTS = (EXTEND, FIX, REVIEW, EXPLAIN)   # intents whose subject is code that already exists

# What the user is pointing at.
TARGET_NEW, TARGET_EXISTING, TARGET_NONE = "new", "existing", "unspecified"

# ---------------------------------------------------------------- vocabulary (semantic classes of verbs, not phrases)

_CREATE = {"build", "create", "make", "develop", "write", "implement", "generate", "scaffold", "produce", "code", "program", "craft",
           "prototype", "bootstrap", "launch", "construct", "compose", "start", "begin", "need", "want", "get"}
_MODIFY = {"add", "extend", "change", "update", "modify", "refactor", "improve", "optimize", "optimise", "enhance", "rename", "remove",
           "delete", "migrate", "convert", "integrate", "replace", "rewrite", "upgrade", "expand", "customize", "customise", "adjust",
           "tweak", "support", "enable", "disable", "let", "allow", "include", "port", "switch", "swap", "shift", "transition", "speed", "clean", "simplify", "restructure", "reorganize",
           "reorganise", "split", "merge", "move", "extract", "wire", "hook", "connect", "document", "secure", "harden"}
# Verbs that presuppose the thing already exists ("improve an API" changes an API that is there), whatever the article says.
_PRESUPPOSING = {"switch", "swap", "shift", "transition", "improve", "optimize", "optimise", "enhance", "refactor", "rename", "remove", "delete", "migrate", "convert", "replace",
                 "rewrite", "upgrade", "tweak", "adjust", "clean", "simplify", "restructure", "reorganize", "reorganise", "port", "speed",
                 "secure", "harden", "change", "update", "modify"}
_SEEK_VERBS = {"find", "spot", "locate", "hunt", "catch", "identify", "detect", "track"}   # with a defect as the object: a search for a bug
_REVIEW_TARGETS = {"issue", "issues", "problem", "problems", "vulnerability", "vulnerabilities", "vulnerable", "suspicious", "weakness", "weaknesses", "flaw", "flaws",
                   "risk", "risks", "smell", "smells", "antipattern", "antipatterns", "insecure"}   # seeking these is a review of existing code
_FIX = {"fix", "debug", "repair", "resolve", "troubleshoot", "diagnose", "solve", "patch", "correct", "unbreak", "investigate"}
_REVIEW = {"review", "audit", "inspect", "critique", "assess", "evaluate", "lint", "scan", "examine", "analyze", "analyse", "check",
           "verify", "validate", "proofread", "vet", "test", "grade", "rate", "judge", "profile", "benchmark"}
_EXPLAIN = {"explain", "describe", "summarize", "summarise", "understand", "clarify", "walk", "teach", "interpret", "decode", "explore",
            "tell", "show"}
_DESIGN = {"outline", "design", "plan", "architect", "model", "sketch", "propose", "draft", "diagram", "map", "blueprint", "specify", "spec"}
_VERB_CLASSES = ((FIX, _FIX), (REVIEW, _REVIEW), (EXPLAIN, _EXPLAIN), (DESIGN, _DESIGN), (EXTEND, _MODIFY), (BUILD_NEW, _CREATE))
_ALL_VERBS = {v for _, group in _VERB_CLASSES for v in group}
# Verb + particle: the particle changes the meaning ("look over" inspects, "set up" makes, "figure out" diagnoses).
_PHRASAL = {("put", "together"): BUILD_NEW, ("throw", "together"): BUILD_NEW, ("spin", "up"): BUILD_NEW, ("whip", "up"): BUILD_NEW,
            ("set", "up"): BUILD_NEW, ("come", "up"): DESIGN, ("knock", "out"): BUILD_NEW, ("hack", "together"): BUILD_NEW,
            ("look", "over"): REVIEW, ("look", "through"): REVIEW, ("look", "at"): REVIEW, ("go", "through"): REVIEW, ("go", "over"): REVIEW,
            ("read", "through"): REVIEW, ("sanity", "check"): REVIEW, ("double", "check"): REVIEW, ("look", "into"): FIX, ("figure", "out"): FIX,
            ("find", "out"): FIX, ("clean", "up"): EXTEND, ("tidy", "up"): EXTEND, ("switch", "to"): EXTEND, ("switch", "from"): EXTEND,
            ("swap", "out"): EXTEND, ("move", "to"): EXTEND, ("turn", "into"): EXTEND, ("break", "down"): EXPLAIN, ("talk", "through"): EXPLAIN,
            ("walk", "through"): EXPLAIN}
# A noun that names an action ("give it a security audit", "do a cleanup"): the action is the noun's, not the light verb's.
_ACTION_NOUNS = {"audit": REVIEW, "review": REVIEW, "inspection": REVIEW, "assessment": REVIEW, "analysis": REVIEW, "critique": REVIEW,
                 "checkup": REVIEW, "walkthrough": EXPLAIN, "explanation": EXPLAIN, "overview": EXPLAIN, "summary": EXPLAIN,
                 "refactor": EXTEND, "refactoring": EXTEND, "cleanup": EXTEND, "overhaul": EXTEND, "upgrade": EXTEND, "migration": EXTEND,
                 "optimization": EXTEND, "optimisation": EXTEND, "rewrite": EXTEND, "fix": FIX, "bugfix": FIX, "hotfix": FIX}
_IRREGULAR = {"built": "build", "made": "make", "wrote": "write", "written": "write", "ran": "run", "broke": "break", "broken": "break",
              "got": "get", "gave": "give", "given": "give", "began": "begin", "begun": "begin", "told": "tell", "shown": "show",
              "went": "go", "gone": "go", "led": "lead", "kept": "keep", "left": "leave", "found": "find", "split": "split"}

# A design request is about a *design artifact* when its object is one of these (otherwise "design a website" means build it).
_DESIGN_OBJECTS = {"schema", "architecture", "diagram", "erd", "model", "structure", "layout", "workflow", "blueprint", "specification",
                   "spec", "contract", "design", "endpoint", "flow", "tables", "entities", "interface", "wireframe", "mockup"}
_ARTIFACT_WORDS = {
    "web": {"website", "webpage", "web", "site", "dashboard", "frontend", "front-end", "ui", "landing", "portal", "browser", "page", "pages"},
    "api": {"api", "apis", "rest", "endpoint", "endpoints", "backend", "back-end", "server", "microservice", "webhook", "graphql"},
    "cli": {"cli", "command-line", "terminal", "script", "command"},
    "database": {"database", "schema", "sql", "sqlite", "table", "tables", "db", "postgres", "mysql", "orm"},
    "library": {"library", "package", "module", "sdk", "framework", "plugin", "extension"},
    "data": {"dataset", "csv", "etl", "pipeline", "notebook", "analytics", "model", "classifier", "regression", "ml", "scraper", "crawler"},
    "mobile": {"android", "ios", "mobile", "iphone", "flutter"},
    "game": {"game", "puzzle", "chess", "snake", "tetris"},
    "bot": {"bot", "chatbot", "assistant", "agent"},
    "app": {"app", "application", "program", "tool", "software", "system", "project", "utility", "tracker", "manager", "calculator"},
}
# Languages and stacks AETHER's own builders do not produce (they write Python, standard library by default).
_OTHER_STACKS = {"javascript", "typescript", "node", "nodejs", "react", "vue", "angular", "svelte", "next", "nextjs", "java", "kotlin",
                 "swift", "csharp", "c#", "c++", "cpp", "rust", "golang", "php", "ruby", "rails", "laravel", "dotnet", ".net", "scala",
                 "dart", "flutter", "unity", "perl", "haskell", "lua", "matlab"}
_PYTHON_WORDS = {"python", "py", "python3", "flask", "django", "fastapi", "pandas", "numpy", "pytest", "unittest", "sqlite"}

_STOP = {"a", "an", "the", "of", "to", "for", "in", "on", "at", "by", "with", "and", "or", "is", "are", "was", "were", "be", "it", "its",
         "this", "that", "these", "those", "my", "our", "your", "their", "i", "we", "you", "me", "us", "can", "could", "would", "should",
         "will", "do", "does", "did", "have", "has", "had", "so", "as", "from", "into", "than", "then", "but", "if", "not", "no", "yes",
         "please", "also", "just", "some", "any", "all", "each", "every", "new", "more", "very", "like", "about", "up", "out", "over"}
# Words that, in the object position, say "this thing already exists".
_DEFINITE = {"my", "our", "your", "this", "that", "these", "those", "existing", "current", "the", "its", "their", "above", "following"}
_INDEFINITE = {"a", "an", "some", "new", "another", "brand", "fresh", "simple", "small", "basic", "quick", "little", "tiny"}
_CODE_NOUNS = {"code", "codebase", "repo", "repository", "project", "app", "application", "program", "script", "function", "class", "module",
               "file", "files", "folder", "directory", "api", "endpoint", "service", "test", "tests", "bug", "error", "exception", "crash",
               "implementation", "logic", "page", "component", "database", "query", "schema", "feature", "backend", "frontend", "site",
               "website", "server", "package", "library", "dependency", "dependencies", "config", "configuration", "build", "pipeline"}
_DEFECT_WORDS = {"error", "errors", "exception", "traceback", "stacktrace", "crash", "crashes", "crashing", "crashed", "bug", "bugs",
                 "broken", "fails", "failing", "failure", "freezes", "freezing", "hangs", "hanging", "wrong", "incorrect", "regression",
                 "segfault", "unexpected", "doesn't", "doesnt", "isn't", "isnt", "won't", "wont", "can't", "cant", "cannot", "stuck",
                 "slow", "leak", "froze", "frozen", "blank", "garbled", "corrupt", "corrupted", "duplicated", "missing"}
# Words about the state of work (progress, outcome); agent names alone do not make a question a status question.
_STATE_WORDS = {"status", "progress", "finished", "done", "complete", "completed", "happened", "result", "results", "outcome", "findings",
                "passed", "pass", "failed", "approved", "waiting", "running", "stage", "step", "left", "remaining", "far", "along", "summary",
                "history", "find", "found", "say", "said", "report", "reported", "doing", "working", "busy", "idle", "started", "stuck",
                "ready", "yet", "now", "blocking", "blocked", "blocker", "pending", "stalled", "waiting", "succeed", "succeeded", "fail", "failed",
                "approval", "approve", "long", "until", "task", "run", "build", "review", "reviewed", "step", "reported", "get", "got"}
_AGENT_WORDS = {"reviewer", "tester", "developer", "planner", "architect", "manager", "agent", "agents", "documentation", "safety", "memory"}
# Structural signals (not prompt-specific): symptoms, quality questions, state-of-work questions, vague objects, non-software deliverables.
_ERROR_TOKEN = re.compile(r"\b[A-Za-z]*(?:Error|Exception|Failure)\b|\b[45]\d\d\b|\bE[A-Z]{4,}\b|\bCORS\b|(?i:\bsegfault\b|\bpermission denied\b)")
_CONTRAST_FAILURE = re.compile(r"\b(?:works|worked|run|runs|passes?|prints?|looks?) [^.?]{0,40}\b(?:but|except|however)\b|\b(?:since|after) (?:the |my |our )?(?:last |latest )?(?:deploy|release|merge|update|upgrade|commit|change|yesterday|monday|friday)\b|\bnothing (?:shows|appears|happens|is logged)\b|\bsilently\b|\b(?:twice|duplicates?|backwards?|out of order|off by)\b", re.I)
_QUALITY = {"safe", "secure", "vulnerable", "maintainable", "readable", "correct", "normalized", "normalised", "idiomatic", "efficient", "thread-safe",
            "tidy", "clean", "robust", "testable", "scalable", "good", "bad", "risky", "sound", "covered", "dead", "unused", "duplicated"}
_REVIEW_PHRASE = re.compile(r"\b(?:second pair of eyes|once-over|once over|sanity[- ]check|code review|pull request|worry about|go(?:ing)? through|look(?:ing)? (?:at|over|through)|take a look|pass over|security pass|final check|point out (?:anything|what))\b", re.I)
_VAGUE_OBJECT = {"it", "this", "that", "things", "thing", "stuff", "something", "anything", "everything", "them", "these", "those", "one", "usual", "same"}
_VAGUE_QUALITY = {"better", "good", "nicer", "cool", "great", "awesome", "nice", "right", "fine", "improved", "different", "useful", "interesting", "special"}
# Deliverables that are documents or conversation, not software.
_NON_SOFTWARE_DELIVERABLE = {"poem", "poetry", "story", "essay", "letter", "email", "speech", "joke", "song", "lyrics", "recipe", "itinerary",
                             "trip", "vacation", "holiday", "birthday", "wedding", "horoscope", "diet", "workout", "novel", "movie", "book", "poem",
                             "message", "caption", "slogan", "toast", "apology", "resume", "cv", "interview", "carpet", "stain", "weather", "capital"}
_FACT_QUESTION = re.compile(r"^(?:who|when|where|which|what(?:'s| is| was| are| were)|how (?:many|much|old|far|long|tall|big|do i get)|why (?:is|are|was|do|does|did) (?:the )?(?:sky|sea|moon|sun|earth))\b", re.I)
_ARITHMETIC = re.compile(r"\b\d+(?:\.\d+)?\s*(?:\+|-|\*|x|times|plus|minus|divided by|over)\s*\d+", re.I)
_PERSONAL = re.compile(r"\b(?:should i|is it better to|do you think i|what do you think about my (?:life|career|relationship)|help me prepare for|recommend (?:me )?(?:a|an|some)|translate)\b", re.I)

_WH = {"what", "why", "how", "where", "when", "which", "who", "whom", "whose"}
_AUX = {"is", "are", "was", "were", "does", "do", "did", "can", "could", "should", "would", "will", "has", "have", "had", "may", "might"}
_LEAD = (r"i (?:would |'d |d )?(?:really )?(?:want|need|like|wish|hope|expect) (?:you |us |the team )?(?:to )?(?:be able to )?",
         r"i(?:'d| would) like (?:you |us |the team )?to ", r"we (?:want|need|would like) (?:you |the team )?to ", r"(?:can|could|would|will) you (?:please )?",
         r"help me(?: to)? ", r"let(?:'s| us) ", r"(?:i )?(?:want|need) (?:to )?", r"please ", r"kindly ", r"go ahead and ",
         r"(?:i am|i'm|we are|we're) (?:trying|looking|going|planning|working) to ", r"it would be (?:great|nice|good) (?:if you could|to) ",
         r"(?:could|can) we ", r"(?:how )?(?:about|can) (?:we|you) ")
_NEW_MARKERS = re.compile(r"\b(?:new project|from scratch|brand new|start(?:ing)? (?:a )?(?:new|fresh)|separate project|another project|different project)\b", re.I)
_CONTINUATION = re.compile(r"\b(?:also|too|additionally|furthermore|next|now|then|again|still|another|one more|as well|on top of that|after that|"
                           r"in addition|while you(?:'re| are) at it|continue|continuing|keep going|follow[- ]?up)\b", re.I)
_PATH = re.compile(r"(?:[A-Za-z]:[\\/][^\s\"']+|(?:\./|\.\./|~/|/)[\w.\-/]+|\b[\w\-]+(?:/[\w.\-]+)+\.[A-Za-z]{1,5}\b|\b[\w\-]+\.(?:py|js|ts|tsx|jsx|java|go|rs|rb|php|cs|cpp|c|h|json|yml|yaml|toml|sql|html|css|md|txt)\b)")
_TRACE = re.compile(r"(?:Traceback \(most recent call last\)|\bat [\w.$]+\([\w.]+:\d+\)|File \"[^\"]+\", line \d+|\b(?:Error|Exception)\b: |\b[45]\d\d (?:error|internal))", re.I)
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'+#.\-]*|\d+")


# ---------------------------------------------------------------- text helpers

def tokens(text: str) -> list[str]:
    return [t.lower().strip(".-'") for t in _WORD.findall(text) if t.strip(".-'")]


def lemma(word: str) -> str:
    """The base form of a verb or noun, by morphology: building -> build, makes -> make, fixed -> fix, stopped -> stop."""
    w = word.lower()
    if w in _IRREGULAR:
        return _IRREGULAR[w]
    if w in _ALL_VERBS:
        return w
    candidates = []
    if w.endswith("ies") and len(w) > 4:
        candidates.append(w[:-3] + "y")
    if w.endswith("es") and len(w) > 3:
        candidates += [w[:-2], w[:-1]]
    if w.endswith("s") and len(w) > 3:
        candidates.append(w[:-1])
    if w.endswith("ing") and len(w) > 4:
        base = w[:-3]
        candidates += [base, base + "e"] + ([base[:-1]] if len(base) > 2 and base[-1] == base[-2] else [])
    if w.endswith("ed") and len(w) > 3:
        base = w[:-2]
        candidates += [base, base + "e", w[:-1]] + ([base[:-1]] if len(base) > 2 and base[-1] == base[-2] else [])
    for candidate in candidates:
        if candidate in _ALL_VERBS:
            return candidate
    return w


def stem(word: str) -> str:
    """A light stem for similarity only (expenses -> expens, tracker -> track, tracking -> track)."""
    w = word.lower()
    for suffix, replacement in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("ers", ""), ("er", ""), ("ed", ""), ("es", ""), ("s", "")):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3 and not (suffix == "s" and w.endswith(("ss", "us", "is"))):
            w = w[:len(w) - len(suffix)] + replacement
            break
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    if len(w) > 3 and w[-1] == w[-2] and w[-1] not in "aeiou":
        w = w[:-1]
    return w


_DEFECT_STEMS = {stem(w) for w in _DEFECT_WORDS if "'" not in w}


_DESIGN_OBJECT_STEMS = {stem(w) for w in _DESIGN_OBJECTS}


def content_stems(text: str) -> list[str]:
    return [stem(t) for t in tokens(text) if t not in _STOP and t not in _ALL_VERBS and len(t) > 1 and not t.isdigit()]


def _sentences(text: str) -> list[str]:
    text = re.sub(r"```.*?```", " <code> ", text, flags=re.S)
    parts = re.split(r"(?<=[.!?])\s+|\n+|;\s+|^\s*(?:[-*•]|\d+[.)])\s+", text.strip(), flags=re.M)
    return [p.strip(" -*•\t") for p in parts if p and p.strip(" -*•\t")]


def _strip_lead(sentence: str) -> str:
    s = sentence.strip()
    changed = True
    while changed:
        changed = False
        for pattern in _LEAD:
            m = re.match(rf"^{pattern}", s, re.I)
            if m and m.end() < len(s):
                s, changed = s[m.end():], True
    return s


# ---------------------------------------------------------------- clause analysis

@dataclass
class Clause:
    text: str
    mood: str                 # question | request | imperative | statement
    verb: str = ""            # lemma of the main predicate, "" when there is none
    verb_class: str = ""      # one of the intents the verb points to
    object: str = ""          # the object noun phrase (up to the next clause marker)
    reference: str = TARGET_NONE   # new | existing | unspecified


def _object_phrase(rest_tokens: list[str]) -> list[str]:
    phrase = []
    for token in rest_tokens:
        if token in {"that", "which", "where", "when", "so", "because", "using", "with", "for", "to", "in", "on", "by", "from", "via", "and", "or", "but", "if", "while"} and phrase and token not in _DEFINITE | _INDEFINITE:
            break
        phrase.append(token)
    return phrase[:8]


def _reference_of(phrase: list[str], clause_text: str) -> str:
    head = phrase[:3]
    if any(t in {"my", "our", "your", "this", "existing", "current"} for t in phrase[:5]) and not _PATH.search(clause_text) and phrase[0] not in _INDEFINITE:
        return TARGET_EXISTING
    has_code_noun = any(t in _CODE_NOUNS or lemma(t) in _CODE_NOUNS for t in phrase)
    if _PATH.search(clause_text) or _TRACE.search(clause_text) or "<code>" in clause_text:
        return TARGET_EXISTING
    if head and head[0] in {"my", "our", "your", "this", "that", "these", "those", "its", "their", "existing", "current"}:
        return TARGET_EXISTING
    if "existing" in phrase or "current" in phrase:
        return TARGET_EXISTING
    if head and head[0] == "the" and has_code_noun:
        return TARGET_EXISTING
    if head and head[0] in _INDEFINITE:
        return TARGET_NEW
    if phrase and not has_code_noun:
        return TARGET_NEW   # a bare noun phrase ("an expense tracker", "inventory dashboard") names something to make
    return TARGET_NONE if not phrase else TARGET_EXISTING if has_code_noun and head and head[0] in _DEFINITE else TARGET_NEW


def analyse_clause(sentence: str) -> Clause:
    raw = sentence.strip()
    lowered = raw.lower().rstrip(" .!")
    toks = tokens(lowered)
    if not toks:
        return Clause(raw, "statement")
    is_q = raw.rstrip().endswith("?") or toks[0] in _WH or (toks[0] in _AUX and len(toks) > 2 and toks[1] not in {"you", "we"} | _ALL_VERBS)
    if toks[0] == "do" and len(toks) > 1 and toks[1] in {"something", "anything", "whatever", "stuff"} and not raw.rstrip().endswith("?"):
        is_q = False   # "do something useful" is a (vague) command, not a question
    # "can you build ..." / "could we add ..." is a polite request, not a question.
    polite = bool(re.match(r"^(?:can|could|would|will) (?:you|we)\b", lowered)) or lowered.startswith(("please", "help me", "let's", "let us"))
    if polite:
        is_q = False
    body = _strip_lead(raw)
    btoks = tokens(body)
    if re.match(r"^(?:could|can|may|would) (?:we|i) (?:please )?(?:have|get)\b", lowered) and not toks[0] in _WH:
        have = btoks.index("have") if "have" in btoks else btoks.index("get") if "get" in btoks else 0
        obj = _object_phrase(btoks[have + 1:])
        return Clause(raw, "request", "have", BUILD_NEW, " ".join(obj), _reference_of(obj, raw))
    # "Find a bug in this project", "look for bugs in the parser": seeking a defect is debugging, not making something new.
    # (Only when the thing sought is a defect: "find a library for dates" is not a debugging request.)
    seeking = btoks and (lemma(btoks[0]) in _SEEK_VERBS or (btoks[0] == "look" and len(btoks) > 1 and btoks[1] == "for"))
    if seeking and any(t in _DEFECT_WORDS or stem(t) in _DEFECT_STEMS for t in btoks[1:6]):
        obj = _object_phrase(btoks[1:])
        return Clause(raw, "question" if is_q else "imperative", btoks[0], FIX, " ".join(obj), _reference_of(obj, raw))
    if seeking and any(t in _REVIEW_TARGETS for t in btoks[1:6]):   # "identify potential issues in this codebase", "find suspicious patterns"
        obj = _object_phrase(btoks[1:])
        return Clause(raw, "question" if is_q else "imperative", btoks[0], REVIEW, " ".join(obj), _reference_of(obj, raw))
    for i in range(min(len(btoks) - 1, 4)):   # a verb + particle ("put together", "look over") before any plain verb
        phrasal = _PHRASAL.get((lemma(btoks[i]) if lemma(btoks[i]) in _ALL_VERBS else btoks[i], btoks[i + 1]))
        if phrasal and not (i and any(lemma(t) in _ALL_VERBS for t in btoks[:i])):
            obj = _object_phrase(btoks[i + 2:])
            while obj and obj[0] in {"with", "for", "about"}:
                obj = obj[1:]
            return Clause(raw, "question" if is_q else "imperative" if i == 0 else "request", btoks[i], phrasal, " ".join(obj), _reference_of(obj, raw))
    relative = next((i for i, t in enumerate(btoks) if t in {"that", "which", "where", "who", "whose", "when"}), len(btoks))
    verb_index = next((i for i, t in enumerate(btoks[:min(6, relative)]) if lemma(t) in _ALL_VERBS), None)
    if is_q and toks[0] in _WH:
        # "how do I build X", "what does this function do", "why is login failing": the wh-clause is a question about something.
        inner = next((i for i, t in enumerate(btoks[:7]) if lemma(t) in _ALL_VERBS and t not in {"do", "does", "did"}), None)
        obj = _object_phrase(btoks[inner + 1:]) if inner is not None else btoks[1:6]
        return Clause(raw, "question", lemma(btoks[inner]) if inner is not None else "", "", " ".join(obj), _reference_of(obj, raw))
    if verb_index is None and not is_q and re.match(r"^(?:i|we)(?:'d| would| really| do)?\s*(?:want|need|would like|like|wish|love|fancy|prefer|hope for)\b", lowered) and btoks:
        # "I want a website where ...", "I need a tool to track ...": a wish for something that does not exist yet is a request to make it.
        obj = _object_phrase(btoks)
        return Clause(raw, "request", "want", BUILD_NEW, " ".join(obj), _reference_of(obj, raw))
    if verb_index is None and not is_q and btoks and btoks[0] not in {"the", "my", "our", "this", "that", "these", "those", "its", "their", "give", "do", "take", "get"} and not any(
            t in _ACTION_NOUNS or t in {"existing", "current"} for t in btoks) and any(
            t in _CODE_NOUNS or lemma(t) in _CODE_NOUNS or any(t in w for k, w in _ARTIFACT_WORDS.items()) for t in btoks[:8]):
        # "A command-line calculator for basic arithmetic": a description of a thing, with no verb, names what to make.
        obj = _object_phrase(btoks)
        return Clause(raw, "request", "want", BUILD_NEW, " ".join(obj), TARGET_NEW)
    if verb_index is None:
        return Clause(raw, "question" if is_q else "statement", "", "", " ".join(btoks[:6]), _reference_of(btoks[:6], raw))
    verb = lemma(btoks[verb_index])
    cls = next((name for name, group in _VERB_CLASSES if verb in group), "")
    obj_tokens = _object_phrase(btoks[verb_index + 1:])
    # "walk me through X", "show me how X works", "tell me about X": drop the object-pronoun and the particle.
    while obj_tokens and obj_tokens[0] in {"me", "us", "through", "about", "how", "what", "why", "up", "out", "over", "into", "to"}:
        obj_tokens = obj_tokens[1:]
    mood = "question" if is_q else "imperative" if verb_index == 0 else "request"
    return Clause(raw, mood, verb, cls, " ".join(obj_tokens), _reference_of(obj_tokens, raw))


# ---------------------------------------------------------------- analysis result

@dataclass
class OpenQuestion:
    question: str
    why: str
    default: str = ""


@dataclass
class ProjectMatch:
    decision: str                       # continue | new | ask
    project_id: str | None = None
    score: float = 0.0
    evidence: list[str] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)   # [{project_id, name, score}] best first (for ask)


@dataclass
class TaskAnalysis:
    intent: str
    confidence: float
    evidence: list[str]
    target: str                              # new | existing | unspecified
    artifacts: list[str]                     # web, api, cli, database, ... (what kind of thing it concerns)
    features: list[str]                      # authentication, database, web_ui, api (the Manager's existing feature words)
    requirements: list[str]                  # the clauses and listed items, as extracted
    languages: list[str]                     # other languages or stacks mentioned that AETHER's builders do not produce
    assumptions: list[str]
    open_questions: list[OpenQuestion]
    explicit_new_project: bool = False       # the request itself asks for a separate/new project
    has_code_context: bool = False           # a path, a trace or pasted code was supplied
    follow_up: ProjectMatch = field(default_factory=lambda: ProjectMatch("new"))
    software_signal: bool = False             # the rules found software evidence (software words, code, a path, a trace, or a project in context)
    source: str = "rules"                    # where the intent came from: "rules" or "model" (a model-sourced reading is never executable)
    model_opinion: dict | None = None         # the local model's second opinion when it was asked (kept for the record)

    def to_dict(self) -> dict:
        return asdict(self)


def _split_items(requirement: str) -> list[str]:
    """The requirement as a short list: each sentence or bullet, and the items of a 'with X, Y and Z' enumeration."""
    items: list[str] = []
    for sentence in _sentences(requirement):
        clean = sentence.strip().rstrip(".!")
        if clean and clean != "<code>":
            items.append(clean)
        m = re.search(r"\b(?:with|including|that (?:has|have|supports?|lets?|allows?)|where users can|which (?:has|supports?|lets?))\b(.+)$", clean, re.I)
        if m:
            parts = [p.strip(" ,.") for p in re.split(r",|\band\b|\bplus\b", m.group(1)) if len(p.strip(" ,.")) > 2]
            if len(parts) > 1:
                items.extend(f"• {p}" for p in parts)
    return items[:14]


def _artifacts(text_tokens: list[str]) -> list[str]:
    found = []
    for artifact, words in _ARTIFACT_WORDS.items():
        if artifact == "app":
            continue
        if any(t in words or lemma(t) in words or stem(t) in words for t in text_tokens):
            found.append(artifact)
    if not found and any(t in _ARTIFACT_WORDS["app"] or lemma(t) in _ARTIFACT_WORDS["app"] for t in text_tokens):
        found.append("app")
    return found


def artifacts_present(all_tokens: list[str]) -> bool:
    return bool(_artifacts(all_tokens))


def analyse(requirement: str, *, has_project_context: bool = False, project_count: int = 0) -> TaskAnalysis:
    """Understand one request. `has_project_context` says a project is in context (the user is inside one, or named one).
    Nothing is executed and nothing is written."""
    text = " ".join(requirement.split())
    sentences = _sentences(requirement) or ([text] if text else [])
    clauses = [analyse_clause(s) for s in sentences if s != "<code>"]
    all_tokens = tokens(text)
    lowered = text.lower()
    code_context = bool(_PATH.search(requirement) or _TRACE.search(requirement) or "```" in requirement)
    defect_words = [t for t in all_tokens if t in _DEFECT_WORDS or stem(t) in _DEFECT_STEMS]
    negated_failure = bool(re.search(r"\b(?:not|n't|never|stops?|keeps?)\b[^.]{0,25}\b(?:work|working|load|loading|run|running|start|starting|respond|responding|save|saving)\b", lowered)
                           or re.search(r"\bnothing (?:happens|works|shows|appears|changes)\b|\bno (?:response|output|result|effect|data)\b|\bblank (?:screen|page)\b|\boff by\b|\b(?:not|isn't|aren't) (?:correct|right|accurate|matching)\b|\bdoes(?:n't| not) match\b|\bmismatch\b|\binstead of (?:the )?(?:expected|correct)\b|\bshould (?:be|show|return|display)\b[^.]{0,40}\bbut\b|\bwith (?:a|an) (?:error|timeout|exception)\b", lowered))
    explicit_new = bool(_NEW_MARKERS.search(text))

    scores: Counter = Counter()
    evidence: dict[str, list[str]] = {i: [] for i in INTENTS}

    def add(intent: str, points: float, why: str) -> None:
        scores[intent] += points
        evidence[intent].append(why)

    for position, clause in enumerate(clauses):
        weight = 1.0 if position == 0 else 0.5   # the first clause carries the request; later ones add detail
        if clause.mood == "question":
            if clause.verb_class in (BUILD_NEW, EXTEND) and clause.reference != TARGET_EXISTING:
                add(EXPLAIN, 1.5 * weight, f"a how-to question about “{clause.verb} {clause.object}”".strip())
            else:
                add(EXPLAIN, 1.2 * weight, f"a question (“{clause.text[:60]}”)")
            clause_tokens = tokens(clause.text)
            state_hits = [t for t in clause_tokens if t in _STATE_WORDS]
            agent_hits = [t for t in clause_tokens if t in _AGENT_WORDS]
            strong = {"status", "progress", "pass", "passed", "finished", "done", "complete", "completed", "failed", "approved", "ready", "far", "remaining", "blocking", "blocked", "pending", "stalled"}
            if state_hits and (len(state_hits) + len(agent_hits) >= 2 or strong & set(state_hits)):
                add(STATUS, (1.6 + 0.3 * min(len(state_hits) + len(agent_hits), 3)) * weight, "asks about " + ", ".join(sorted(set(state_hits + agent_hits))[:3]))
                scores[EXPLAIN] -= 0.8 * weight
            if any(t in _DEFECT_WORDS for t in clause_tokens):
                add(FIX, 1.0 * weight, "describes something that goes wrong")
            continue
        verb_class = clause.verb_class
        if verb_class == DESIGN:
            obj_words = {stem(t) for t in tokens(clause.object)}
            if obj_words & _DESIGN_OBJECT_STEMS:
                add(DESIGN, 2.2 * weight, f"“{clause.verb}” applied to a design artifact ({clause.object})")
            else:
                add(BUILD_NEW, 1.6 * weight, f"“{clause.verb} {clause.object}” read as making it")
        elif verb_class == BUILD_NEW:
            if clause.reference == TARGET_EXISTING:
                add(EXTEND, 1.4 * weight, f"“{clause.verb}” applied to an existing thing ({clause.object})")
            elif has_project_context and clause.verb in {"implement", "integrate"} and not any(t in _ARTIFACT_WORDS["app"] or lemma(t) in _ARTIFACT_WORDS["app"] for t in tokens(clause.object)):
                add(EXTEND, 2.0 * weight, f"“{clause.verb}” adds a capability to the project in context ({clause.object})")   # not a stand-alone thing to build
            else:
                add(BUILD_NEW, 2.0 * weight, f"“{clause.verb}” with a new thing to make ({clause.object or 'unspecified'})")
        elif verb_class == EXTEND:
            if clause.verb in _PRESUPPOSING:
                add(EXTEND, 2.2 * weight, f"“{clause.verb}” changes something that already exists ({clause.object or 'the project'})")
            elif clause.reference == TARGET_EXISTING or has_project_context:
                add(EXTEND, 2.0 * weight, f"“{clause.verb}” changes something that exists ({clause.object or 'the project'})")
            elif clause.reference == TARGET_NEW and project_count:
                add(EXTEND, 1.5 * weight, f"“{clause.verb} {clause.object}” adds to something, and projects exist")
                add(BUILD_NEW, 1.0 * weight, f"“{clause.verb} {clause.object}” could also be a new thing")
            elif clause.reference == TARGET_NEW:
                add(BUILD_NEW, 1.2 * weight, f"“{clause.verb} {clause.object}” has no project to change, so it reads as a new thing")
                add(EXTEND, 0.8 * weight, f"“{clause.verb}” normally changes something that exists")
            else:
                add(EXTEND, 1.2 * weight, f"“{clause.verb}” normally changes something that exists")
        elif verb_class == FIX:
            add(FIX, 2.4 * weight, f"“{clause.verb}” means correcting a defect ({clause.object or 'unspecified'})")
        elif verb_class == REVIEW:
            if clause.verb in {"test", "check", "verify", "validate"} and clause.reference == TARGET_NEW:
                add(BUILD_NEW, 0.8 * weight, f"“{clause.verb}” of something new is part of making it")
                add(REVIEW, 0.8 * weight, f"“{clause.verb}” can mean inspecting existing work")
            else:
                add(REVIEW, 2.2 * weight, f"“{clause.verb}” means inspecting existing work ({clause.object or 'unspecified'})")
        elif verb_class == EXPLAIN:
            add(EXPLAIN, 2.2 * weight, f"“{clause.verb}” asks for an explanation ({clause.object or 'unspecified'})")
        elif clause.mood == "statement" and not clause.verb:
            pass

    for sentence_clause in clauses:   # action nouns: "a security audit", "a cleanup" (not in questions, which ask about them)
        if sentence_clause.mood != "question" and not sentence_clause.verb_class:   # a light verb ("give", "do") or none at all
            clause_tokens = tokens(sentence_clause.text)
            for position, t in enumerate(clause_tokens):
                noun_intent = _ACTION_NOUNS.get(t)
                following = clause_tokens[position + 1] if position + 1 < len(clause_tokens) else ""
                if noun_intent and (not following or following in _STOP):   # the noun heads its phrase ("a security audit"), it is not a modifier ("summary chart")
                    add(noun_intent, 1.8, f"“{t}” names the action asked for")
                    break
    run_noun = r"(?:review|build|task|run|test|tests|job|check|plan|approval|developer|tester|reviewer|planner|architect|manager|agent|step)"
    status_phrase2 = re.search(rf"\b(?:is|are|was|did|has|have|does|do)\b[^.?]{{0,24}}\b{run_noun}\b[^.?]{{0,30}}\b(?:done|finished|complete|completed|ready|running|working|stuck|failed|succeed|succeeded|pass|passed|waiting|blocked)\b|"
                               rf"\b(?:where|what|how)\b[^.?]{{0,20}}\b(?:developer|tester|reviewer|planner|architect|manager)\b|\bwhat has the (?:developer|tester|reviewer|planner|architect|manager)\b|"
                               rf"\b(?:anything|something) (?:waiting|pending|blocked|failed)\b|\bhow long until\b|\bhas anything (?:failed|finished|broken)\b|\bwhich (?:step|agent|stage)\b|"
                               rf"\b(?:did|has) the (?:last |latest |current )?(?:run|task|build|tests?) (?:succeed|finish|fail|pass|complete)", lowered)
    if status_phrase2 and (has_project_context or project_count):
        add(STATUS, 2.4, "asks about the state of the work AETHER is doing")
        scores[EXPLAIN] -= 1.2
    status_phrase = re.search(r"\b(?:where|how far) (?:are|am|is) (?:we|i|it|things|the \w+)\b|\bwhat(?:'s| is| are) (?:left|next|remaining|happening|going on|the status)\b|\b(?:any )?(?:update|news) on\b|\bhow(?:'s| is) (?:it|the \w+) going\b", lowered)
    if status_phrase:
        add(STATUS, 2.2, "asks where the work stands")
        scores[EXPLAIN] -= 1.0
    symptom = bool(_ERROR_TOKEN.search(requirement) or _CONTRAST_FAILURE.search(lowered))
    if symptom and not defect_words and not negated_failure:
        add(FIX, 1.6, "describes a symptom (an error, a failure pattern, or something that stopped or went wrong)")
    review_cue = bool(_REVIEW_PHRASE.search(lowered))
    quality_q = any(t in _QUALITY for t in all_tokens) and bool(re.match(r"^(?:is|are|does|do|can|how|would|could)\b", lowered)) \
        and any(t in _CODE_NOUNS or t in {"code", "module", "sql", "query", "schema", "tests"} or lemma(t) in _CODE_NOUNS for t in all_tokens)
    if review_cue and not scores[REVIEW]:
        add(REVIEW, 1.8, "asks for someone to look the work over")
    if quality_q:
        add(REVIEW, 2.2, "asks for a judgement of quality (safe, readable, correct, ...)")
        scores[EXPLAIN] -= 1.0
    if defect_words or negated_failure:
        words = sorted(set(defect_words))[:3] or ["not working"]
        add(FIX, 1.3 + (0.4 if code_context else 0.0), "reports a problem (" + ", ".join(words) + ")")
    if code_context:
        add(FIX if (defect_words or negated_failure or _TRACE.search(requirement)) else REVIEW, 0.6, "includes code, a file path or an error trace")
        for intent in (EXTEND, FIX, REVIEW, EXPLAIN):
            if scores[intent]:
                scores[intent] += 0.3
    if _CONTINUATION.search(text) and project_count and not scores[BUILD_NEW]:
        add(EXTEND, 1.2, "continues earlier work (“also”, “now”, “next”)")
    if explicit_new and scores[BUILD_NEW] >= 0:
        add(BUILD_NEW, 1.0, "asks for a new/separate project")
    if has_project_context and not scores[BUILD_NEW] and (scores[EXTEND] or not scores):
        add(EXTEND, 0.5, "a project is in context")

    software_vocab = (_CODE_NOUNS | {w for words in _ARTIFACT_WORDS.values() for w in words} | {"python", "function", "bug", "test", "code", "regex", "query", "pull", "commit", "branch", "git", "github", "diff", "merge",
                                                                         "deploy", "docker", "container", "compile", "stack", "trace", "cache", "middleware", "scheduler", "dependency", "config",
                                                                         "loop", "variable", "array", "string", "integer", "syntax", "runtime", "thread", "process", "memory", "recursion",
                                                                         "decorator", "mutex", "semaphore", "refactor", "repository", "repo", "algorithm", "compiler",
                                                                         "framework", "library", "sdk", "json", "xml", "html", "css", "http", "url", "sql", "regex",
                                                                         "debug", "log", "logs", "unit", "latency", "bandwidth", "frontend", "backend", "login", "logout",
                                                                         "password", "token", "session", "cookie", "upload", "download", "database", "table", "column"}
                      | _PYTHON_WORDS | _OTHER_STACKS)
    software_stems = {stem(w) for w in software_vocab}
    has_software_words = any(t in software_vocab or stem(t) in software_stems for t in all_tokens)
    clause_objects = [c for c in clauses if c.verb]
    vague = bool(clause_objects) and all(
        ((not c.object and len(all_tokens) <= 2) or (c.object and all(t in _VAGUE_OBJECT | _VAGUE_QUALITY | _STOP for t in tokens(c.object))))
        for c in clause_objects[:2]) \
        and not has_software_words and not code_context and not (scores[FIX] and symptom)
    if vague and len(all_tokens) <= 8:
        for intent_name in (BUILD_NEW, EXTEND, FIX, REVIEW, EXPLAIN, DESIGN):
            scores[intent_name] = min(scores[intent_name], 0.6)
        evidence[UNCLEAR].append("the request refers to something without saying what")
    non_software_signal = (any(t in _NON_SOFTWARE_DELIVERABLE for t in all_tokens) or bool(_ARITHMETIC.search(lowered))
                           or bool(_PERSONAL.search(lowered))
                           or (bool(_FACT_QUESTION.search(lowered.strip())) and len(all_tokens) >= 4))
    out_of_scope = non_software_signal and not (has_software_words or has_project_context or code_context or symptom)
    if not (has_software_words or has_project_context or code_context) and (non_software_signal or not project_count):
        for subject_intent in (EXPLAIN, REVIEW, FIX, EXTEND):   # these need code to work on; a bare "tell me a joke" has none
            if scores[subject_intent]:
                scores[subject_intent] *= 0.3
                evidence[subject_intent].append("nothing in the request is about software")
    ranked = scores.most_common()
    if out_of_scope:
        intent, confidence, why = OUT_OF_SCOPE, 0.8, ["nothing in the request is about software, and it asks for something else (writing, facts, advice, maths, ...)"]
    elif not ranked or ranked[0][1] < 1.0:
        intent, confidence, why = UNCLEAR, 0.2, ["no recognisable action was found"]
    else:
        intent = ranked[0][0]
        top = ranked[0][1]
        second = ranked[1][1] if len(ranked) > 1 else 0.0
        margin = (top - second) / top
        confidence = round(max(0.2, min(0.97, 0.45 + 0.35 * min(top / 3.0, 1.0) + 0.3 * margin)), 2)
        if margin < 0.12:
            intent, confidence, why = UNCLEAR, round(min(confidence, 0.4), 2), [f"{ranked[0][0]} and {ranked[1][0]} are about equally likely"]
        else:
            why = evidence[intent][:4]

    if intent == BUILD_NEW and not (has_software_words or code_context or has_project_context or artifacts_present(all_tokens)):
        # A verb that makes things, applied to something that is not named as software ("compose something lovely", "make a table
        # booking"): the verb alone is weak evidence, so the reading is marked uncertain and, if a model is available, double-checked.
        confidence = min(confidence, 0.6)
        why = list(why) + ["nothing in the request names software, so this reading is uncertain"]

    # What the request points at.
    existing_signal = code_context or any(c.reference == TARGET_EXISTING for c in clauses[:2])
    if intent in EXISTING_CODE_INTENTS:
        target = TARGET_EXISTING
    elif intent == BUILD_NEW or intent == DESIGN:
        target = TARGET_NEW
    elif intent == STATUS:
        target = TARGET_EXISTING
    else:
        target = TARGET_EXISTING if existing_signal else TARGET_NONE

    artifacts = _artifacts(all_tokens)
    languages = sorted({t for t in all_tokens if t in _OTHER_STACKS})
    features = detect_features(text)
    assumptions: list[str] = []
    questions: list[OpenQuestion] = []
    if intent == BUILD_NEW and not artifacts:
        assumptions.append("The kind of application is not stated, so it is treated as a Python application.")
    if intent in (BUILD_NEW, DESIGN) and not languages:
        assumptions.append("Python is assumed; AETHER's builders write Python (standard library by default).")
    if intent in EXISTING_CODE_INTENTS and not has_project_context and not code_context:
        questions.append(OpenQuestion("Which project or folder do you mean?", "The request refers to existing code, but none is attached or selected.", ""))
    if intent == UNCLEAR:
        questions.append(OpenQuestion("What would you like AETHER to do (build something, change or fix existing code, review it, or explain it)?",
                                      "The request has no clear action.", ""))

    return TaskAnalysis(software_signal=bool(has_software_words or code_context or has_project_context), intent=intent, confidence=confidence, evidence=why, target=target, artifacts=artifacts, features=features,
                        requirements=_split_items(requirement), languages=languages, assumptions=assumptions, open_questions=questions,
                        explicit_new_project=explicit_new, has_code_context=code_context)


# ---------------------------------------------------------------- follow-up detection

@dataclass
class ProjectDigest:
    """What is known about an existing project: its name and the words of its own history."""

    project_id: str
    name: str
    texts: list[str]          # the project's requests and task titles, oldest first
    features: list[str] = field(default_factory=list)
    updated_at: str = ""


def _tfidf(documents: list[list[str]]) -> tuple[list[dict[str, float]], dict[str, float]]:
    n = len(documents)
    df: Counter = Counter()
    for doc in documents:
        df.update(set(doc))
    idf = {term: math.log((1 + n) / (1 + count)) + 1.0 for term, count in df.items()}
    vectors = []
    for doc in documents:
        counts = Counter(doc)
        vec = {term: (1 + math.log(c)) * idf[term] for term, c in counts.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        vectors.append({t: v / norm for t, v in vec.items()})
    return vectors, idf


def match_projects(requirement: str, analysis: TaskAnalysis, projects: list[ProjectDigest], *, context_project_id: str | None = None) -> ProjectMatch:
    """Decide whether a request continues one of `projects`, starts a new one, or needs the user to choose.

    `context_project_id` is the project the user is currently inside; it is the strongest signal and is overridden only by a request
    that explicitly asks for a new or separate project."""
    by_id = {p.project_id: p for p in projects}
    if analysis.explicit_new_project:
        return ProjectMatch("new", evidence=["the request asks for a new or separate project"])
    if context_project_id and context_project_id in by_id:
        return ProjectMatch("continue", context_project_id, 1.0, ["the request was made inside this project"])
    if not projects:
        return ProjectMatch("new", evidence=["there are no projects yet"])

    query = content_stems(requirement)
    docs = [[s for text in p.texts for s in content_stems(text)] + content_stems(p.name) * 2 for p in projects]
    vectors, idf = _tfidf(docs + [query])
    qvec = vectors[-1]
    lowered = requirement.lower()
    scored = []
    named_by: dict[str, bool] = {}   # which projects the request names (a signal that is not text similarity)
    for project, vec in zip(projects, vectors[:-1]):
        cosine = sum(qvec.get(t, 0.0) * w for t, w in vec.items())
        name_tokens = [stem(t) for t in tokens(project.name) if t not in _STOP]
        present = sum(1 for t in name_tokens if t in query)
        named = bool(name_tokens) and (present == len(name_tokens) or (len(name_tokens) >= 3 and present / len(name_tokens) >= 0.66) or
                                       (len(name_tokens) == 2 and present == 2))
        quoted = project.name.lower() in lowered
        score = cosine
        why = []
        if quoted:
            score += 0.45
            why.append(f"the request names the project “{project.name}”")
        elif named:
            score += 0.3
            why.append("the request uses the project's name words")
        shared = sorted({t for t in query if t in vec})[:5]
        if shared:
            why.append("shares words with the project: " + ", ".join(shared))
        feature_overlap = set(analysis.features) & set(project.features)
        if feature_overlap and cosine > 0.1:
            score += 0.05
            why.append("same features (" + ", ".join(sorted(feature_overlap)) + ")")
        scored.append((min(score, 1.0), project, why))
        named_by[project.project_id] = quoted or named
    scored.sort(key=lambda item: (item[0], item[1].updated_at), reverse=True)
    best_score, best, best_why = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    candidates = [{"project_id": p.project_id, "name": p.name, "score": round(s, 2)} for s, p, _ in scored[:3] if s > 0.05]
    continuation = bool(_CONTINUATION.search(requirement))
    needs_project = analysis.intent in EXISTING_CODE_INTENTS or analysis.intent == STATUS or (analysis.intent == UNCLEAR and continuation)
    margin = best_score - second_score

    if needs_project:
        # The request is about something that already exists, so it belongs to a project: continue the clear match, ask when unclear.
        definite_only = len(projects) == 1 and analysis.target == TARGET_EXISTING
        # Similarity alone never continues a project: it also needs the request to name the project or to say it continues earlier work.
        independent = named_by.get(best.project_id, False) or continuation
        if best_score >= 0.5 and margin >= 0.15 and independent:
            return ProjectMatch("continue", best.project_id, round(best_score, 2), best_why, candidates)
        if definite_only and best_score >= 0.1:
            return ProjectMatch("continue", best.project_id, round(best_score, 2), best_why + ["it is the only project"], candidates)
        if analysis.has_code_context and best_score < 0.25:
            return ProjectMatch("new", evidence=["the request brings its own code or path"], candidates=candidates)
        return ProjectMatch("ask", None, round(best_score, 2), ["this refers to something that exists, and it is not clear which project"], candidates or
                            [{"project_id": p.project_id, "name": p.name, "score": 0.0} for p in projects[:3]])
    # A request to make something is a new project, even when it resembles an existing one (a repeated prompt is a new project, as
    # before, and the evidence says so). It continues a project only when it also says it continues earlier work ("also", "now",
    # "next") AND matches that project clearly.
    strong = continuation and best_score >= 0.45 and margin >= 0.1 and (named_by.get(best.project_id, False) or best_score >= 0.6)
    if strong:
        return ProjectMatch("continue", best.project_id, round(best_score, 2), best_why, candidates)
    return ProjectMatch("new", None, round(best_score, 2), ["no existing project matches this request closely"] if best_score < 0.3 else
                        [f"similar to “{best.name}”, but a request to build something is a new project unless it says it continues earlier work"], candidates)


def analysis_from_dict(data: dict) -> TaskAnalysis:
    """Rebuild a stored analysis (tolerant: a missing or odd field takes its default, so an older run never fails to load)."""
    follow = data.get("follow_up") or {}
    return TaskAnalysis(
        intent=data.get("intent") if data.get("intent") in INTENTS else UNCLEAR, confidence=float(data.get("confidence") or 0.0),
        evidence=[str(e) for e in data.get("evidence") or []], target=str(data.get("target") or TARGET_NONE),
        artifacts=[str(a) for a in data.get("artifacts") or []], features=[str(f) for f in data.get("features") or []],
        requirements=[str(r) for r in data.get("requirements") or []], languages=[str(x) for x in data.get("languages") or []],
        assumptions=[str(a) for a in data.get("assumptions") or []],
        open_questions=[OpenQuestion(str(q.get("question", "")), str(q.get("why", "")), str(q.get("default", "")))
                        for q in data.get("open_questions") or [] if isinstance(q, dict)],
        explicit_new_project=bool(data.get("explicit_new_project")), has_code_context=bool(data.get("has_code_context")),
        source="model" if data.get("source") == "model" else "rules", software_signal=bool(data.get("software_signal")),
        model_opinion=data.get("model_opinion") if isinstance(data.get("model_opinion"), dict) else None,
        follow_up=ProjectMatch(str(follow.get("decision") or "new"), follow.get("project_id"), float(follow.get("score") or 0.0),
                               [str(e) for e in follow.get("evidence") or []], list(follow.get("candidates") or [])))


@dataclass
class Understanding:
    analysis: TaskAnalysis
    match: ProjectMatch


def understand(requirement: str, projects: list[ProjectDigest] | None = None, *, context_project_id: str | None = None,
               force_new: bool = False) -> Understanding:
    """The whole read of a request: its intent, and which project it belongs to. The intent depends on the project (the same words
    mean a change when a project is in context), and the project depends on the intent, so the request is read once, matched, and
    read again if the match put it inside a project."""
    projects = projects or []
    in_context = bool(context_project_id) and any(p.project_id == context_project_id for p in projects)
    analysis = analyse(requirement, has_project_context=in_context, project_count=len(projects))
    if force_new:
        analysis.explicit_new_project = True
    match = match_projects(requirement, analysis, projects, context_project_id=context_project_id)
    if match.decision == "continue" and not in_context:
        analysis = analyse(requirement, has_project_context=True, project_count=len(projects))
    analysis.follow_up = match
    if match.decision == "ask":
        analysis.open_questions.append(OpenQuestion("Which project does this belong to?", "It refers to existing work and more than one project could be meant.", ""))
    return Understanding(analysis, match)
