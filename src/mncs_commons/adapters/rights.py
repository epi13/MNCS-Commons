"""Rights & Provenance adapters: retain findings without inventing policy.

These adapters project mncs-rights-provenance artifacts (v0.2 evidence, Forge v0.3 license
records, validator reports) into inert Commons records so institutional
reasoning about rights/provenance can be retained, related, and superseded
using the standard family-record machinery.

Boundary preserved: a Commons record about a rights finding is *memory*, not
current policy. Superseded or historical findings must not be reinterpreted as
active release decisions; use ``RelationType.SUPERSEDES`` and lifecycle states.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from ..models import Diagnostic
from ._common import observation_from_external
from .contracts import AdapterResult

RIGHTS_EVIDENCE_SCHEMA_VERSIONS = frozenset({"0.2.0", "0.3.0"})
SUPPORTED_EVIDENCE_SCHEMA_VERSIONS = RIGHTS_EVIDENCE_SCHEMA_VERSIONS
RIGHTS_VALIDATOR_OUTCOMES = frozenset(
    {"pass", "pass-with-findings", "review-required", "blocked", "invalid"}
)


def _is_forge_license_evidence(record: Mapping[str, Any]) -> bool:
    producer = record.get("producer")
    if isinstance(producer, Mapping):
        if (
            producer.get("producer") == "mncs-forge"
            or producer.get("recordKind") == "LicenseEvidence"
        ):
            return True
    return record.get("kind") == "forge-analysis"


def _forge_digest(value: object) -> str:
    """Forge local JSON identity; never reinterpret it as an RP manifest ID."""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                     separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _forge_license_matches(record: Mapping[str, Any], subject: str) -> bool:
    # Validate the projection inputs and both producer identities. This
    # establishes internal consistency only, never issuer authentication.
    try:
        identity = {k: record[k] for k in ("schema_version", "subject", "scan_inputs")}
        key = "mncs-forge://license-evidence/" + _forge_digest(identity)[:32]
        payload = {k: v for k, v in record.items() if k != "content_digest"}
        return (
            record["kind"] == "forge-analysis" and record["evidence_id"] == key
            and record["producer"] == {"producer": "mncs-forge", "recordKind": "LicenseEvidence",
                                       "schemaVersion": "0.3.0", "stableId": key}
            and isinstance(record["subject"]["artifact_refs"], list)
            and any(isinstance(ref, dict) and ref.get("id") == subject
                    and ref.get("role") == "subject" for ref in record["subject"]["artifact_refs"])
            and isinstance(record["context"]["timestamp"], str)
            and all(isinstance(record[k], list) and all(isinstance(v, dict) for v in record[k])
                    for k in ("scan_inputs", "observations", "claims"))
            and bool(record["scan_inputs"]) and bool(record["claims"])
            and isinstance(record["limitations"], list)
            and record["content_digest"] == "sha256:" + _forge_digest(payload)
        )
    except (KeyError, TypeError, ValueError, RecursionError):
        return False


def from_rights_evidence_record(
    record: Mapping[str, Any],
    *,
    subject_identity: str,
    created_at: str | None = None,
    scope_context: Mapping[str, Any] | None = None,
    artifact_id: str | None = None,
) -> AdapterResult:
    """Project an mncs-rights-provenance evidence record into an Observation.

    The observation retains the producer and claim kinds. The original record
    stays with its producer. No confidence is upgraded: a claim with
    ``insufficient-evidence`` stays unknown in Commons terms.
    """

    diagnostics: list[Diagnostic] = []
    schema_version = str(record.get("schema_version") or "")
    if schema_version not in RIGHTS_EVIDENCE_SCHEMA_VERSIONS:
        diagnostics.append(
            Diagnostic(
                "UNKNOWN_RIGHTS_SCHEMA_VERSION",
                "schema_version",
                f"unsupported rights evidence schema_version {schema_version!r}; refusing to guess",
            )
        )
        return AdapterResult(
            None,
            tuple(diagnostics),
            schema_version or None,
            recognized=True,
            unresolved_fields=("schema_version",),
        )

    is_forge_license = _is_forge_license_evidence(record)
    if is_forge_license and schema_version == "0.3.0":
        if not _forge_license_matches(record, subject_identity):
            return AdapterResult(
                None,
                (
                    Diagnostic(
                        "INVALID_FORGE_LICENSE_EVIDENCE",
                        "evidence_id",
                        "expected internally consistent Forge license evidence 0.3.0",
                    ),
                ),
                schema_version,
                recognized=True,
                unresolved_fields=("evidence_id",),
            )
    else:
        producer_meta = record.get("producer")
        if isinstance(producer_meta, Mapping):
            declared_producer_version = producer_meta.get("schemaVersion")
            if (
                declared_producer_version is not None
                and str(declared_producer_version) != schema_version
            ):
                return AdapterResult(
                    None,
                    (
                        Diagnostic(
                            "RIGHTS_SCHEMA_VERSION_MISMATCH",
                            "producer.schemaVersion",
                            (
                                f"record schema_version {schema_version!r} disagrees with "
                                f"producer.schemaVersion {declared_producer_version!r}"
                            ),
                        ),
                    ),
                    schema_version,
                    recognized=True,
                    unresolved_fields=("schema_version", "producer.schemaVersion"),
                )

    evidence_id = record.get("evidence_id")
    if not isinstance(evidence_id, str) or not evidence_id:
        diagnostics.append(
            Diagnostic(
                "MISSING_SOURCE_IDENTITY",
                "evidence_id",
                "rights evidence record has no evidence_id",
            )
        )
        return AdapterResult(
            None,
            tuple(diagnostics),
            schema_version,
            recognized=True,
            unresolved_fields=("evidence_id",),
        )

    kind = str(record.get("kind", "other"))
    claims = record.get("claims")
    claim_kinds = sorted(
        {
            str(claim.get("claim_type", "other"))
            for claim in (claims if isinstance(claims, list) else [])
            if isinstance(claim, Mapping)
        }
    )
    insufficient = sum(
        1
        for claim in (claims if isinstance(claims, list) else [])
        if isinstance(claim, Mapping) and claim.get("confidence") == "insufficient-evidence"
    )
    summary = (
        f"Rights & provenance evidence ({kind}) from "
        f"{record.get('producer', {}).get('producer', 'unknown-producer')}: "
        f"claim kinds {claim_kinds or ['none']}"
        + (f"; {insufficient} claim(s) explicitly lack sufficient evidence" if insufficient else "")
    )

    details = {
        "outcome": "UNKNOWN",
        "claimVerificationStatus": "UNKNOWN",
        "conformanceStatus": "UNKNOWN",
        "protectedCustodyStatus": "UNKNOWN",
        "rightsEvidenceId": evidence_id,
        "rightsClaimKinds": claim_kinds,
        "rightsInsufficientEvidenceClaims": insufficient,
        "rightsSchemaNegotiation": {
            "schemaVersion": schema_version,
            "profile": "forge-license-0.3" if (is_forge_license and schema_version == "0.3.0") else f"rights-evidence-{schema_version}",
            "supportedVersions": sorted(RIGHTS_EVIDENCE_SCHEMA_VERSIONS),
        },
    }
    if is_forge_license and schema_version == "0.3.0":
        details["forgeContentDigest"] = record["content_digest"]
        details["forgeDigestProfile"] = "forge-local-json"
    elif isinstance(record.get("content_digest"), str) and record["content_digest"]:
        details["rightsContentDigest"] = record["content_digest"]
    if isinstance(record.get("limitations"), list):
        details["rightsLimitations"] = [str(item) for item in record["limitations"]]

    return observation_from_external(
        producer_type=str(record.get("producer", {}).get("producer", "mncs-rights-provenance")),
        producer_id=str(record.get("producer", {}).get("producer", "mncs-rights-provenance")),
        source_identity=evidence_id,
        subject_type="artifact",
        subject_identity=subject_identity,
        summary=summary,
        evidence_ids=[artifact_id] if artifact_id else [],
        scope_context=dict(scope_context or {}),
        created_at=created_at or record.get("context", {}).get("timestamp"),
        source_version=schema_version,
        details=details,
        unresolved_fields=(["rights_confidence"] if insufficient else []),
    )


def rights_finding_summary(report: Mapping[str, Any]) -> dict[str, Any]:
    """Extract the bounded summary of a validator rights report for retention.

    Accepts an mncs-validator-rs / mncs-rp validation report. The outcome is
    retained as recorded at evaluation time; later evaluations supersede via
    relations, never by mutation.
    """

    outcome = str(report.get("outcome", ""))
    return {
        "outcome": outcome if outcome in RIGHTS_VALIDATOR_OUTCOMES else "invalid",
        "findings": [str(item) for item in report.get("findings") or ()],
        "manifestIdentity": report.get("manifest_identity_expected"),
        "legalConclusion": "NOT_MADE",
        "note": report.get("note") or "Historical evaluation result; not current policy by itself.",
    }


PARTICIPANT_ASSERTION_VERSIONS = frozenset({"mncs.rights.participant-assertion/v0.1"})


def independence_from_participant_assertion(
    assertion: Mapping[str, Any], *, mesh_native: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Build a Replication ``independence`` object around a rights assertion.

    Rights & Provenance owns the participant/producer identity material;
    Commons preserves it verbatim under ``rightsAssertion`` so replication
    correlation can inspect shared dimensions mechanically.  Mesh-native
    independence dimensions (model family, harness, machine, provider,
    artifact ancestry) may be supplied by the caller and are kept separate:
    Commons never invents them from rights data and never reduces either
    side to an independence score.
    """

    if not isinstance(assertion, Mapping):
        raise ValueError("participant assertion must be an object")
    version = assertion.get("assertionVersion")
    if version not in PARTICIPANT_ASSERTION_VERSIONS:
        raise ValueError(f"unsupported participant assertion {version!r}; refusing to guess")
    producer = assertion.get("producer")
    independence: dict[str, Any] = {
        "rightsAssertion": {
            "assertionVersion": version,
            "evidenceId": assertion.get("evidenceId"),
            "bindingOk": bool(assertion.get("bindingOk", False)),
            "producerId": producer.get("id") if isinstance(producer, Mapping) else None,
            "claimKinds": list(assertion.get("claimKinds", []))
            if isinstance(assertion.get("claimKinds"), list)
            else [],
        }
    }
    if isinstance(mesh_native, Mapping):
        for key in (
            "modelFamily",
            "promptSource",
            "harness",
            "compiler",
            "machine",
            "provider",
            "artifactAncestry",
        ):
            if mesh_native.get(key) is not None:
                independence[key] = mesh_native[key]
    return independence


__all__ = [
    "PARTICIPANT_ASSERTION_VERSIONS",
    "RIGHTS_EVIDENCE_SCHEMA_VERSIONS",
    "SUPPORTED_EVIDENCE_SCHEMA_VERSIONS",
    "from_rights_evidence_record",
    "independence_from_participant_assertion",
    "rights_finding_summary",
]
