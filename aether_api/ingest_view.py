"""Ingestion results as API views. Every string that came from the user's files (names, README text, scripts) passes through `scrub`
(no home folder or user name) and the summary through `redact` already (no secret-shaped values). The absolute path of the selected
folder is never part of any view: only its name."""

from pathlib import PurePosixPath

from aether import ingestion, inspection
from aether_api import schemas
from aether_api.presenters import scrub


def _scrubbed(value):
    if isinstance(value, str):
        return scrub(value) or ""
    if isinstance(value, list):
        return [_scrubbed(v) for v in value]
    if isinstance(value, dict):
        return {_scrubbed(k) if isinstance(k, str) else k: _scrubbed(v) for k, v in value.items()}
    return value


def summary_view(summary: dict) -> schemas.SnapshotSummaryView:
    return schemas.SnapshotSummaryView(**_scrubbed({k: v for k, v in summary.items() if k in schemas.SnapshotSummaryView.model_fields}))


def limits_view(limits: dict) -> schemas.LimitsView:
    return schemas.LimitsView(max_files=limits["max_files"], max_file_bytes=limits["max_file_bytes"], max_total_bytes=limits["max_total_bytes"],
                              extra_excluded_dirs=list(limits.get("extra_excluded_dirs", [])))


def counts_view(included_files: int, included_bytes: int, file_counts: dict, dir_counts: dict, skipped: dict) -> schemas.ImportCounts:
    rows = [schemas.ReasonCount(reason=reason, label=ingestion.REASONS.get(reason, reason), count=count)
            for reason, count in sorted(file_counts.items(), key=lambda kv: -kv[1]) if count]
    rows += [schemas.ReasonCount(reason=reason, label="folder: " + ingestion.REASONS.get(reason, reason), count=count)
             for reason, count in sorted(dir_counts.items(), key=lambda kv: -kv[1]) if count]
    return schemas.ImportCounts(included_files=included_files, included_bytes=included_bytes, excluded_files=sum(file_counts.values()),
                                excluded_directories=sum(dir_counts.values()), by_reason=rows, skipped_directories=_scrubbed(dict(skipped)))


def excluded_items(items: list) -> list[schemas.ExcludedItem]:
    return [schemas.ExcludedItem(path=scrub(i["path"]) or "", reason=i["reason"], label=ingestion.REASONS.get(i["reason"], i["reason"]),
                                 size=i.get("size"), is_dir=bool(i.get("is_dir"))) for i in items]


def preview_view(scan: ingestion.ScanResult, limits: ingestion.Limits, summary: dict | None, token: str | None,
                 existing_project_id: str | None) -> schemas.ImportPreview:
    can_accept = not scan.violations and scan.project_root_ok and bool(scan.files)
    warnings = []
    if not scan.project_root_ok and not scan.violations:
        warnings.append("This does not look like a project folder: it has no project file (package.json, pyproject.toml, requirements.txt, ...) "
                        f"and fewer than {ingestion.MIN_SOURCE_FILES} source files. Choose the folder that contains the project.")
    if not scan.files and not scan.violations:
        warnings.append("No readable text files would be included, so there is nothing to snapshot.")
    if scan.excluded_counts.get("secret_content"):
        warnings.append(f"{scan.excluded_counts['secret_content']} file(s) look like they contain secrets and will not be stored.")
    if scan.excluded_counts.get("cloud_placeholder"):
        warnings.append(f"{scan.excluded_counts['cloud_placeholder']} file(s) exist only in the cloud (not downloaded); AETHER does not open them. "
                        "Make them available offline and preview again to include them.")
    items = [{"path": e.path, "reason": e.reason, "size": e.size, "is_dir": e.is_dir} for e in scan.excluded]
    return schemas.ImportPreview(
        folder_label=scrub(scan.label) or "folder", git_repository=scan.is_git, project_root_ok=scan.project_root_ok, markers=sorted(set(scan.markers)),
        can_accept=can_accept,
        counts=counts_view(len(scan.files), scan.total_bytes, dict(scan.excluded_counts), dict(scan.excluded_dir_counts), dict(scan.skipped_dirs)),
        excluded=excluded_items(items), excluded_truncated=(sum(scan.excluded_counts.values()) + sum(scan.excluded_dir_counts.values())) > len(items),
        violations=[schemas.ImportViolation(**v) for v in scan.violations], warnings=warnings, limits=limits_view(limits.to_dict()),
        summary=summary_view(summary) if summary else None, preview_token=token if can_accept else None, existing_project_id=existing_project_id)


def brief_view(manifest: dict, current: bool = False) -> schemas.SnapshotBrief:
    return schemas.SnapshotBrief(
        snapshot_id=manifest["snapshot_id"], created_at=manifest.get("created_at", ""), source_label=scrub(manifest.get("source_label", "")) or "",
        file_count=manifest["totals"]["files"], bytes=manifest["totals"]["bytes"], excluded_files=manifest["totals"].get("excluded_files", 0),
        manifest_hash=manifest.get("manifest_hash", ""), current=current)


def manifest_counts(manifest: dict) -> schemas.ImportCounts:
    excluded = manifest.get("excluded", {})
    return counts_view(manifest["totals"]["files"], manifest["totals"]["bytes"], excluded.get("counts", {}), excluded.get("directory_counts", {}),
                       excluded.get("skipped_directories", {}))


def detail_view(project_id: str, manifest: dict, summary: dict, integrity: dict, current: bool) -> schemas.SnapshotDetail:
    return schemas.SnapshotDetail(
        project_id=project_id, snapshot=brief_view(manifest, current), counts=manifest_counts(manifest),
        excluded=excluded_items(manifest.get("excluded", {}).get("listed", [])), limits=limits_view(manifest.get("limits", {})),
        summary=summary_view(summary),
        files=[schemas.ManifestFileView(path=scrub(f["path"]) or "", size=f["size"], sha256=f["sha256"], lines=f.get("lines", 0),
                                        language=inspection.language_of(f["path"])) for f in manifest["files"]],
        integrity=schemas.IntegrityView(checked=integrity["checked"], ok=integrity["ok"],
                                        problems=[schemas.IntegrityProblem(path=scrub(p["path"]) or "", problem=p["problem"]) for p in integrity["problems"]]),
        markers=list(manifest.get("markers", [])), git_repository=bool(manifest.get("git_repository")))
