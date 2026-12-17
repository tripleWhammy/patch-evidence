# ADR 0003: Schema versioning and report digest

## Status

Accepted.

## Context

Other tools read `evidence.json`. The first consumer pins the schema id as a literal value, and a
later one carries the report's digest, so both have to stay stable. The normative definition is
[evidence-v1.json](../../schema/evidence-v1.json).

## Decision

The schema id stays exactly `https://github.com/tripleWhammy/patch-evidence/schema/evidence/v1`. It is an identifier; the
address does not resolve.

`report_digest` is `sha256:` plus the hex SHA-256 of the canonical JSON. Canonical JSON is UTF-8
with sorted keys and no whitespace, and it leaves out `report_digest`, every `duration_ms` and
`budget.used_seconds`.

Within v1 only additive changes are made: new optional keys, and readers ignore unknown keys. A
change that removes or re-types a key needs a new id ending `v2`.

The alternative turned down is renaming the schema id, which would force the first consumer to
change the literal it pins.

## Consequences

- Two runs with one seed give the same digest although their timings differ.
- The digest is an integrity check, not a signature: it does not show who produced a report.
