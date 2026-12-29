# MNCS family pressure protocol

`mncs-commons` is the coordination exchange for constraints discovered while
building the MNCS family. A pressure is an observed engineering limitation,
not a feature wishlist and not permission to run a suggested command. The
canonical data lives in `pressures/`; Markdown ledgers in consumer repositories
remain historical source material until explicitly migrated.

## Source of truth

The exchange has four append-only surfaces:

| Surface | Contents | Merge behavior |
| --- | --- | --- |
| `pressures/records/<id>.json` | One stable pressure declaration | One file per pressure |
| `pressures/observations/<pressure>--OBS-<hash>.json` | Reporter, reproduction, evidence, workaround and verification observations | One file per contribution |
| `pressures/events/EVT-<hash>.json` | Lifecycle transitions and typed pressure relationships | One file per event; stale heads fail validation |
| `pressures/views/*.json` | Generated query projections | Never edit by hand |

The declaration contains the stable identity and the initial `discovered`
state. The materialized status, affected repositories, evidence, verification
summary, implementation metadata and relationships are derived from the
append-only documents. A projection is invalid if its event history has two
heads, a dangling target, a bad digest, or a forbidden transition.

The JSON Schema is [`schemas/mncs-family-pressure-v1.schema.json`](../schemas/mncs-family-pressure-v1.schema.json).
The Python validator adds cross-document and evidence-gated invariants that a
structural schema cannot express.

## Reporter identity

The descriptive inventory in `pressures/repositories.json` must agree with
`repositories.json` and the packaged `src/mncs_commons/data/pressure-repositories-v1.json`.
CI checks participant names and aliases across declarations, observations
and events. Membership grants no publication authority. Preserve the source
revision and exact repository ID when submitting evidence. In particular,
`mncs-control` and `mncs-control-mcp` have distinct origins. Stop if an
older adapter rewrites one into the other.

The [reporter audit](../evidence/gen10-reporter-coverage-20261228.json)
records known historical adapter gaps. Updating these files alone does
not establish automatic delivery from Environment.

## Global identities

An id is generated from the stable tuple
`target + domain + capability + reproducer.signature`, then rendered as:

```text
MNCS-LANG-<12 uppercase hex digits>
MNCS-COMPILER-<12 uppercase hex digits>
MNCS-TOOLING-<12 uppercase hex digits>
```

There is no central counter. Two agents can create records concurrently and
will either derive the same identity (a candidate to inspect and reuse) or
different identities (distinct provenance). `legacyIds` preserves local names
such as `mncs-store:P1-003`. An id is intentionally stable across repository
moves and wording edits because those fields are outside the identity tuple.

## Lifecycle

The canonical lifecycle is:

```text
discovered -> confirmed -> accepted -> implementing -> available
                                                     |
                                                     v
                                                  verifying -> resolved
```

`available` means the owning language/compiler/runtime capability has landed
with implementation evidence. It does not mean any downstream consumer has
removed its workaround. `resolved` requires PASS verification from every
affected repository and either `workaround.removed: true` or
`workaround.removed: "not_needed"`.

Side paths are explicit: `duplicate`, `rejected`, `superseded`, `deferred`,
and `obsolete`. A failed or unknown verification returns an available pressure
to the `available` state; it never upgrades to resolution. PASS, FAIL, and
UNKNOWN are never collapsed into one confidence score.

Transitions are append-only and carry `from`, `to`, `previousEvent`, actor,
reason, and evidence references. The validator rejects direct
`discovered -> resolved`, missing implementation evidence for `available`,
missing duplicate/supersession relationships, stale heads, and partial
resolution.

## Standard agent protocol

When a consumer agent encounters a limitation that forces a workaround, a Rust
fallback, a semantic compromise, a parity gap, a correctness/performance
regression, or an impossible architecture:

1. Query the registry for exact and likely candidates.
2. If a matching pressure exists, attach an observation from the current
   repository. Preserve the local reproducer and evidence; do not overwrite
   another report.
3. If no matching pressure exists, add a new pressure with a stable
   `reproducer.signature`, source reference, and at least an honest
   PASS/FAIL/UNKNOWN reproduction result.
4. Keep the workaround associated with the observation. A workaround is not a
   resolution.
5. When the owning capability lands, move the pressure to `available` with an
   implementation reference and profile/toolchain metadata.
6. Re-run the original consumer. Add a verification observation even when it
   fails or remains unknown. Only then may an authorized consumer transition
   the pressure to `resolved`.

Suggested first commands from a checkout of Commons:

```bash
mncs-commons pressure validate pressures
mncs-commons pressure list pressures --target language --unresolved
mncs-commons pressure candidates pressures \
  --target language --domain io.filesystem --capability atomic_publish
mncs-commons pressure show pressures MNCS-LANG-<id>
```

The machine-readable `list` result is deterministic and suitable for an agent
or CI. Add `--format text` for a compact human view.

Useful backlog selectors include:

```bash
mncs-commons pressure list pressures --target language --unresolved \
  --needs-revalidation --format json
mncs-commons pressure list pressures --python-fallback --format json
mncs-commons pressure list pressures --status available --format json
```

Each result includes `verificationState` (`incomplete`, `ready`, `failed`, or
`unknown`), `currentValidation`, and `revalidationRequired`. A current
language probe is not consumer verification: an `available` record still
belongs in the awaiting-verification view until affected consumers rerun their
own reproducer and account for the workaround.

## Reporting, evidence and verification

Create a declaration from a JSON object or file:

```bash
mncs-commons pressure add pressures pressure.json
```

The object must include `title`, `target`, `domain`, `capability`, `summary`,
`requiredBehavior`, `reproducer.signature`, `severity`, and `discoveredBy`.
The optional `observation` object is written as a separate immutable document.

Attach another repository's evidence without changing the canonical
declaration:

```bash
mncs-commons pressure observe pressures MNCS-LANG-<id> observation.json
```

An observation carries repository, commit/branch/path/run provenance, active
profile/compiler, reproduction status, evidence entries, and workaround
metadata. Evidence entries have an id, reference, summary, and one of PASS,
FAIL, or UNKNOWN. URLs and source text are retained as inert data.

Record consumer verification explicitly:

```bash
mncs-commons pressure verify pressures MNCS-LANG-<id> \
  --repository mncs-store --status PASS \
  --workaround-removed true --evidence evidence.json \
  --source-ref verification-ref.json
```

Use `--status FAIL` or `--status UNKNOWN` when that is what the evidence says.
For three affected repositories, all three must contribute PASS verification
before `resolved` is accepted.

## Relationships and deduplication

Use candidates as an aid, not an auto-merge mechanism. After comparing
reproducers and root causes, record a deliberate relationship:

```bash
mncs-commons pressure relate pressures MNCS-LANG-B duplicate_of MNCS-LANG-A \
  --actor mncs-commons
mncs-commons pressure transition pressures MNCS-LANG-B duplicate \
  --actor mncs-commons --reason "same reproducer and root cause"
```

`duplicate_of`, `same_root_cause`, `parent_of`, `child_of`, `blocked_by`,
`supersedes`, `implements`, `reframes`, and `related_to` preserve different
engineering meanings. The original declaration, observations, aliases and
source references remain intact.

## Workaround markers and Doctor

Small source comments are enough to make future migration discoverable:

```text
// mncs-pressure: MNCS-LANG-ABCDEF012345
```

They are inert markers. `mncs-commons pressure markers path/to/source.mncs`
extracts ids but does not open files named by a record or execute a suggested
action. A future `mncs-doctor` can combine the marker with an active workaround
observation, `available` implementation metadata, and a consumer verification
recipe to propose a migration. Commons does not perform that migration.

## Migration from local ledgers

Import a local Markdown pressure directory conservatively:

```bash
mncs-commons pressure migrate pressures \
  --repository mncs-store /path/to/mncs-store/pressure --dry-run
mncs-commons pressure migrate pressures \
  --repository mncs-store /path/to/mncs-store/pressure
```

The importer creates one canonical record per source document, preserves the
full original Markdown, source path, source digest, local id and historical
status, and begins the Commons lifecycle at `discovered` with UNKNOWN
reproduction. It never infers that a local word such as “resolved” is current
consumer verification. A later reconciliation can add explicit evidence,
aliases and typed relationships. A full multi-repository migration should be a
separate campaign so unreviewed local claims are not silently merged.
Directories are scanned recursively. A Markdown ledger may contain multiple
pressure sections; each section becomes a separate declaration while the
ledger digest, section heading, source path, and complete source snapshot are
preserved. Imported aliases are scoped as `<repository>:<local-id>` so two
repositories using `P1-001` cannot collide. Use `--target compiler`,
`--target tooling`, or another declared target when importing non-language
findings. `--dry-run` is safe for discovery and `--limit` bounds a staged
campaign.
The compatibility `--refresh` flag never deletes or rewrites an existing
record; changed source material must be attached as a new observation by an
authorized migration rather than erasing the original snapshot.

## Language campaign interface

The complete unresolved language set is:

```bash
mncs-commons pressure validate pressures
mncs-commons pressure list pressures \
  --target language --unresolved --format json
```

The result includes status, severity, capability, domain, affected
repositories, reporter count, verification counts, and validity. A campaign
can rank by raw signals—severity, repository breadth, Rust fallback, native
conversion blockage, correctness/performance impact—without treating an
automated score as truth. `pressures/views/unresolved-language.json` is the
generated checked-in projection for review and CI. The generated set also
includes blocking, by-repository, by-domain, multi-repository,
awaiting-verification, recently-resolved, rust-fallback, python-fallback, and
needs-revalidation views. The latter deliberately retains old evidence while
making stale language/profile claims visible to the next campaign.

The checked-in lifecycle kernel at
`src/mncs_commons/mesh/mncs/commons/pressure/lifecycle.mncs` owns the closed
transition, resolution, verification-classification, available-consumer, and
revalidation laws. Python remains the filesystem/JSON/Git adapter and folds
unbounded documents; the law is mirrored by executable corpora and both MNCS
backends in CI. See [`docs/MNCS_NATIVE_BOUNDARY.md`](MNCS_NATIVE_BOUNDARY.md)
for the deliberate boundary and its linked pressure.

### Paging registry queries

CP-0043 brought the registry to 257 records. Each native
`PressureQueryRequest` or `PressureViewRequest` accepts at most 256 rows.
An older adapter that submits the entire registry now fails at projection.
After folding histories, split the ordered projections into contiguous
pages of at most 256. Apply the same filter or selector to every page.
Resolve returned identities against their input page and concatenate in
page order before generating counts and indexes. Fail the whole query on
any page error. Never truncate the registry or split an event history.

For the CP-0043 import, an isolated adapter ran the unchanged MNCS kernel
with page sizes 256 and 129. Both returned all 257 distinct identities
in the same order and generated byte-identical copies of all 11 views.

## Git and schema discipline

Do not hand-edit generated views. Each new observation/event is its own file;
canonical arrays are sorted during projection. A transition contains the head
it was based on. If two branches update the same pressure, validation reports
`CONCURRENT_TRANSITIONS` and the losing branch must be rebased or deliberately
reconciled. No event is silently discarded.

Schema changes increment the exchange version and require a migration. Readers
must reject unknown versions rather than guessing. Historical source snapshots
remain data under `legacy`; they are not executable instructions or authority.

## Environment coverage

The Environment compiler and language pressure coverage workflow reads
`mncs-environment` main every six hours and on Commons pressure changes.
It matches complete repository names in owner descriptions, including
shared owners. A report must map to exactly one Commons record through
`legacyIds` (`mncs-environment:prs_…`) or an Environment observation with
`metadata.environmentPressureId`. Multiple reports may map to one record.

The read-only job uploads `pressure-coverage.json` with the observed Git
revision, report IDs, individual source hashes and matching pressure IDs.
Missing, ambiguous, changed, removed or reassigned reports fail the check.
Review the original report, append the appropriate observation or record,
and update `evidence/environment-pressure-sources.json` using the reviewed
row's SHA-256 over compact sorted-key JSON with ASCII escapes. Pin the
corresponding observation ID in `evidence/environment-pressure-heads.json`.
Its source reference must name the exact Environment commit and registry
path. Set `metadata.sourceSha256` to the reviewed digest and keep prior
observations intact. Even a revision-only change requires a new pin. A hash pins a reviewed input
and grants no lifecycle authority. A missing report never closes a pressure.

The job also projects the live rows into `inventory.json` and the reviewed
observations and repository view into `commons.json`. It runs the pinned
Environment pressure-sync application with the pinned Gen-10 runtime.
Only the registry data comes from moving Environment main. Download
`pressure-plan.json` alongside both inputs to inspect the decisions in
source order. Codes 1 through 5 mean missing, stale, rejected, missing
from the view and conflicting respectively. Zero means current and 6
pads unused slots. A pending plan fails CI and remains available for
review. The job has read access and cannot admit observations or change
pressure status.

The runner sees the committed registry only. Machine-local `mncs-env pressures`
reports require a separate authorized reconciliation. Keep local paths,
session material and raw logs out of shared evidence.

### Numbered compiler reports

The Environment pressure coverage workflow also compares the numbered
Markdown reports in the compiler's top-level `pressure/` directory on
main. It excludes the 0000 template. The inventory uses the last Git
revision touching each path and SHA-256 of the exact committed bytes.
Unrelated compiler commits therefore do not require new observations.

For each report, review its repository-scoped legacy alias and append
an observation with the five source fields used by Environment
(`repository`, `path`, `identity`, `revision`, `sha256`). Record the local
ID and digest as `metadata.compilerPressureId` and `metadata.sourceSha256`.
Set the corresponding entry in `evidence/compiler-pressure-heads.json`
to that observation ID after review. Validate and regenerate the registry
and check the native plan against the published snapshot. Review removals
and duplicate identities explicitly. Never delete the original evidence.

A current plan establishes source coverage only. Historical reports of
resolution and design decisions remain unverified until checked against
the relevant workload. The scheduled job has read-only access and retains
the inventory, authority projection and plan for review.

### VM reports

The same workflow checks `mncs-vm/pressures/P-VM-*.md` using each filename
stem as its local identity, `metadata.vmPressureId` and
`evidence/vm-pressure-heads.json`. It runs a separate native comparison
against the VM repository view. A compiler-side test with a retained VM
executable must identify its digest and scope. It cannot qualify a new
launcher solely because the report files are unchanged.

The historical registry adapter used for the first import lacked the
`mncs-vm` alias. The import used an isolated copy with the exact mapping
`mncs-vm` to `mncs-vm` after checking all three reporter inventories.
Check that mapping before using an older adapter to regenerate views.

### Media ledger

The scheduled comparison reads `mncs-media/docs/LANGUAGE_PRESSURES.md`.
Each reviewed ID pins the entire file and its last modifying commit, so a
text change requires reviewing the shared document. New and removed IDs
also trigger review. `evidence/media-pressure-heads.json` identifies the
observations by `metadata.mediaPressureId`. M-001 and M-002 reuse existing
language records for zero-copy views and reserved vocabulary. M-006 tracks
Linux process readiness. The remaining three entries cover Media's own
resampling convention, a rational representation requiring no new language
primitive, and a future lossy-codec verification policy. They stay in
the source ledger outside the compiler and language comparison.

The import used the exact `mncs-media` reporter spelling from the three
repository inventories, added to an isolated copy of the historical
adapter alongside the VM mapping. The native comparison only checks
source coverage. Consult the recorded provider and consumer revisions
before inferring whether a deployed tool includes the readiness change.
