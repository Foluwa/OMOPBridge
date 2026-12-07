# Paper outline (draft)

**Working title:** *Executable fidelity contracts for cross-language scientific computing:
verifying lossless data exchange between R and Python*

**Alternative:** *When the bridge changes the data: an executable contract for R–Python
interoperability in observational health research*

**Candidate venues:**
- *JAMIA Open* or *Journal of Biomedical Informatics*, for the health-research framing
  (the OMOP/OHDSI equivalence evidence);
- *SoftwareX* or *JOSS*, for a software paper;
- *The R Journal*, for the R community;
- an *ICSE/ESEC-FSE SEIP* track, for the software-testing methodology framing.

The choice decides emphasis: methodology (software engineering) or scientific
reproducibility (informatics).

---

## Abstract (structure, about 250 words)
- **Problem:** scientific pipelines increasingly call R from Python. Every value crosses a
  type-system boundary. Silent conversion loss (truncated strings, rounded timestamps,
  dropped units, lost classes, NA/NaN confusion) changes results without raising an error.
- **Approach:** an *executable fidelity contract*. Each supported conversion is a
  declaration with a status, a precision guarantee, missing-value semantics and an
  executable check against native-R references. Documentation and a machine-readable
  report are generated from the contract.
- **Evaluation:**
  - 78 declared cases across 28 type categories;
  - fault injection;
  - an unchanged pass before and after replacing the integration layer;
  - 210 scientific result sets from 10 OHDSI R packages checked against native R;
  - controlled performance measurements.
- **Results:** [defects found and resolved; the cost of fidelity; equivalence outcomes].
- **Contribution:** a reusable method and taxonomy for any language bridge.

## 1. Introduction
- **Motivation:**
  - polyglot research software;
  - R's statistical and epidemiological ecosystem (OHDSI/HADES) used from Python;
  - reproducibility depends on the bridge being faithful.
- **The gap:**
  - bridges document *what* they convert, rarely *how faithfully*;
  - tests are typically round trips, which can hide two errors that cancel out;
  - there is no shared vocabulary for "lossless" vs "limited" vs "refused".
- **Research questions** (proposed):
  - **RQ1:** Which classes of silent fidelity loss occur at the R–Python boundary in
    practice?
  - **RQ2:** Can an executable, reference-based contract detect such loss, including
    errors that round-trip testing misses?
  - **RQ3:** Does the contract specify behaviour independently of the integration
    backend?
  - **RQ4:** What does fidelity cost in performance, and does it preserve downstream
    scientific results?
- **Contributions:**
  1. the contract method;
  2. the fidelity taxonomy;
  3. an empirical catalogue of loss modes;
  4. an evaluation (fault injection, backend independence, scientific equivalence);
  5. open artefacts.

## 2. Background and related work
- **R–Python bridges:**
  - rpy2 (embedded R, converters);
  - reticulate (the R → Python direction);
  - Arrow / Feather / Parquet interchange (columnar, schema-typed);
  - file-based exchange (CSV, RDS).

  Contrast: in-process object exchange vs serialised interchange.
- **Type-system mismatches:**
  - R's typed NA vs IEEE NaN;
  - the NA bit pattern (payload 1954);
  - 32-bit integers with `NA_integer_ = -2^31`;
  - bit64 `integer64` stored as doubles;
  - POSIXct as double seconds;
  - Date as days;
  - factors vs pandas Categorical;
  - attributes and S3/S4 classes;
  - lists vs dicts with duplicate names;
  - column-major arrays.
- **Testing methods:**
  - property-based testing;
  - differential testing;
  - metamorphic testing;
  - contract testing / consumer-driven contracts;
  - specification-by-example.

  Position: the contract is *differential testing against a native reference*, organised
  as a declarative, documentation-generating specification.
- **Reproducibility in observational research:** OHDSI network studies, analytic
  equivalence, and computational reproducibility frameworks.

## 3. The fidelity taxonomy
- **Five statuses:**
  1. lossless;
  2. supported with documented representation limitations;
  3. preserved as a native R object;
  4. explicitly unsupported (an informative error, never a silent conversion);
  5. not yet validated.
- **Dimensions per conversion:**
  - direction (R → Py, Py → R, and both round trips);
  - interface;
  - precision guarantee;
  - missing-value behaviour;
  - round-trip behaviour;
  - limitations.
- **Principle: refuse rather than approximate.** Examples:
  - `Fraction(1, 3)`, wide `longdouble`;
  - integers beyond 2^53;
  - strings containing NUL;
  - invalid UTF-8;
  - difftime without faithful units.
- **Principle: preserve rather than flatten** (classed objects, environments, models and
  lazy database tables stay native handles).

## 4. Method: executable fidelity contracts
- **Declaration structure:** id, category, direction, source → destination, interface,
  status, precision, missing values, round trip, limitations, R requirements, related
  tests, and the executable check.
- **Reference oracle:** R's `identical()` on a native R expression compares type, values,
  attributes and class. For R → Python, the expected values are independently written
  Python literals. Never the bridge's own output.
- **Why round trips are insufficient:** a formal argument and a worked example (a lossy
  forward and backward pair that composes to the identity on test inputs).
- **Generated artefacts:** a Markdown compatibility matrix, plus a machine-readable JSON
  report with per-case outcomes for CI. A staleness test makes documentation drift fail
  the build.
- **Backend independence:** checks use only the public API. A static check forbids
  backend imports in the contract. Backend-specific tests are kept separate.
- **Edge-case design catalogue:**
  - signed zero, subnormals, ±Inf;
  - 2^53 boundaries;
  - INT_MIN;
  - emoji and multilingual text;
  - DST transitions;
  - out-of-range dates;
  - sub-microsecond timestamps;
  - non-contiguous arrays;
  - unused factor levels;
  - duplicate and non-standard names;
  - empty and large structures.

## 5. Implementation (case system: OMOPBridge)
- **Architecture:**
  - embedded R through rpy2;
  - an OMOPBridge-owned conversion policy;
  - one process-wide re-entrant lock;
  - a backend contract isolating rpy2 (Phase 5G.1).
- **Design decisions that matter for fidelity:**
  - the neutral converter only; rpy2's pandas and NumPy converters avoided
    (ADR 0001: int64 overflow, −2^31 → NA, dates as ordinals);
  - typed NA through R's own mask;
  - exact integer64 bit patterns;
  - nanosecond-exact POSIXct ↔ pandas within datetime64[ns];
  - `attr<-` to preserve the OBJECT bit.
- **Runtime safety as a fidelity prerequisite:**
  - R memory is read only under the lock;
  - deferred object release;
  - fork safety.

  Defects here can corrupt buffers silently.

## 6. Evaluation
### 6.1 RQ1: catalogue of loss modes (empirical)
- **Sources:** the pre-remediation audit of OMOPBridge's own conversion layer;
  documented behaviours of rpy2's default converters (ADR 0001); behaviours of R itself.
  **Attribute each defect to its true origin.**
- **Found and fixed in OMOPBridge's earlier conversion layer:**
  - NumPy byte strings rendered as `"b'…'"`;
  - NUL characters silently truncated by R;
  - complex NA raising a raw `TypeError`;
  - sub-microsecond NumPy timestamps truncated to µs;
  - zero-length bulk reads crashing;
  - difftime units dropped;
  - nested classes lost in explicit conversion;
  - a misleading table error message.
- **Representation limits kept by design and documented:**
  - NA vs NaN collapsing in NumPy/pandas float64;
  - complex NA → nan+nanj;
  - Date → pandas → POSIXct;
  - POSIXlt as components;
  - lists containing `None` staying lists.
- **A notable observation:** R's NA payload survives a byte-level NumPy copy, so R still
  sees NA after a NumPy round trip. Implication: the NA/NaN distinction is not
  guaranteed, so the contract asserts only what is.
- **Table:** loss mode × trigger × consequence × resolution (fix, refusal or documented
  limit).

### 6.2 RQ2: detection power
- **Fault injection:** four injected faults (NUL acceptance, inexact-double rounding,
  removing the 2^53 limit, dropping unused factor levels), each detected by the matching
  cases. **To extend:** a systematic mutation campaign (e.g. `mutmut` over
  `conversion.py`) reporting the mutation score.
- **Round trip vs reference:** count the injected faults that a round-trip-only suite
  misses.

### 6.3 RQ3: backend independence
- **Evidence:**
  - the full contract passes unchanged before and after the Phase 5G.1 backend refactor;
  - AST isolation;
  - a test-only fake backend runs the policy with rpy2 absent from `sys.modules`.
- **Extension:** run the contract's applicable subset against other bridges.

### 6.4 RQ4: cost and scientific consequence
- **Scientific equivalence:** 10 OHDSI packages (CodelistGenerator, CohortCharacteristics,
  CohortSurvival, DrugUtilisation, IncidencePrevalence, OmopSketch, omopStudyBuilder,
  PatientProfiles, TreatmentPatterns, visOmopResults). 210 result sets: 203 exact,
  4 within a justified tolerance, 3 reviewed as not validated, 0 failed. Include the
  native-R nondeterminism finding (DrugUtilisation, about 6e-15, R vs R).
- **Performance:** a controlled, interleaved design, fresh processes, bootstrap CIs.
  Report:
  - per-call overhead (about 0.7 ms);
  - conversion throughput (about 35k rows/s to pandas, about 150k rows/s from pandas,
    at 1M rows);
  - peak memory;
  - the session-drift finding that motivated interleaving;
  - **[5G.2 result, if available: the bulk-conversion speed-up at unchanged fidelity]**.
- **The cost of fidelity:** compare against a non-faithful fast path (e.g. rpy2's
  pandas converter) and quantify the trade-off.

### 6.5 Comparative evaluation (to be done; reviewers will expect it)
- Run the backend-independent subset of the contract against:
  - rpy2's default pandas/NumPy converters;
  - reticulate (R → Python);
  - Arrow/Feather round trips.
- **Report:** per-bridge pass, limited or fail counts by category.

## 7. Discussion
- **Generalisation:** the method applies to Julia, MATLAB, Java and Arrow bridges, and to
  database drivers.
- **Specification as documentation:** the generated matrix prevents drift and gives users
  a readable statement of guarantees.
- **Refusal vs convenience:** the usability cost of refusals, and mitigations
  (informative errors, typed constructors).
- **Implications for health-data research:** silent date, ID (integer64) or missing-value
  corruption propagates into cohort definitions and incidence estimates.

## 8. Threats to validity
- **The contract is the authors' own specification.** Mitigation: native-R oracles,
  public review, fault injection.
- **Coverage:**
  - single machine and OS (macOS arm64);
  - Linux and Windows pending CI;
  - two cases not yet validated (non-UTF-8 locales, PostgreSQL).
- **Synthetic and demonstration data** (GiBleed, omock); no institutional data.
- **The tolerances in the scientific equivalence** are justified per result set but are
  judgement calls.
- **Performance:** one machine; drift between sessions, mitigated by interleaving.

## 9. Conclusion
- **Summary:** silent loss is real and diverse; a reference-based executable contract
  detects and documents it, independently of the bridge implementation; fidelity can
  coexist with acceptable performance and scientific equivalence.

## Artefacts and reproducibility
- **The repository:**
  - `tests/conversion_contract.py` and `tests/test_conversion_contract.py`;
  - `docs/conversion-compatibility.md`;
  - the CI workflow and JSON report;
  - `validation/` (10 benchmarks and the performance framework);
  - the evidence archives with SHA-256 checksums;
  - the locked R environment;
  - `docs/reproducing.md`.
- **Archiving:** Zenodo DOIs for the code version and the evidence archive.

## Figures and tables (planned)
1. Architecture: public API → policy → backend contract → R.
2. The fidelity taxonomy with examples.
3. The anatomy of a contract declaration and the generated matrix row.
4. Table: the loss-mode catalogue with origin and resolution.
5. Table or heat map: contract status by category, and later by bridge (comparative).
6. Fault-injection detection matrix (fault × detecting cases).
7. Scientific equivalence per package (exact, equivalent, not validated).
8. Performance: overhead and throughput with CIs, and the session-drift illustration.

## Work remaining before drafting
- [ ] Comparative evaluation (rpy2 default converters, reticulate, Arrow).
- [ ] Systematic mutation testing of `conversion.py` (mutation score).
- [ ] Linux and Windows contract runs (needs CI approval).
- [ ] Phase 5G.1 performance results; optionally the 5G.2 optimisation.
- [ ] A literature review (bridges, differential testing, research-software
      reproducibility).
- [ ] Decide on authorship, venue and whether this is standalone or a section of an
      OMOPBridge paper.

---

## Related work and references (initial web search, 2026-12-06)

Found by a web search, not a systematic review. Only abstracts and excerpts were read:
verify every entry against the full text before citing. A systematic search (Google
Scholar, ACM DL, IEEE Xplore, PubMed, with snowballing) is still to do.

**Positioning:** prior work either documents cross-language bugs after the fact (software
engineering), benchmarks conversion within one domain (single-cell), or ports algorithms
and validates the results (r2py, Truecell). This work specifies and continuously verifies
conversion fidelity for a general in-process bridge, against native-R oracles, and links
it to the equivalence of epidemiological results.

### 1. Conversion fidelity within a domain (nearest neighbours)
- *Benchmarking single-cell format conversion tools reveals interoperability gaps and
  introduces CrossCell for reliable cross-ecosystem data exchange.* BMC Genomics, 2026.
  Type preservation and bit-identical data across R ↔ Python single-cell formats; type
  degradation at FFI boundaries. https://link.springer.com/article/10.1186/s12864-026-13198-5
- *r2py: AI-Assisted Conversion of R Statistical Packages to Python.* arXiv, 2026. Ports R
  packages and validates them numerically against R (rpy2 for the reference values); the
  opposite strategy to running R's original code. https://arxiv.org/html/2608.16911v1

### 2. Cross-language bugs (software engineering)
- *Dissecting Real-World Cross-Language Bugs.* ACM TOSEM. 400 bugs in Python–C and Java–C
  projects; type conversion at FFI call sites. https://dl.acm.org/doi/10.1145/3715777
- *Understanding Resolution of Multi-Language Bugs: An Empirical Study on Apache Projects.*
  arXiv. https://arxiv.org/pdf/2307.01970
- *A Comprehensive Study of Native Code Bugs in Python Applications.* arXiv.
  https://arxiv.org/pdf/2608.29851
- *Multi-Lingual Development & Programming Languages Interoperability: An Empirical Study.*
  arXiv. https://arxiv.org/pdf/2411.08388
- *An Empirical Study of Cross-Language Interoperability in Replicated Data Systems.* arXiv.
  https://arxiv.org/html/2511.22010v1

### 3. Differential testing and serialisation loss
- Differential testing of Dart JSON deserialisation (silent data loss in json_serializable
  and built_value). Portfolio page only: **locate the underlying paper before citing.**
  https://ziyadmansy.github.io/
- Eddelbuettel et al. *RProtoBuf: Efficient Cross-Language Data Serialization in R.* Type
  and precision loss; R's lack of a native 64-bit integer.
  http://cran.r-project.org/web/packages/RProtoBuf/vignettes/RProtoBuf-paper.pdf

### 4. R vs Python result discrepancies (reproducibility framing)
- *Hidden Decisions in Statistical Software: How Default Settings and Implementation
  Choices Undermine Reproducibility.* The American Statistician, 2026.
  https://www.deepdyve.com/lp/taylor-francis/hidden-decisions-in-statistical-software-how-default-settings-and-wtK5cHiQay
- Nonparametric analyses across SPSS, SAS, Stata and R. Behavior Research Methods, 2023.
  https://link.springer.com/content/pdf/10.3758/s13428-022-01932-2.pdf
- *Comparing programming languages for data analytics: Accuracy of estimation in Python
  and R.* WIREs Data Mining and Knowledge Discovery, 2024.
  https://researchwith.montclair.edu/en/publications/comparing-programming-languages-for-data-analytics-accuracy-of-es/
- *Truecell reproduces R Seurat's single-cell analysis outputs natively in the Python
  ecosystem.* arXiv, 2026. Discrepancies traced to properties of the R reference.
  https://arxiv.org/pdf/2610.10482
- Cross-language reproducibility (R vs NumPy random-number generators), pilotr
  documentation. https://cran.r-universe.dev/pilotr/doc/cross-language.html

### 5. OHDSI / HADES context
- *Health-Analytics Data to Evidence Suite (HADES): Open-Source Software for Observational
  Research.*
  https://escholarship.org/content/qt5kr0s8zd/qt5kr0s8zd_noSplash_659663bb6534f4ddb5dccdbb6298658e.pdf
- `ohdsi-atlas-client`: aligned Python and R clients for ATLAS/WebAPI 3.0 (API parity with
  a documented gap list; no result-equivalence study). https://github.com/azimov/ohdsi-atlas-client

### 6. Bridges and practitioner sources (background)
- reticulate: Interface to Python (type-conversion table). https://rstudio.github.io/reticulate/
- *A Comprehensive Guide to Combining R and Python code for Data Science, Machine Learning
  and Reinforcement Learning.* arXiv, 2024. https://arxiv.org/pdf/2407.14695
- Hrovatin, *From R to Python with minimal baggage* (blog). https://hrovatin.github.io/posts/r_python/
