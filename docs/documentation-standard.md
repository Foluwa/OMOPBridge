# Writing documentation for OMOPBridge

This page is for anyone who adds or changes a function. The text you write in a *docstring* (the
quoted text under `def` or `class`) is what people see with `help()`, and what the website will
show. You write it once, in the code.

We use the [NumPy docstring style](https://numpydoc.readthedocs.io/en/latest/format.html).

## Functions

Start with one sentence saying what the function does. Then add only the sections that apply.

```python
def mean_age(people, weights=None):
    """Average age of a group of people.

    Parameters
    ----------
    people : RObject
        A data frame with an ``age`` column.
    weights : list of float, optional
        One weight per person. By default everyone counts equally.

    Returns
    -------
    float
        The average, in years.

    Raises
    ------
    RExecutionError
        If R cannot find the ``age`` column.

    Examples
    --------
    >>> mean_age(cohort)  # doctest: +SKIP
    """
```

| Section | Use it for |
|---|---|
| Parameters | every argument: its type, what it means, and what happens if it is left out |
| Returns, or Yields | what comes back, and whether it is an R object or a Python value |
| Raises, Warns | errors and warnings a user could meet, and when |
| Warnings | anything that could harm results or crash Python |
| Notes | limits and background |
| See Also | related functions |
| References | a method or standard being followed |
| Examples | a short example |

Leave a section out rather than writing it empty. Describe what the code does today, not what is
planned. If the function already has good text, keep it and add the sections around it.

## Classes and properties

- Describe the constructor's arguments in the **class** docstring. Leave `__init__` without one.
- List the values a user can read under **Attributes**. Do not add a Methods section: the website
  lists methods itself.
- A simple property needs one line. Say so if reading it does real work, such as starting R.

## Examples

Most examples need R, so mark each line `# doctest: +SKIP`. That stops documentation tools running it.
It also means **nothing checks it**, so run the example yourself before adding it.

Use public functions, and synthetic data only. Leave out passwords, personal folders and real patients.

Import each R package on its own line, and name the variable after the package in full, in snake_case:

```python
cohort_constructor = import_package("CohortConstructor")
patient_profiles = import_package("PatientProfiles")
dplyr = import_package("dplyr")
```

Keep names that are already short (`dplyr`, `dbplyr`, `ggplot2`, `gt`, `omock`, `base`, `omopgenerics`,
`DBI`). Avoid abbreviations such as `cc`, `cg` or `pp`. Keep R's own function and argument names, so the
code reads like the R version. This is how we write examples; users can name things as they like.

## Saying it once

Put long explanations in one place and link to them. These already have a home:

| Topic | Where |
|---|---|
| Converting values between R and Python | [conversion-compatibility.md](validation/conversion-compatibility.md) |
| Independent R sessions, stopping work, database queries that continue | [ADR 0014](decisions/0014-rsession.md) |
| Java and reticulate | [ADR 0013](decisions/0013-jvm-and-reticulate-boundaries.md) |
| Errors and warnings from R | [r-eval-condition-capture.md](validation/reports/r-eval-condition-capture.md) |

Write names in plain code style (``` ``import_package`` ```), not `:func:` or `:class:`, which some website
tools show as raw text. List closely related functions under **See Also**.

## R functions

We do not document R packages. `help(dplyr.filter)` shows R's own help page, which always matches the
version installed. Don't copy R documentation here.

## Adding something public

A name in `omopbridge.__all__` is a promise to users. Before adding one, check that it has:

- [ ] a docstring with every argument, the return value and the likely errors;
- [ ] an example you have run;
- [ ] its important limits;
- [ ] a name without a leading underscore, only if people are meant to use it.
