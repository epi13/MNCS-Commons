"""Rights & Provenance adapter tests."""

from __future__ import annotations

from mncs_commons.adapters.rights import (
    from_rights_evidence_record,
    rights_finding_summary,
)


def evidence_record() -> dict:
    return {
        "schema_version": "0.2.0",
        "evidence_id": "mncs-fabric://execution/rec-1/rights-evidence",
        "kind": "fabric-execution",
        "producer": {
            "producer": "mncs-fabric",
            "recordKind": "RightsProvenanceEvidence",
            "schemaVersion": "0.2.0",
            "stableId": "mncs-fabric://execution/rec-1/rights-evidence",
        },
        "subject": {"artifact_refs": [{"id": "artifact-9", "role": "output"}]},
        "claims": [
            {
                "claim_type": "unknown-license-state",
                "statement": "No license metadata observed for dependency X.",
                "confidence": "insufficient-evidence",
            }
        ],
        "context": {"timestamp": "2026-08-24T10:00:00Z"},
        "limitations": ["Fabric does not determine licensing."],
        "content_digest": "sha256:" + "0" * 64,
    }


def test_evidence_record_projects_to_inert_observation() -> None:
    result = from_rights_evidence_record(
        evidence_record(),
        subject_identity="artifact-9",
        created_at="2026-08-24T10:00:01Z",
    )
    record = result.record
    assert record is not None
    assert "lack sufficient evidence" in str(record["statement"]["summary"])
    details = record["details"]
    assert details["rightsEvidenceId"] == "mncs-fabric://execution/rec-1/rights-evidence"
    assert details["outcome"] == "UNKNOWN"
    assert details["rightsClaimKinds"] == ["unknown-license-state"]


def test_unsupported_schema_version_refuses_to_guess() -> None:
    record = dict(evidence_record())
    record["schema_version"] = "9.9"
    result = from_rights_evidence_record(record, subject_identity="artifact-9")
    assert result.record is None
    assert any(d.code == "UNKNOWN_RIGHTS_SCHEMA_VERSION" for d in result.diagnostics)
    assert "schema_version" in result.unresolved_fields


def test_insufficient_confidence_stays_unknown() -> None:
    result = from_rights_evidence_record(
        evidence_record(), subject_identity="artifact-9", created_at="2026-08-24T10:00:01Z"
    )
    record = result.record
    assert record is not None
    details = record["details"]
    assert details["rightsInsufficientEvidenceClaims"] == 1
    assert details["claimVerificationStatus"] == "UNKNOWN"
    # The producer type reflects the source system, and confidence stays unreported.
    assert record["confidence"]["level"] == "unreported"


def test_validator_report_summary_is_bounded_and_historical() -> None:
    summary = rights_finding_summary(
        {
            "outcome": "review-required",
            "findings": ["copyright status remains unresolved"],
            "manifest_identity_expected": "ab" * 32,
            "legal_conclusion": "NOT_MADE",
        }
    )
    assert summary["outcome"] == "review-required"
    assert summary["manifestIdentity"] == "ab" * 32
    assert "not current policy by itself" in summary["note"]

    bogus = rights_finding_summary({"outcome": "definitely-fine"})
    assert bogus["outcome"] == "invalid"


def test_forge_license_source_binding_and_tamper():
    import json
    from pathlib import Path
    fixture = Path(__file__).parent / "fixtures/forge-license-phase-iid.json"
    evidence = json.loads(fixture.read_text())
    def project():
        return from_rights_evidence_record(evidence, subject_identity="project:fixture")
    result = project()
    assert result.record["details"]["forgeContentDigest"] == evidence["content_digest"]
    assert result.record["details"]["outcome"] == "UNKNOWN"
    assert result.record["details"]["claimVerificationStatus"] == "UNKNOWN"
    evidence["claims"][0]["statement"] = "altered"
    assert project().record is None
    evidence = json.loads(fixture.read_text())
    evidence["producer"]["stableId"] = "another"
    assert project().record is None
    evidence = dict(evidence_record(), schema_version="0.3.0")
    assert project().record is None


def test_forge_license_requires_the_bound_subject():
    import json
    from pathlib import Path
    fixture = Path(__file__).parent / "fixtures/forge-license-phase-iid.json"
    record = json.loads(fixture.read_text())
    assert from_rights_evidence_record(record, subject_identity="project:other").record is None


def test_negotiated_non_forge_0_3_0_evidence_accepted() -> None:
    record = evidence_record()
    record["schema_version"] = "0.3.0"
    record["producer"] = dict(record["producer"], schemaVersion="0.3.0")
    result = from_rights_evidence_record(
        record,
        subject_identity="artifact-9",
        created_at="2026-08-24T10:00:01Z",
    )
    assert result.record is not None
    details = result.record["details"]
    assert details["rightsEvidenceId"] == record["evidence_id"]
    assert details["rightsSchemaNegotiation"]["schemaVersion"] == "0.3.0"
    assert details["rightsSchemaNegotiation"]["profile"] == "rights-evidence-0.3.0"
    assert details["rightsContentDigest"] == record["content_digest"]
    assert details["outcome"] == "UNKNOWN"


def test_mismatched_producer_and_record_schema_version_rejected() -> None:
    record = dict(evidence_record(), schema_version="0.3.0")
    # producer.schemaVersion is still "0.2.0"
    result = from_rights_evidence_record(record, subject_identity="artifact-9")
    assert result.record is None
    assert any(d.code == "RIGHTS_SCHEMA_VERSION_MISMATCH" for d in result.diagnostics)
