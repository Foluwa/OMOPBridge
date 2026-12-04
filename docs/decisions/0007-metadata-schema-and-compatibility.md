# ADR 0007: Machine-readable metadata (schema 1.0) and compatibility reports

Status: accepted (phase 4) · Date: 2026-12-04

## Context
External applications (OMOPComposer and others) need structured, versioned
descriptions of any R package's functions, to build forms, check arguments and
notice upstream changes. R does not declare argument types, and many defaults are
expressions whose value depends on other arguments. Any metadata we report must
say how it is known.

## Decision: metadata
- `Package.function_metadata(name)`, `Package.package_info()` and
  `Package.export_metadata(path=None, functions=True, documentation=True)` produce
  JSON, schema `1.0` (`introspection.METADATA_SCHEMA_VERSION`). `describe()` and
  `metadata()` keep schema 0.1 unchanged (ADR 0005).
- Every fact carries a `source`:
  - `reflection`: formals, exports, DESCRIPTION, Remote fields;
  - `documentation`: the installed Rd page (title, description, value and
    per-argument text; `\item{a, b}{...}` is split);
  - `inferred`: always with a stated `basis`. The only rule is the class of a
    literal, non-NA, non-NULL default, and it is labelled as unenforced;
  - `curated`: `annotate(package, function, argument, type=, choices=, note=)`;
  - `unknown`: `type` is `{"value": null, "source": "unknown"}` when no source applies.
    Nothing is invented.
- Defaults are deparsed R text with `kind` literal/expression and
  `evaluated: false`. They are never evaluated.
- Each parameter carries:
  - `name` (original R name), `python_name` (alias) and `position`;
  - `variadic`, `keyword_only` (after `...`) and `required`. `required` means "no
    default"; R evaluates lazily, so this is a fact about the formals, not a
    guaranteed error.
  - The function also records its `signature.text` (R usage) and, for S3
    generics, the method arguments.
- Package facts:
  - DESCRIPTION fields, path and library;
  - `provenance.kind`: `git`, `repository`, `bioconductor`, `base`, `recorded`
    (only OMOPBridge's installation record knows) or `unknown`.
- `validate_arguments(metadata, values)` is pure Python (works on JSON loaded
  without R). It reports unknown and duplicate names (errors) and missing
  no-default arguments (warnings). It does not judge values.
- The CLI `omopbridge metadata PKG --lib ... -o file.json` serves non-Python
  consumers. No OMOPComposer-specific code, fields or dependencies exist. The same
  schema applies to CRAN, Bioconductor, OHDSI, DARWIN EU and local packages.

## Decision: compatibility
- `compatibility.snapshot(pkg_or_name, lib_loc=, r_home=)`. A loaded `Package` is
  captured in-process; a name is captured in a fresh Python process, because one
  R session holds one version.
- `compare(old, new)` returns a `CompatibilityReport`, available as `to_dict`,
  `to_json` or `to_markdown`, with these change kinds:
  - `function_added` / `function_removed`, `export_added` / `export_removed`,
    `kind_changed`;
  - `parameter_added` / `parameter_removed`, `default_changed`, `required_changed`,
    `order_changed`, `variadic_added` / `variadic_removed`, `signature_changed`.
- Severities:
  - `breaking`: removals, new parameters without defaults, reordering, loss of `...`;
  - `behavioural`: changed defaults;
  - `additive`;
  - `informational`.
- `possible_renames` are suggestions (same position and default) with
  `applied: false`. Arguments are never translated; calls always use the installed
  signature (snake_case aliases still apply, ADR 0004).
- Every report carries the note that matching signatures do not imply identical
  behaviour or scientific equivalence.
- `check(pkg, baseline, policy=)`: `report` (default, informational), `warn`
  (`CompatibilityWarning` on breaking/behavioural) or `strict`
  (`CompatibilityError` on breaking).

## Consequences
Metadata is not cached yet: a full export of a large package costs one R call per
function plus Rd parsing. Return classes, output capabilities and type information
from Rd prose are not extracted. Those would be inference and are left to curated
overrides.
