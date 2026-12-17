"""Bounded family semantic-edge overlay.

The overlay is topology, not compiler truth.  Producers publish an exported
contract identity and consumers publish the semantic identity they bind.  A
planner may use it to select actual consumers without scanning every family
repository; an incomplete overlay is an explicit escalation condition.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence

GRAPH_SCHEMA = "commons.mncs.dev/family-semantic-edges/v1"
DECLARATION_SCHEMA = "commons.mncs.semantic-contract-declarations/v1"
VERIFICATION_MANIFEST_SCHEMA = "commons.mncs.family-verification-checks/v1"
PROVIDER_METADATA_SCHEMA = "commons.mncs.generated-provider-metadata/v1"
PROVIDER_AUTHORITY_KINDS = frozenset(
    {"language-owned-abi", "language-owned-export-manifest", "native-mncs-semantic-provider"}
)
VERIFICATION_RUNNERS = frozenset({"declaration", "mncs-test"})
MAX_CHECK_TEST_IDENTITIES = 256
MAX_CHECK_SELECTOR_LENGTH = 4096
MAX_CHECK_TEST_IDENTITY_LENGTH = 512
UNAVAILABLE_REGISTRY_IDENTITY = hashlib.sha256(b"mncs-family-registry-unavailable/v1").hexdigest()


class FamilyGraphError(ValueError):
    pass


def repository_contracts(checkout: Path) -> tuple[set[str], set[str]]:
    """Read declared architectural edges, separately from semantic facts.

    Bare manifest exports are qualified by the manifest's repository identity,
    never by a checkout directory name. Native semantic declarations retain
    their exact contract identity. No aliases or source-derived edges are
    admitted as authority by this reader.
    """
    manifest = json.loads((checkout / ".mncs/project.json").read_text())
    repository = manifest["repository"]
    contracts = manifest.get("contracts", {})
    provided = set()
    consumed = set()
    for item in contracts.get("provides", []):
        name = item["contract"] if isinstance(item, Mapping) else item
        if isinstance(name, str) and name:
            provided.add(name if "." in name or "/" in name else f"{repository}.{name}")
    for item in contracts.get("consumes", []):
        name = item["contract"] if isinstance(item, Mapping) else item
        if isinstance(name, str) and name:
            consumed.add(name)
    semantic = checkout / "family-semantic-contracts-v1.json"
    if semantic.is_file():
        declaration = validate_declaration(json.loads(semantic.read_text()))
        provided.update(item["contract_identity"] for item in declaration["provides"])
        consumed.update(item["contract_identity"] for item in declaration["consumes"])
    return provided, consumed


def audit_stdlib_dependencies(checkouts: Mapping[str, Path], stdlib: Path) -> dict[str, Any]:
    """Observe provider-indexed imports and report missing declared edges.

    This is an explicit validation scan, never a runtime coordination scan.
    Only MNCS sources named by active provides evidence are inspected; tests
    and examples are excluded. Source observations propose edges, they never
    change a manifest or authorize repair. The stdlib module index is verified
    against its exact source bytes before it can ground an observation.
    """
    manifest = json.loads((stdlib / "stdlib-manifest.json").read_text())
    provider = json.loads((stdlib / ".mncs/project.json").read_text())["repository"]
    provided, _ = repository_contracts(stdlib)
    contract = f"{provider}.stdlib-source"
    if contract not in provided:
        raise FamilyGraphError("stdlib source contract is undeclared")
    modules = set()
    library = (stdlib / manifest["library_path"]).resolve()
    if not library.is_relative_to(stdlib.resolve()):
        raise FamilyGraphError("stdlib index library escapes provider")
    for item in manifest["modules"]:
        path = (library / item["path"]).resolve()
        if not path.is_relative_to(library) or not path.is_file():
            raise FamilyGraphError("stdlib index module path is unavailable or unconfined")
        if hashlib.sha256(path.read_bytes()).hexdigest() != item["content_sha256"]:
            raise FamilyGraphError(f"stdlib index stale for {item['name']}")
        modules.add(item["name"])
    observations = []
    missing = []
    for name, checkout in sorted(checkouts.items()):
        metadata = json.loads((checkout / ".mncs/project.json").read_text())
        _, consumed = repository_contracts(checkout)
        paths = set()
        for entry in metadata.get("contracts", {}).get("provides", []):
            for relative in entry.get("fingerprint_sources", []):
                path = (checkout / relative).resolve()
                if not path.is_relative_to(checkout.resolve()):
                    raise FamilyGraphError(f"unconfined contract evidence in {name}")
                candidates = path.rglob("*.mncs") if path.is_dir() else [path]
                for candidate in candidates:
                    if not candidate.resolve().is_relative_to(checkout.resolve()):
                        raise FamilyGraphError(f"unconfined native evidence in {name}")
                    rel = candidate.relative_to(checkout.resolve())
                    if (
                        candidate.suffix == ".mncs"
                        and candidate.is_file()
                        and not any(part in ("tests", "examples", "fixtures") for part in rel.parts)
                    ):
                        paths.add(candidate)
        evidence = []
        for path in sorted(paths):
            source = re.sub(r"/\*.*?\*/|//[^\n]*", "", path.read_text(), flags=re.S)
            for module in re.findall(r"\buse\s+([A-Za-z_][A-Za-z_0-9.]*)\b", source):
                if module in modules:
                    evidence.append(
                        {"source": str(path.relative_to(checkout.resolve())), "module": module}
                    )
        if evidence and checkout.resolve() != stdlib.resolve():
            observation = {
                "consumer": metadata["repository"],
                "checkout": name,
                "contract": contract,
                "evidence": evidence,
                "declared": contract in consumed,
            }
            observations.append(observation)
            if not observation["declared"]:
                missing.append(observation)
    return {
        "schema_version": "commons.mncs.family-dependency-audit/1",
        "provider": provider,
        "observed": observations,
        "missing_consumes": missing,
    }


def validate_generated_provider_metadata(
    value: Any,
    *,
    repository_id: str,
    declaration: Mapping[str, Any],
    checkout: Path | None = None,
) -> dict[str, Any]:
    """Validate generated provider facts against the reviewable declaration.

    Provider facts are allowed to be generated from an authoritative ABI or
    export manifest, but the graph never accepts an unchecked replacement for
    the repository declaration.  A mismatch is a stale-generation failure;
    consumer intent remains explicit in the declaration.
    """

    if not isinstance(value, Mapping) or value.get("schema_version") != PROVIDER_METADATA_SCHEMA:
        raise FamilyGraphError(f"generated provider metadata must be {PROVIDER_METADATA_SCHEMA}")
    if value.get("repository_id") != repository_id:
        raise FamilyGraphError(
            "generated provider metadata repository_id does not match its checkout"
        )
    authority = value.get("authority")
    if not isinstance(authority, Mapping):
        raise FamilyGraphError("generated provider metadata authority must be an object")
    for field in (
        "kind",
        "module_identity",
        "interface_identity",
        "generator_version",
        "binding_content_identity",
        "provider_fact_identity",
    ):
        if not isinstance(authority.get(field), str) or not authority[field]:
            raise FamilyGraphError(
                f"generated provider metadata authority.{field} must be non-empty"
            )
    if authority["kind"] not in PROVIDER_AUTHORITY_KINDS:
        raise FamilyGraphError(
            f"generated provider metadata authority.kind is unknown: {authority['kind']}"
        )
    typed_call_schema_version = authority.get("typed_call_schema_version")
    if typed_call_schema_version is not None and typed_call_schema_version != "mncs.typed-call/1":
        raise FamilyGraphError(
            "generated provider metadata authority.typed_call_schema_version is unsupported"
        )
    evidence_digests = authority.get("evidence_digests")
    if evidence_digests is not None:
        if not isinstance(evidence_digests, Mapping):
            raise FamilyGraphError(
                "generated provider metadata authority.evidence_digests must be an object"
            )
        for evidence, identity in evidence_digests.items():
            if (
                not isinstance(evidence, str)
                or not evidence
                or Path(evidence).is_absolute()
                or ".." in Path(evidence).parts
                or not isinstance(identity, str)
                or len(identity) != 64
                or any(character not in "0123456789abcdef" for character in identity)
            ):
                raise FamilyGraphError(
                    "generated provider metadata authority.evidence_digests contains "
                    "an invalid identity"
                )
    for field in ("interface_identity", "binding_content_identity"):
        identity = authority[field]
        if len(identity) != 64 or any(
            character not in "0123456789abcdef" for character in identity
        ):
            raise FamilyGraphError(
                f"generated provider metadata authority.{field} must be a lowercase digest"
            )
    providers = value.get("providers")
    if not isinstance(providers, list):
        raise FamilyGraphError("generated provider metadata providers must be an array")
    normalized: list[dict[str, str]] = []
    identities: set[str] = set()
    for index, raw in enumerate(providers):
        if not isinstance(raw, Mapping):
            raise FamilyGraphError(
                f"generated provider metadata providers[{index}] must be an object"
            )
        required = ("contract_identity", "contract_revision", "exported_identity", "evidence")
        if any(not isinstance(raw.get(field), str) or not raw[field] for field in required):
            raise FamilyGraphError(f"generated provider metadata providers[{index}] is incomplete")
        contract_identity = str(raw["contract_identity"])
        if contract_identity in identities:
            raise FamilyGraphError(f"generated provider metadata repeats {contract_identity}")
        identities.add(contract_identity)
        normalized.append({field: str(raw[field]) for field in required})
    declared = [
        {
            field: str(entry[field])
            for field in ("contract_identity", "contract_revision", "exported_identity", "evidence")
        }
        for entry in declaration.get("provides", [])
        if isinstance(entry, Mapping)
    ]
    if sorted(normalized, key=lambda item: item["contract_identity"]) != sorted(
        declared, key=lambda item: item["contract_identity"]
    ):
        raise FamilyGraphError(
            f"generated provider metadata is stale for {repository_id}; regenerate provider facts"
        )
    if evidence_digests is not None:
        declared_evidence = {entry["evidence"] for entry in declared}
        if set(evidence_digests) != declared_evidence:
            raise FamilyGraphError(
                f"generated provider metadata evidence paths are stale for {repository_id}; "
                "regenerate provider facts"
            )
        if checkout is not None:
            for evidence, expected in evidence_digests.items():
                evidence_path = checkout / evidence
                if not evidence_path.is_file():
                    raise FamilyGraphError(
                        "generated provider metadata evidence does not exist for "
                        f"{repository_id}: {evidence}"
                    )
                actual = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
                if actual != expected:
                    raise FamilyGraphError(
                        f"generated provider metadata evidence is stale for {repository_id}: "
                        f"{evidence}"
                    )
    return {
        **dict(value),
        "providers": sorted(normalized, key=lambda item: item["contract_identity"]),
    }


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def edge_fingerprint(edge: Mapping[str, Any]) -> str:
    value = dict(edge)
    value.pop("fingerprint", None)
    return hashlib.sha256(_canonical(value)).hexdigest()


def graph_identity(value: Mapping[str, Any]) -> str:
    projection = deepcopy(dict(value))
    projection.pop("graph_identity", None)
    for edge in projection.get("edges", []):
        if isinstance(edge, dict):
            edge.pop("fingerprint", None)
    return hashlib.sha256(_canonical(projection)).hexdigest()


def declaration_identity(value: Mapping[str, Any]) -> str:
    """Return the identity of one repository-owned contract declaration."""

    projection = deepcopy(dict(value))
    projection.pop("declaration_identity", None)
    projection.pop("_path", None)
    return hashlib.sha256(_canonical(projection)).hexdigest()


def _validate_mncs_test_selector(selector: Any, *, context: str) -> dict[str, Any]:
    """Validate the bounded, command-free selector owned by mncs-test."""

    if not isinstance(selector, Mapping):
        raise FamilyGraphError(f"{context}.selector is required for mncs-test")
    unknown = set(selector) - {"manifest", "inventory_identity", "test_identities"}
    if unknown:
        raise FamilyGraphError(
            f"{context}.selector contains unsupported fields: {', '.join(sorted(unknown))}"
        )
    manifest = selector.get("manifest")
    if (
        not isinstance(manifest, str)
        or not manifest
        or len(manifest) > MAX_CHECK_SELECTOR_LENGTH
        or Path(manifest).is_absolute()
        or "\\" in manifest
        or ".." in Path(manifest).parts
    ):
        raise FamilyGraphError(f"{context}.selector.manifest must be a bounded relative path")
    inventory_identity = selector.get("inventory_identity")
    if (
        not isinstance(inventory_identity, str)
        or len(inventory_identity) != 64
        or any(character not in "0123456789abcdef" for character in inventory_identity)
    ):
        raise FamilyGraphError(f"{context}.selector.inventory_identity must be a lowercase digest")
    test_identities = selector.get("test_identities")
    if (
        not isinstance(test_identities, list)
        or not test_identities
        or len(test_identities) > MAX_CHECK_TEST_IDENTITIES
        or not all(
            isinstance(item, str) and bool(item) and len(item) <= MAX_CHECK_TEST_IDENTITY_LENGTH
            for item in test_identities
        )
        or len(set(test_identities)) != len(test_identities)
    ):
        raise FamilyGraphError(
            f"{context}.selector.test_identities must be a bounded unique non-empty array"
        )
    return {
        "manifest": manifest,
        "inventory_identity": inventory_identity,
        "test_identities": sorted(test_identities),
    }


def validate_verification_manifest(value: Any, *, repository_id: str) -> dict[str, Any]:
    """Validate a repository-owned, command-free verification surface map."""

    if (
        not isinstance(value, Mapping)
        or value.get("schema_version") != VERIFICATION_MANIFEST_SCHEMA
    ):
        raise FamilyGraphError(f"verification manifest must be {VERIFICATION_MANIFEST_SCHEMA}")
    if value.get("repository_id") != repository_id:
        raise FamilyGraphError("verification manifest repository_id does not match its declaration")
    checks = value.get("checks")
    if not isinstance(checks, list) or not checks:
        raise FamilyGraphError("verification manifest checks must be a non-empty array")
    identities: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(checks):
        if not isinstance(raw, Mapping):
            raise FamilyGraphError(f"verification manifest checks[{index}] must be an object")
        check = dict(raw)
        for field in ("identity", "contract_identity", "runner", "surface"):
            if not isinstance(check.get(field), str) or not check[field]:
                raise FamilyGraphError(
                    f"verification manifest checks[{index}].{field} must be non-empty"
                )
        if check["runner"] not in VERIFICATION_RUNNERS:
            raise FamilyGraphError(
                f"verification manifest checks[{index}].runner is unknown: {check['runner']}"
            )
        selector = check.get("selector")
        if check["runner"] == "mncs-test":
            check["selector"] = _validate_mncs_test_selector(
                selector, context=f"verification manifest checks[{index}]"
            )
        elif selector is not None:
            raise FamilyGraphError(
                f"verification manifest checks[{index}].selector is only valid for mncs-test"
            )
        for forbidden in ("command", "commands", "shell", "script", "argv", "executable"):
            if forbidden in check or (isinstance(selector, Mapping) and forbidden in selector):
                raise FamilyGraphError(
                    f"verification manifest checks[{index}] cannot carry executable field "
                    f"{forbidden!r}"
                )
        if check["identity"] in identities:
            raise FamilyGraphError(
                f"verification manifest repeats check identity {check['identity']}"
            )
        identities.add(check["identity"])
        normalized.append(check)
    return {**dict(value), "checks": normalized}


def bind_declaration_evidence(checkout: Path, value: Mapping[str, Any]) -> dict[str, Any]:
    """Bind declared evidence files to a declaration without changing its file.

    Repository declarations intentionally stay small and reviewable.  The
    generated graph carries the content identities of the files they name so
    a declaration cannot remain graph-fresh merely because its JSON file was
    unchanged while the represented implementation moved.
    """

    declaration = validate_declaration(value)
    manifests: dict[Path, dict[str, Any]] = {}
    evidence_digests: dict[str, dict[str, str]] = {}
    for kind in ("provides", "consumes"):
        digests: dict[str, str] = {}
        for index, entry in enumerate(declaration[kind]):
            evidence = entry["evidence"]
            evidence_path = checkout / evidence
            if Path(evidence).is_absolute() or not evidence_path.is_file():
                raise FamilyGraphError(
                    f"{checkout / 'family-semantic-contracts-v1.json'} "
                    f"{kind}[{index}] evidence does not exist: {evidence}"
                )
            digest = hashlib.sha256()
            try:
                with evidence_path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
            except OSError as error:
                raise FamilyGraphError(
                    f"cannot read declared evidence {evidence_path}: {error}"
                ) from error
            digests[evidence] = "sha256:" + digest.hexdigest()
        evidence_digests[kind] = digests
    verification_digests: dict[str, str] = {}
    for kind in ("provides", "consumes"):
        for entry in declaration[kind]:
            verification = entry.get("verification")
            if not isinstance(verification, Mapping):
                continue
            evidence = verification["evidence"]
            evidence_path = checkout / evidence
            if Path(evidence).is_absolute() or not evidence_path.is_file():
                raise FamilyGraphError(
                    f"{checkout / 'family-semantic-contracts-v1.json'} "
                    f"{kind} verification evidence does not exist: {evidence}"
                )
            manifest = manifests.get(evidence_path)
            if manifest is None:
                try:
                    manifest_value = json.loads(evidence_path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
                    raise FamilyGraphError(
                        f"cannot read verification manifest {evidence_path}: {error}"
                    ) from error
                manifest = validate_verification_manifest(
                    manifest_value, repository_id=declaration["repository_id"]
                )
                manifests[evidence_path] = manifest
            matched_check = next(
                (
                    check
                    for check in manifest["checks"]
                    if check["identity"] == verification["check_identity"]
                    and check["contract_identity"] == entry["contract_identity"]
                ),
                None,
            )
            if matched_check is None:
                raise FamilyGraphError(
                    f"verification manifest {evidence_path} does not declare "
                    f"{verification['check_identity']} for {entry['contract_identity']}"
                )
            bound_verification = dict(verification)
            bound_verification["runner"] = matched_check["runner"]
            if matched_check["runner"] == "mncs-test":
                bound_verification["selector"] = dict(matched_check["selector"])
            entry["verification"] = bound_verification
            digest = hashlib.sha256()
            try:
                with evidence_path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
            except OSError as error:
                raise FamilyGraphError(
                    f"cannot read verification evidence {evidence_path}: {error}"
                ) from error
            verification_digests[evidence] = "sha256:" + digest.hexdigest()
    evidence_digests["verification"] = verification_digests
    declaration["_evidence_digests"] = evidence_digests
    return declaration


def _evidence_digest(declaration: Mapping[str, Any], kind: str, evidence: str) -> str | None:
    values = declaration.get("_evidence_digests")
    if not isinstance(values, Mapping):
        return None
    kind_values = values.get(kind)
    if not isinstance(kind_values, Mapping):
        return None
    digest = kind_values.get(evidence)
    return digest if isinstance(digest, str) else None


def validate_declaration(value: Any) -> dict[str, Any]:
    """Validate a repository-owned semantic contract declaration."""

    if not isinstance(value, Mapping) or value.get("schema_version") != DECLARATION_SCHEMA:
        raise FamilyGraphError(f"contract declaration must be {DECLARATION_SCHEMA}")
    repository_id = value.get("repository_id")
    revision = value.get("revision")
    if not isinstance(repository_id, str) or not repository_id:
        raise FamilyGraphError("contract declaration repository_id must be non-empty")
    if not isinstance(revision, str) or not revision:
        raise FamilyGraphError("contract declaration revision must be non-empty")
    normalized = dict(value)
    for kind, required in (
        ("provides", ("contract_identity", "contract_revision", "exported_identity", "evidence")),
        ("consumes", ("contract_identity", "contract_revision", "consumer_identity", "evidence")),
    ):
        entries = value.get(kind)
        if not isinstance(entries, list):
            raise FamilyGraphError(f"contract declaration {kind} must be an array")
        identities: set[str] = set()
        checked: list[dict[str, Any]] = []
        for index, raw in enumerate(entries):
            if not isinstance(raw, Mapping):
                raise FamilyGraphError(f"contract declaration {kind}[{index}] must be an object")
            entry = dict(raw)
            for field in required:
                if not isinstance(entry.get(field), str) or not entry[field]:
                    raise FamilyGraphError(
                        f"contract declaration {kind}[{index}].{field} must be non-empty"
                    )
            verification = entry.get("verification")
            if verification is not None:
                if kind != "consumes" or not isinstance(verification, Mapping):
                    raise FamilyGraphError(
                        f"contract declaration {kind}[{index}].verification is invalid"
                    )
                for field in ("check_identity", "executor", "surface", "evidence"):
                    if not isinstance(verification.get(field), str) or not verification[field]:
                        raise FamilyGraphError(
                            f"contract declaration {kind}[{index}].verification.{field} "
                            "must be non-empty"
                        )
                if verification["executor"] != repository_id:
                    raise FamilyGraphError(
                        f"contract declaration {kind}[{index}].verification.executor "
                        "must match repository_id"
                    )
                entry["verification"] = dict(verification)
            identity = entry["contract_identity"]
            if identity in identities:
                raise FamilyGraphError(f"contract declaration {kind} repeats {identity}")
            identities.add(identity)
            checked.append(entry)
        normalized[kind] = checked
    return normalized


def generate_graph(
    declarations: Sequence[Mapping[str, Any]],
    repositories: Sequence[Mapping[str, str]],
    *,
    revision: str = "generated-from-repository-declarations-v1",
    coverage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate the compact family graph from producer/consumer declarations.

    The graph is an immutable routing artifact.  Its inputs remain owned by
    each repository; generation fails closed when a contract is unprovided or
    a consumer's requested revision disagrees with its producer.
    """

    checked = [validate_declaration(item) for item in declarations]
    by_id = {item["repository_id"]: item for item in checked}
    if len(by_id) != len(checked):
        raise FamilyGraphError("contract declarations must have unique repositories")
    repository_rows = [dict(item) for item in repositories]
    for item in repository_rows:
        if not all(
            isinstance(item.get(field), str) and item[field] for field in ("id", "repository")
        ):
            raise FamilyGraphError("generated repository metadata requires id and repository")
    repository_ids = {item["id"] for item in repository_rows}
    if repository_ids != set(by_id):
        raise FamilyGraphError(
            "repository metadata and contract declarations must cover the same repositories"
        )
    for item in repository_rows:
        declaration = by_id[item["id"]]
        item.setdefault("revision", declaration["revision"])
        item["manifest_identity"] = declaration_identity(declaration)
        item.setdefault(
            "declaration_path", declaration.get("_path", "family-semantic-contracts-v1.json")
        )

    providers: dict[str, tuple[str, dict[str, Any]]] = {}
    for declaration in checked:
        for provided in declaration["provides"]:
            identity = provided["contract_identity"]
            if identity in providers:
                raise FamilyGraphError(f"multiple producers declare {identity}")
            providers[identity] = (declaration["repository_id"], provided)

    edges: list[dict[str, Any]] = []
    for declaration in checked:
        for consumed in declaration["consumes"]:
            identity = consumed["contract_identity"]
            provider = providers.get(identity)
            if provider is None:
                raise FamilyGraphError(f"no producer declares consumed contract {identity}")
            producer_id, provided = provider
            if consumed["contract_revision"] != provided["contract_revision"]:
                raise FamilyGraphError(
                    f"consumer {declaration['repository_id']} requests {identity} revision "
                    f"{consumed['contract_revision']}, producer declares "
                    f"{provided['contract_revision']}"
                )
            edge = {
                "producer_repository": producer_id,
                "consumer_repository": declaration["repository_id"],
                "contract_identity": identity,
                "contract_revision": provided["contract_revision"],
                "consuming_identity": consumed["consumer_identity"],
                "provenance": f"{declaration['repository_id']}:{consumed['evidence']}",
                "producer_manifest_identity": declaration_identity(by_id[producer_id]),
                "consumer_manifest_identity": declaration_identity(declaration),
                "provider_identity": provided["exported_identity"],
            }
            if isinstance(consumed.get("verification"), Mapping):
                edge["verification"] = dict(consumed["verification"])
                verification_digest = _evidence_digest(
                    declaration,
                    "verification",
                    consumed["verification"]["evidence"],
                )
                if verification_digest is not None:
                    edge["verification_evidence_sha256"] = verification_digest
            provider_digest = _evidence_digest(by_id[producer_id], "provides", provided["evidence"])
            consumer_digest = _evidence_digest(declaration, "consumes", consumed["evidence"])
            if provider_digest is not None:
                edge["provider_evidence_sha256"] = provider_digest
            if consumer_digest is not None:
                edge["consumer_evidence_sha256"] = consumer_digest
            edge["fingerprint"] = edge_fingerprint(edge)
            edges.append(edge)
    edges.sort(
        key=lambda item: (
            item["producer_repository"],
            item["consumer_repository"],
            item["contract_identity"],
        )
    )
    source_declarations = [
        {
            "repository_id": item["repository_id"],
            "path": item.get("_path", "family-semantic-contracts-v1.json"),
            "identity": declaration_identity(item),
            "evidence_digests": item.get("_evidence_digests", {}),
        }
        for item in sorted(checked, key=lambda value: value["repository_id"])
    ]
    if coverage is None:
        participant_ids = sorted(repository_ids)
        coverage = {
            # A graph built only from supplied declarations has no registry
            # authority. Keep the field identity-shaped so typed consumers
            # can ingest it, while the incomplete status prevents it from
            # being mistaken for registry-wide closure.
            "registry_identity": UNAVAILABLE_REGISTRY_IDENTITY,
            "registered_family_project_count": len(participant_ids),
            "classified_project_count": len(participant_ids),
            "semantic_graph_participant_count": len(participant_ids),
            "explicit_nonparticipant_count": 0,
            "unclassified_project_count": 0,
            "semantic_graph_participants": participant_ids,
            "explicit_nonparticipants": [],
            "unclassified_repositories": [],
            "coverage_status": "incomplete",
            "topology_status": "complete_among_declared_participants",
        }
    else:
        coverage = dict(coverage)
    graph: dict[str, Any] = {
        "schema_version": GRAPH_SCHEMA,
        "revision": revision,
        # `complete` is intentionally scoped: it means the joined topology
        # is complete among the repositories classified as graph
        # participants. Registry-wide closure is represented separately by
        # `coverage.coverage_status`.
        "complete": True,
        "limitations": [
            (
                "Edges are generated from repository-owned declarations joined by Commons; "
                "they do not replace compiler semantic graph truth."
            ),
            "Undeclared or profile-wide contracts must escalate to a wider family boundary.",
        ],
        "source": {
            "kind": "repository_contract_declarations",
            "schema_version": DECLARATION_SCHEMA,
            "declarations": source_declarations,
        },
        "repositories": sorted(repository_rows, key=lambda item: item["id"]),
        "edges": edges,
        "coverage": coverage,
    }
    graph["graph_identity"] = graph_identity(graph)
    return validate_graph(graph)


def validate_graph(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping) or value.get("schema_version") != GRAPH_SCHEMA:
        raise FamilyGraphError(f"family graph must be {GRAPH_SCHEMA}")
    repositories = value.get("repositories")
    if not isinstance(repositories, list) or not repositories:
        raise FamilyGraphError("family graph repositories must be non-empty")
    repository_ids: set[str] = set()
    for index, repository in enumerate(repositories):
        if not isinstance(repository, Mapping):
            raise FamilyGraphError(f"repositories[{index}] must be an object")
        identifier = repository.get("id")
        if not isinstance(identifier, str) or not identifier or identifier in repository_ids:
            raise FamilyGraphError(f"repositories[{index}].id must be unique")
        repository_ids.add(identifier)
        for field in ("repository", "revision", "manifest_identity"):
            if not isinstance(repository.get(field), str) or not repository[field]:
                raise FamilyGraphError(f"repositories[{index}].{field} must be non-empty")
    source = value.get("source")
    if not isinstance(source, Mapping):
        raise FamilyGraphError("family graph source must be an object")
    if source.get("kind") != "repository_contract_declarations":
        raise FamilyGraphError("family graph source kind is invalid")
    source_declarations = source.get("declarations")
    if not isinstance(source_declarations, list):
        raise FamilyGraphError("family graph source declarations must be an array")
    source_ids: set[str] = set()
    for index, declaration in enumerate(source_declarations):
        if not isinstance(declaration, Mapping):
            raise FamilyGraphError(f"source.declarations[{index}] must be an object")
        repository_id = declaration.get("repository_id")
        identity = declaration.get("identity")
        path = declaration.get("path")
        if (
            not isinstance(repository_id, str)
            or not repository_id
            or repository_id in source_ids
            or not isinstance(identity, str)
            or not identity
            or not isinstance(path, str)
            or not path
        ):
            raise FamilyGraphError(f"source.declarations[{index}] is invalid")
        source_ids.add(repository_id)
        evidence_digests = declaration.get("evidence_digests", {})
        if not isinstance(evidence_digests, Mapping):
            raise FamilyGraphError(
                f"source.declarations[{index}].evidence_digests must be an object"
            )
        for kind, values in evidence_digests.items():
            if kind not in ("provides", "consumes", "verification") or not isinstance(
                values, Mapping
            ):
                raise FamilyGraphError(f"source.declarations[{index}].evidence_digests is invalid")
            for evidence, digest in values.items():
                if (
                    not isinstance(evidence, str)
                    or not evidence
                    or not isinstance(digest, str)
                    or not digest.startswith("sha256:")
                    or len(digest) != len("sha256:") + 64
                ):
                    raise FamilyGraphError(
                        f"source.declarations[{index}].evidence_digests is invalid"
                    )
    if source_ids != repository_ids:
        raise FamilyGraphError("family graph source declarations must cover repositories")
    edges = value.get("edges")
    if not isinstance(edges, list):
        raise FamilyGraphError("family graph edges must be an array")
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(edges):
        if not isinstance(raw, Mapping):
            raise FamilyGraphError(f"edges[{index}] must be an object")
        edge = dict(raw)
        for field in (
            "producer_repository",
            "consumer_repository",
            "contract_identity",
            "contract_revision",
            "consuming_identity",
            "provenance",
        ):
            if not isinstance(edge.get(field), str) or not edge[field]:
                raise FamilyGraphError(f"edges[{index}].{field} must be non-empty")
        if (
            edge["producer_repository"] not in repository_ids
            or edge["consumer_repository"] not in repository_ids
        ):
            raise FamilyGraphError(f"edges[{index}] references an unknown repository")
        for field in (
            "producer_manifest_identity",
            "consumer_manifest_identity",
            "provider_identity",
        ):
            if not isinstance(edge.get(field), str) or not edge[field]:
                raise FamilyGraphError(f"edges[{index}].{field} must be non-empty")
        verification = edge.get("verification")
        if verification is None or not isinstance(verification, Mapping):
            raise FamilyGraphError(f"edges[{index}].verification is required")
        for field in ("check_identity", "executor", "surface", "evidence"):
            if not isinstance(verification.get(field), str) or not verification[field]:
                raise FamilyGraphError(f"edges[{index}].verification.{field} must be non-empty")
        if verification.get("runner") not in VERIFICATION_RUNNERS:
            raise FamilyGraphError(
                f"edges[{index}].verification.runner is unknown: {verification.get('runner')}"
            )
        if verification.get("contract_identity") not in (None, edge["contract_identity"]):
            raise FamilyGraphError(
                f"edges[{index}].verification.contract_identity does not match the edge"
            )
        selector = verification.get("selector")
        if verification["runner"] == "mncs-test":
            verification = dict(verification)
            verification["selector"] = _validate_mncs_test_selector(
                selector, context=f"edges[{index}].verification"
            )
            edge["verification"] = verification
        elif selector is not None:
            raise FamilyGraphError(
                f"edges[{index}].verification.selector is only valid for mncs-test"
            )
        for forbidden in ("command", "commands", "shell", "script", "argv", "executable"):
            if forbidden in verification or (
                isinstance(selector, Mapping) and forbidden in selector
            ):
                raise FamilyGraphError(
                    f"edges[{index}].verification cannot carry executable field {forbidden!r}"
                )
        verification_digest = edge.get("verification_evidence_sha256")
        if (
            not isinstance(verification_digest, str)
            or not verification_digest.startswith("sha256:")
            or len(verification_digest) != len("sha256:") + 64
        ):
            raise FamilyGraphError(f"edges[{index}].verification_evidence_sha256 is invalid")
        for field in ("provider_evidence_sha256", "consumer_evidence_sha256"):
            if field in edge and (
                not isinstance(edge[field], str)
                or not edge[field].startswith("sha256:")
                or len(edge[field]) != len("sha256:") + 64
            ):
                raise FamilyGraphError(f"edges[{index}].{field} is invalid")
        fingerprint = edge.get("fingerprint")
        if not isinstance(fingerprint, str) or fingerprint != edge_fingerprint(edge):
            raise FamilyGraphError(f"edges[{index}].fingerprint does not match the edge")
        normalized.append(edge)
    complete = value.get("complete")
    if not isinstance(complete, bool):
        raise FamilyGraphError("family graph complete must be boolean")
    limitations = value.get("limitations")
    if not isinstance(limitations, list) or not all(
        isinstance(item, str) and item for item in limitations
    ):
        raise FamilyGraphError("family graph limitations must be non-empty strings")
    coverage = value.get("coverage")
    if not isinstance(coverage, Mapping):
        raise FamilyGraphError("family graph coverage must be an object")
    registry_identity = coverage.get("registry_identity")
    if (
        not isinstance(registry_identity, str)
        or len(registry_identity) != 64
        or any(character not in "0123456789abcdef" for character in registry_identity)
    ):
        raise FamilyGraphError(
            "family graph coverage.registry_identity must be a lower-case SHA-256 identity"
        )
    count_fields = (
        "registered_family_project_count",
        "classified_project_count",
        "semantic_graph_participant_count",
        "explicit_nonparticipant_count",
        "unclassified_project_count",
    )
    counts: dict[str, int] = {}
    for field in count_fields:
        count = coverage.get(field)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            raise FamilyGraphError(f"family graph coverage.{field} must be a non-negative integer")
        counts[field] = count
    if counts["semantic_graph_participant_count"] != len(repository_ids):
        raise FamilyGraphError(
            "family graph coverage participant count does not match repositories"
        )
    if counts["registered_family_project_count"] != (
        counts["classified_project_count"] + counts["unclassified_project_count"]
    ):
        raise FamilyGraphError(
            "family graph coverage registered count must equal classified plus unclassified"
        )
    for field, expected in (
        ("semantic_graph_participants", repository_ids),
        ("explicit_nonparticipants", None),
        ("unclassified_repositories", None),
    ):
        items = coverage.get(field)
        if not isinstance(items, list) or not all(isinstance(item, str) and item for item in items):
            raise FamilyGraphError(f"family graph coverage.{field} must be a unique string array")
        if len(items) != len(set(items)):
            raise FamilyGraphError(f"family graph coverage.{field} must be a unique string array")
        if expected is not None and set(items) != expected:
            raise FamilyGraphError(
                "family graph coverage.semantic_graph_participants does not match repositories"
            )
    if len(coverage["explicit_nonparticipants"]) != counts["explicit_nonparticipant_count"]:
        raise FamilyGraphError("family graph coverage nonparticipant count is inconsistent")
    if len(coverage["unclassified_repositories"]) != counts["unclassified_project_count"]:
        raise FamilyGraphError("family graph coverage unclassified count is inconsistent")
    if coverage.get("coverage_status") not in {"complete", "incomplete"}:
        raise FamilyGraphError("family graph coverage.coverage_status is invalid")
    if coverage.get("topology_status") != "complete_among_declared_participants":
        raise FamilyGraphError("family graph coverage.topology_status is invalid")
    expected_identity = graph_identity(value)
    declared_identity = value.get("graph_identity")
    if declared_identity != expected_identity:
        raise FamilyGraphError("family graph graph_identity does not match its content")
    return {**dict(value), "repositories": list(repositories), "edges": normalized}


def load_graph(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise FamilyGraphError(f"cannot read family graph {path}: {error}") from error
    return validate_graph(value)


def consumers_for(
    graph: Mapping[str, Any],
    *,
    producer_repository: str,
    contract_identity: str | None = None,
) -> list[dict[str, Any]]:
    """Return only declared consumer edges for one producer/contract."""

    edges = [
        dict(edge)
        for edge in graph.get("edges", [])
        if isinstance(edge, Mapping)
        and edge.get("producer_repository") == producer_repository
        and (contract_identity is None or edge.get("contract_identity") == contract_identity)
    ]
    edges.sort(key=lambda edge: (str(edge["consumer_repository"]), str(edge["consuming_identity"])))
    return edges


__all__ = [
    "GRAPH_SCHEMA",
    "FamilyGraphError",
    "VERIFICATION_MANIFEST_SCHEMA",
    "bind_declaration_evidence",
    "consumers_for",
    "edge_fingerprint",
    "graph_identity",
    "load_graph",
    "validate_graph",
    "validate_verification_manifest",
]
