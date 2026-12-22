"""What kind of read-only analysis a request about an imported project asks for, and what it asks to change.

Only reading is ever offered from a snapshot: an *explanation*, or a *review* that lists potential problems found by static inspection. A request that
asks for a change (fix, repair, patch, rewrite, refactor, implement, modify, apply) or any extension is never read-only, and is refused honestly elsewhere.
This module only reads the wording; nothing is executed or written."""

import re

from aether.understanding import EXPLAIN, EXTEND, FIX, REVIEW

EXPLAIN_KIND, REVIEW_KIND = "explain", "review"

_CHANGE = re.compile(r"\b(?:fix|fixes|fixing|repair|patch|rewrite|refactor|implement|modify|apply|correct|resolve|solve|remove|delete|replace|change|update|upgrade|migrate)\b", re.I)
_SEARCH = re.compile(r"\b(?:find|identify|detect|spot|locate|look(?:ing)? for|hunt|list|show|report|point out|check|audit|scan|inspect|review|analy[sz]e|"
                     r"explain|describe|tell|what|which|are there|is there|any)\b", re.I)
_PROBLEM = re.compile(r"\b(?:bugs?|defects?|issues?|problems?|vulnerabilit\w*|vulnerable|suspicious|weakness\w*|flaws?|smells?|risks?|risky|insecure|unsafe|"
                      r"anti-?patterns?|errors?|mistakes?|wrong|broken|crash\w*|leaks?)\b", re.I)


def asks_to_change(requirement: str) -> bool:
    """Whether the wording asks for the code to be changed. (A review asked 'to fix' is not read-only, so it is not answered as one.)"""
    return bool(_CHANGE.search(requirement))


def mode(intent: str, requirement: str) -> str | None:
    """'explain', 'review', or None when the request cannot be answered by reading alone."""
    if intent == EXTEND:
        return None
    if asks_to_change(requirement):
        return None
    if intent == EXPLAIN:
        return REVIEW_KIND if _PROBLEM.search(requirement) else EXPLAIN_KIND
    if intent == REVIEW:
        return REVIEW_KIND
    if intent == FIX:   # only a search for problems ("find a bug"), never a repair or a debugging session that runs the code
        return REVIEW_KIND if _SEARCH.search(requirement) and _PROBLEM.search(requirement) else None
    return None


def named_component(requirement: str) -> str | None:
    """'the authentication module', 'the billing service': the component the request names, if it names one."""
    found = re.search(r"\b(?:in|of|for|about|within|inside|on)\s+(?:the\s+)?([A-Za-z][\w\- ]{1,40}?)\s+(?:module|component|package|service|layer|code|file|folder|directory|class|subsystem|feature|logic)\b",
                      requirement, re.I)
    if not found:
        return None
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9_]+", found.group(1).lower()) if w not in {"this", "that", "our", "my", "your", "main", "whole", "entire"}]
    return " ".join(words) or None
