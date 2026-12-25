"""Commons-owned bounded read projections for family-agent context.

This is the read boundary used by Language Service.  It is intentionally a
small query surface over the owning architecture and pressure services: the
caller receives validated identities, lifecycle-aware rows, and an explicit
freshness state, never Commons' storage layout or raw records.

Phase IV-B adds dependency-keyed incremental per-pressure partition projection:
- Each pressure forms an exact working-set partition keyed by its record,
  observations, events, and repository-manifest content digests.
- Unchanged registries reuse the verified expected-view and compact-row table
  while still reading and checking ``views/unresolved-language.json`` live.
- Localized mutations recompute and natively fold only the affected partitions
  while preserving byte-identical output to full canonical reconstruction.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .architecture import architecture_query, load_architecture_model, validate_architecture_model
from .canonical import canonical_json
from .pressure import PressureRegistry
from .pressure_runtime import (
    _atomic_cache_write,
    _cache_root,
    pressure_kernel_stamp_identity,
)

SCHEMA = "commons.mncs.family-agent-projection/1"
_PROJECTION_CACHE_SCHEMA = "mncs.commons.pressure-projection-cache/1"


def _identity(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(value)).hexdigest()


def _scan_pressure_inputs(
    root: Path,
) -> tuple[str, dict[str, bytes], dict[str, str]]:
    """Single-pass read and SHA-256 hash of all non-view JSON files under ``root``."""
    entries: list[tuple[str, str]] = []
    raw_by_rel: dict[str, bytes] = {}
    sha_by_rel: dict[str, str] = {}
    if root.exists():
        for path in sorted(root.rglob("*.json")):
            if "views" in path.parts or not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            raw = path.read_bytes()
            digest = "sha256:" + hashlib.sha256(raw).hexdigest()
            entries.append((relative, digest))
            raw_by_rel[relative] = raw
            sha_by_rel[relative] = digest
    return _identity(entries), raw_by_rel, sha_by_rel


def _registry_identity(root: Path) -> str:
    reg_id, _, _ = _scan_pressure_inputs(root)
    return reg_id


def _parse_scanned_documents(
    raw_by_rel: dict[str, bytes],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]] | None:
    """Parse already-read JSON bytes into (records, observations, events) dicts."""
    records: dict[str, dict[str, Any]] = {}
    observations: dict[str, dict[str, Any]] = {}
    events: dict[str, dict[str, Any]] = {}
    try:
        for rel, raw in sorted(raw_by_rel.items()):
            parts = rel.split("/")
            if len(parts) != 2 or not parts[1].endswith(".json"):
                continue
            folder, filename = parts
            stem = filename[:-5]
            if folder == "records":
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    return None
                records[stem] = data
            elif folder == "observations":
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    return None
                observations[stem] = data
            elif folder == "events":
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    return None
                events[stem] = data
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return records, observations, events


def _partition_digests(
    records: dict[str, dict[str, Any]],
    observations: dict[str, dict[str, Any]],
    events: dict[str, dict[str, Any]],
    sha_by_rel: dict[str, str],
) -> dict[str, str]:
    """Compute exact dependency digest per pressure partition."""
    repos_sha = sha_by_rel.get("repositories.json", "")
    obs_shas_by_id: dict[str, list[tuple[str, str]]] = {}
    for stem, item in observations.items():
        pid = item.get("pressureId")
        if isinstance(pid, str):
            obs_shas_by_id.setdefault(pid, []).append(
                (stem, sha_by_rel.get(f"observations/{stem}.json", ""))
            )
    ev_shas_by_id: dict[str, list[tuple[str, str]]] = {}
    for stem, item in events.items():
        seen: set[str] = set()
        for field in ("pressureId", "sourcePressure", "targetPressure"):
            pid = item.get(field)
            if isinstance(pid, str) and pid not in seen:
                seen.add(pid)
                ev_shas_by_id.setdefault(pid, []).append(
                    (stem, sha_by_rel.get(f"events/{stem}.json", ""))
                )
    out: dict[str, str] = {}
    for pid in sorted(records):
        rec_sha = sha_by_rel.get(f"records/{pid}.json", "")
        material = [
            pid,
            rec_sha,
            repos_sha,
            sorted(obs_shas_by_id.get(pid, ())),
            sorted(ev_shas_by_id.get(pid, ())),
        ]
        out[pid] = _identity(material)
    return out


def _projection_cache_path(pressure_root: Path) -> Path:
    root_hash = hashlib.sha256(str(pressure_root.resolve()).encode("utf-8")).hexdigest()[:24]
    return _cache_root() / "family-pressure-projection-v1" / f"{root_hash}.json"


def _load_projection_cache(pressure_root: Path) -> dict[str, Any] | None:
    if os.environ.get("MNCS_COMMONS_DISABLE_PROJECTION_CACHE") == "1":
        return None
    path = _projection_cache_path(pressure_root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != _PROJECTION_CACHE_SCHEMA
        or data.get("pressure_root") != str(pressure_root.resolve())
        or not isinstance(data.get("registry_identity"), str)
        or not isinstance(data.get("kernel_identity"), str)
        or not isinstance(data.get("validation_valid"), bool)
        or not isinstance(data.get("expected_unresolved_language"), list)
        or not isinstance(data.get("compact_by_id"), dict)
        or not isinstance(data.get("partition_digests"), dict)
    ):
        return None
    return data


def _save_projection_cache(pressure_root: Path, payload: dict[str, Any]) -> None:
    if os.environ.get("MNCS_COMMONS_DISABLE_PROJECTION_CACHE") == "1":
        return
    path = _projection_cache_path(pressure_root)
    try:
        _atomic_cache_write(
            path,
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"),
        )
    except OSError:
        pass


def _compact_pressure(projection: Any, item: dict[str, Any]) -> dict[str, Any]:
    """Join a native row with its already-validated source projection."""
    data = projection.data
    return {
        "id": item["id"],
        "title": item["title"],
        "target": item["target"],
        "domain": item["domain"],
        "severity": item["severity"],
        "status": item["status"],
        "verificationState": item["verificationState"],
        "unresolved": item["unresolved"],
        "affectedRepositories": item.get("affectedRepositories", []),
        "requiredBehavior": data.get("requiredBehavior", data.get("required_behavior")),
        "valid": bool(item.get("valid")) and projection.valid,
    }


def _check_pressure_view_against_expected(
    pressure_root: Path,
    expected: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str, str | None, list[dict[str, Any]]]:
    """Always read and verify ``views/unresolved-language.json`` live against expected rows."""
    view_path = pressure_root / "views" / "unresolved-language.json"
    try:
        view = json.loads(view_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return (
            None,
            "unavailable",
            "generated unresolved-language pressure view is unavailable",
            [],
        )
    if (
        not isinstance(view, dict)
        or view.get("schema") != "commons.mncs.dev/family-pressure-view/v1"
        or view.get("view") != "unresolved-language"
        or view.get("generatedFrom") != "commons.mncs.dev/family-pressure/v1"
        or view.get("pressures") != expected
    ):
        return None, "stale", "generated unresolved-language pressure view is stale", expected
    return view, "current", None, expected


def _verified_pressure_view(
    registry: PressureRegistry,
    pressure_root: Path,
    projections: tuple[Any, ...],
) -> tuple[dict[str, Any] | None, str, str | None, list[dict[str, Any]]]:
    """Prove that the generated unresolved-language view matches the registry."""
    expected = registry.query(target="language", unresolved=True, _projections=projections)
    return _check_pressure_view_against_expected(pressure_root, expected)


def _resolve_pressure_state(
    pressure_root: Path,
    *,
    stats_out: dict[str, Any] | None = None,
) -> tuple[str, bool, list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Resolve (registry_identity, validation_valid, expected_unresolved, compact_by_id).

    Uses dependency-keyed per-pressure partition caching when safe:
    - Full hit: 0 partitions recomputed, 0 native kernel startup.
    - Partial hit: only partitions with changed content digests are folded natively.
    - Cold/kernel-changed miss: full canonical validation and native fold.
    """
    registry_identity, raw_by_rel, sha_by_rel = _scan_pressure_inputs(pressure_root)
    kernel_identity = pressure_kernel_stamp_identity()
    cached = _load_projection_cache(pressure_root)

    # 1. Exact full-registry hit (0 native folds, 0 kernel opens)
    if (
        cached is not None
        and kernel_identity is not None
        and cached["registry_identity"] == registry_identity
        and cached["kernel_identity"] == kernel_identity
    ):
        if stats_out is not None:
            stats_out.update(
                {
                    "mode": "full-cache-hit",
                    "total_partitions": len(cached["partition_digests"]),
                    "reused_partitions": len(cached["partition_digests"]),
                    "recomputed_partitions": 0,
                }
            )
        return (
            registry_identity,
            bool(cached["validation_valid"]),
            list(cached["expected_unresolved_language"]),
            dict(cached["compact_by_id"]),
        )

    registry = PressureRegistry(pressure_root)
    parsed_docs = _parse_scanned_documents(raw_by_rel)
    pressure_projections = registry.projections(_documents=parsed_docs)
    pressure_validation = registry.validate(
        _projections=pressure_projections, _documents=parsed_docs
    )

    if not pressure_validation.valid:
        if kernel_identity is not None:
            _save_projection_cache(
                pressure_root,
                {
                    "schema_version": _PROJECTION_CACHE_SCHEMA,
                    "pressure_root": str(pressure_root.resolve()),
                    "registry_identity": registry_identity,
                    "kernel_identity": kernel_identity,
                    "validation_valid": False,
                    "expected_unresolved_language": [],
                    "compact_by_id": {},
                    "partition_digests": {},
                },
            )
        if stats_out is not None:
            stats_out.update(
                {
                    "mode": "invalid-registry",
                    "total_partitions": len(pressure_projections),
                    "reused_partitions": 0,
                    "recomputed_partitions": len(pressure_projections),
                }
            )
        return registry_identity, False, [], {}

    current_part_digests = (
        _partition_digests(parsed_docs[0], parsed_docs[1], parsed_docs[2], sha_by_rel)
        if parsed_docs is not None
        else {}
    )
    source_by_id = {item.id: item for item in pressure_projections}

    # 2. Selective per-partition incremental recomputation when kernel is unchanged
    if (
        cached is not None
        and kernel_identity is not None
        and cached["kernel_identity"] == kernel_identity
        and cached["validation_valid"] is True
        and current_part_digests
    ):
        cached_digests: dict[str, str] = cached["partition_digests"]
        dirty_ids = sorted(
            pid
            for pid, dig in current_part_digests.items()
            if cached_digests.get(pid) != dig
        )
        removed_ids = set(cached_digests) - set(current_part_digests)
        if len(dirty_ids) < len(current_part_digests):
            cached_unresolved_by_id = {
                row["id"]: row
                for row in cached["expected_unresolved_language"]
                if isinstance(row, dict)
                and isinstance(row.get("id"), str)
                and row["id"] in current_part_digests
                and row["id"] not in dirty_ids
                and row["id"] not in removed_ids
            }
            compact_by_id = {
                pid: row
                for pid, row in cached["compact_by_id"].items()
                if pid in current_part_digests and pid not in dirty_ids and pid not in removed_ids
            }
            if dirty_ids:
                dirty_projections = tuple(source_by_id[pid] for pid in dirty_ids if pid in source_by_id)
                dirty_unresolved = registry.query(
                    target="language", unresolved=True, _projections=dirty_projections
                )
                for item in dirty_unresolved:
                    pid = item["id"]
                    cached_unresolved_by_id[pid] = item
                    compact_by_id[pid] = _compact_pressure(source_by_id[pid], item)
            expected_unresolved = [
                cached_unresolved_by_id[pid] for pid in sorted(cached_unresolved_by_id)
            ]
            _save_projection_cache(
                pressure_root,
                {
                    "schema_version": _PROJECTION_CACHE_SCHEMA,
                    "pressure_root": str(pressure_root.resolve()),
                    "registry_identity": registry_identity,
                    "kernel_identity": kernel_identity,
                    "validation_valid": True,
                    "expected_unresolved_language": expected_unresolved,
                    "compact_by_id": compact_by_id,
                    "partition_digests": current_part_digests,
                },
            )
            if stats_out is not None:
                stats_out.update(
                    {
                        "mode": "incremental-partition-recompute",
                        "total_partitions": len(current_part_digests),
                        "reused_partitions": len(current_part_digests) - len(dirty_ids),
                        "recomputed_partitions": len(dirty_ids),
                        "removed_partitions": len(removed_ids),
                    }
                )
            return registry_identity, True, expected_unresolved, compact_by_id

    # 3. Full canonical native fold
    expected_unresolved = registry.query(
        target="language", unresolved=True, _projections=pressure_projections
    )
    compact_by_id = {
        item["id"]: _compact_pressure(source_by_id[item["id"]], item)
        for item in expected_unresolved
    }
    if kernel_identity is not None and current_part_digests:
        _save_projection_cache(
            pressure_root,
            {
                "schema_version": _PROJECTION_CACHE_SCHEMA,
                "pressure_root": str(pressure_root.resolve()),
                "registry_identity": registry_identity,
                "kernel_identity": kernel_identity,
                "validation_valid": True,
                "expected_unresolved_language": expected_unresolved,
                "compact_by_id": compact_by_id,
                "partition_digests": current_part_digests,
            },
        )
    if stats_out is not None:
        stats_out.update(
            {
                "mode": "full-recompute",
                "total_partitions": len(current_part_digests) or len(pressure_projections),
                "reused_partitions": 0,
                "recomputed_partitions": len(current_part_digests) or len(pressure_projections),
            }
        )
    return registry_identity, True, expected_unresolved, compact_by_id


def build_family_agent_projection(
    root: str | Path,
    repository: str,
    *,
    since_architecture: str | None = None,
    max_items: int = 32,
    _stats_out: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return one bounded, freshly validated family read projection."""

    if not repository:
        raise ValueError("repository is required")
    if max_items < 1 or max_items > 64:
        raise ValueError("max_items must be between 1 and 64")
    root_path = Path(root).resolve()
    model = load_architecture_model(root_path)
    architecture_validation = validate_architecture_model(model, workspace_root=root_path)
    architecture_query_result = (
        architecture_query(model, "changes", since_architecture)
        if since_architecture is not None
        else architecture_query(model, "repository", repository)
    )
    if since_architecture is None:
        architecture_query_result["repository"] = repository
    scoped_architecture = architecture_query(model, "repository", repository)
    architecture_query_result["scoped_capabilities"] = scoped_architecture.get("capabilities", [])

    pressure_root = root_path / "pressures"
    pressure_registry_identity, pressure_valid, expected_unresolved, compact_by_id = (
        _resolve_pressure_state(pressure_root, stats_out=_stats_out)
    )
    pressure_rows: list[dict[str, Any]] = []
    pressure_limitations: list[str] = []
    pressure_freshness = "invalid"
    pressure_view: dict[str, Any] | None = None
    if pressure_valid:
        pressure_view, pressure_freshness, view_limitation, unresolved_rows = (
            _check_pressure_view_against_expected(pressure_root, expected_unresolved)
        )
        if view_limitation is not None:
            pressure_limitations.append(view_limitation)
        pressure_rows = [
            compact_by_id[item["id"]]
            for item in unresolved_rows
            if repository in item.get("affectedRepositories", []) and item["id"] in compact_by_id
        ]
        if len(pressure_rows) > max_items:
            pressure_rows = pressure_rows[:max_items]
            pressure_freshness = "truncated"
            pressure_limitations.append("pressure projection truncated at max_items")
    else:
        pressure_limitations.append("Commons pressure registry validation failed")

    architecture_projection = architecture_query_result.get("projection", {})
    architecture_limitations = list(architecture_projection.get("limitations", []))
    if len(architecture_query_result.get("capabilities", [])) > max_items:
        architecture_query_result["capabilities"] = architecture_query_result[
            "capabilities"
        ][:max_items]
        architecture_limitations.append("architecture projection truncated at max_items")
    architecture_validation_identity = _identity(architecture_validation)
    limitations = architecture_limitations + pressure_limitations
    validated = bool(architecture_validation.get("valid")) and pressure_valid
    architecture_freshness = "current" if not architecture_limitations else "truncated"
    if not validated:
        state = "invalid"
    elif architecture_freshness == "truncated" or pressure_freshness == "truncated":
        state = "truncated"
    elif pressure_freshness == "stale":
        state = "stale"
    elif pressure_freshness == "unavailable":
        state = "unavailable"
    else:
        state = "current"
    payload: dict[str, Any] = {
        "schema_version": SCHEMA,
        "status": "verified" if validated else "invalid",
        "freshness": state,
        "repository": repository,
        "architecture": {
            "schema_identity": model.get("schema_identity", model.get("schema_version")),
            "content_identity": model.get("content_identity"),
            "validation_identity": architecture_validation_identity,
            "validation_state": "verified" if architecture_validation.get("valid") else "invalid",
            "freshness": architecture_freshness,
            "query": architecture_query_result,
        },
        "pressures": {
            "registry_identity": pressure_registry_identity,
            "view_identity": _identity(pressure_view) if pressure_view is not None else None,
            "validation_state": "verified" if pressure_valid else "invalid",
            "freshness": pressure_freshness,
            "rows": pressure_rows,
        },
        "limitations": limitations,
    }
    payload["projection_identity"] = _identity(payload)
    return payload


def projection_json(root: str | Path, repository: str, **kwargs: Any) -> str:
    return json.dumps(
        build_family_agent_projection(root, repository, **kwargs),
        ensure_ascii=False,
        sort_keys=True,
        indent=2,
    )
