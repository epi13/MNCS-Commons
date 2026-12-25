"""Phase IV-B regression tests for dependency-keyed incremental family projections."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from mncs_commons.family_projection import build_family_agent_projection
from mncs_commons.pressure import PressureRegistry


def _seed_workspace(tmp_path: Path) -> Path:
    root = tmp_path / "commons"
    (root / "family").mkdir(parents=True)
    repo_root = Path(__file__).resolve().parents[1]
    shutil.copy2(repo_root / "family" / "architecture-model-v1.json", root / "family" / "architecture-model-v1.json")
    delta_src = repo_root / "family" / "architecture-delta-history-v1.json"
    if delta_src.is_file():
        shutil.copy2(delta_src, root / "family" / "architecture-delta-history-v1.json")
    pressures = root / "pressures"
    registry = PressureRegistry(pressures)
    registry.init()
    for idx in range(4):
        registry.add(
            {
                "title": f"Synthetic pressure {idx}",
                "target": "language",
                "domain": f"test.domain.{idx}",
                "capability": f"cap-{idx}",
                "severity": "major",
                "discoveredBy": "mncs-rights-provenance",
                "discoveredAt": f"2026-12-24T0{idx}:00:00Z",
                "languageProfile": "0.19",
                "summary": f"Summary {idx}",
                "requiredBehavior": f"Behavior {idx}",
                "reproducer": {"signature": f"test:inc:{idx}", "text": f"repro {idx}"},
                "affectedRepositories": ["mncs-rights-provenance", "mncs-language"],
            }
        )
    registry.generate_views()
    return root


def test_incremental_partition_hit_localized_mutation_and_stale_view(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("MNCS_PRESSURE_KERNEL_CACHE_DIR", str(tmp_path / "cache"))
    root = _seed_workspace(tmp_path)

    # 1. Cold full build
    stats_cold: dict = {}
    cold = build_family_agent_projection(root, "mncs-rights-provenance", max_items=16, _stats_out=stats_cold)
    assert stats_cold["mode"] == "full-recompute"
    assert stats_cold["recomputed_partitions"] == 4
    assert cold["freshness"] == "current"

    # 2. Warm full hit (0 recomputed)
    stats_warm: dict = {}
    warm = build_family_agent_projection(root, "mncs-rights-provenance", max_items=16, _stats_out=stats_warm)
    assert stats_warm["mode"] == "full-cache-hit"
    assert stats_warm["reused_partitions"] == 4
    assert stats_warm["recomputed_partitions"] == 0
    assert warm == cold

    # 3. Tampered view must STILL fail closed on warm hit
    view_path = root / "pressures" / "views" / "unresolved-language.json"
    orig_view = view_path.read_text(encoding="utf-8")
    tampered = json.loads(orig_view)
    tampered["pressures"][0]["title"] = "tampered-title"
    view_path.write_text(json.dumps(tampered), encoding="utf-8")
    stale = build_family_agent_projection(root, "mncs-rights-provenance", max_items=16)
    assert stale["freshness"] == "stale"
    assert stale["pressures"]["freshness"] == "stale"
    view_path.write_text(orig_view, encoding="utf-8")

    # 4. Localized 1-pressure addition -> recomputes ONLY 1 of 5 partitions
    registry = PressureRegistry(root / "pressures")
    added = registry.add(
        {
            "title": "Localized addition",
            "target": "language",
            "domain": "test.domain.new",
            "capability": "cap-new",
            "severity": "major",
            "discoveredBy": "mncs-rights-provenance",
            "discoveredAt": "2026-12-24T05:00:00Z",
            "languageProfile": "0.19",
            "summary": "Added one partition",
            "requiredBehavior": "Incremental recompute",
            "reproducer": {"signature": "test:inc:new", "text": "repro new"},
            "affectedRepositories": ["mncs-rights-provenance", "mncs-language"],
        }
    )
    registry.generate_views()
    stats_inc: dict = {}
    inc = build_family_agent_projection(root, "mncs-rights-provenance", max_items=16, _stats_out=stats_inc)
    assert stats_inc["mode"] == "incremental-partition-recompute"
    assert stats_inc["total_partitions"] == 5
    assert stats_inc["reused_partitions"] == 4
    assert stats_inc["recomputed_partitions"] == 1
    assert any(r["id"] == added["id"] for r in inc["pressures"]["rows"])

    # 5. Differential equality against uncached full canonical reconstruction
    monkeypatch.setenv("MNCS_COMMONS_DISABLE_PROJECTION_CACHE", "1")
    uncached = build_family_agent_projection(root, "mncs-rights-provenance", max_items=16)
    assert inc == uncached
