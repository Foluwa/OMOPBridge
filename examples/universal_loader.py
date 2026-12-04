"""Universal loader acceptance contract (plan section 3). Run: python examples/universal_loader.py"""
import pandas as pd

from omopbridge import PackageNotFoundError, import_package, r

stats = import_package("stats")
test = stats.t_test(x=[23, 25, 28, 30], y=[20, 22, 24, 26])
print(test)

df = pd.DataFrame({"age": [25, 35, 45, 55], "weight": [65, 72, 80, 85]})
model = stats.lm(formula=r.formula("weight ~ age"), data=df)
coefficients = stats.coef(model)
print(model.classes, dict(zip(coefficients.names, coefficients.to_python())))

# Same loader, no package-specific wrapper:
survival = import_package("survival")
print(survival, len(survival.list_functions()), "functions")
try:
    cc = import_package("CDMConnector")
    print(cc, cc.describe("generateConceptCohortSet")["parameters"])
except PackageNotFoundError as exc:
    print("optional OMOP package not installed:", exc)
