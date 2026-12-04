# ADR 0005 — Initial metadata schema (0.1)

Status: accepted (phase 1); still the contract of `describe()`/`metadata()`. Extended, not replaced, by schema 1.0 in ADR 0007 (phase 4) · Date: 2026-12-04

`Package.describe(name)` returns JSON-compatible metadata discovered by reflection
only (`getNamespaceExports`, `getExportedValue`, `formals`/`args`,
`isS3stdGeneric`, `methods::is(fn, "genericFunction")`, Rd via `tools::Rd2txt`);
functions are never called and defaults are never evaluated.

Fields: `schema_version` ("0.1"), `package`, `package_version`, `name`,
`python_name`, `kind` (function/primitive/data), `parameters` (names, in order),
`arguments` (per parameter: `name`, `python_name`, `variadic`, `required`,
`default` as R source text, `default_kind` literal/expression/missing, `type` and
`type_source` "unknown"), `variadic`, `s3_generic`, `s4_generic`, `provenance`
("introspection"), `compatibility_status` ("untested"). `Package.metadata()` lists
exports with kinds. Unknown types stay unknown.

Deferred to phase 4: types from documentation, caching keyed by R/package version,
stub generation, version-scoped overrides.
