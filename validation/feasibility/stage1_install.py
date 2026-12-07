from omopbridge import Environment
env = Environment("feasibility", isolated=False)
print("library:", env.library.name, "| R", env.r.version)
for pkg in ["tsibble", "fabletools", "fable", "forecast", "parsnip", "recipes", "rsample", "workflows", "yardstick",
            "mlr3", "mlr3learners", "mlr3db"]:
    try:
        res = env.install(pkg)
        print(f"{pkg:14s} OK  {getattr(res, 'version', res)}")
    except Exception as e:
        print(f"{pkg:14s} ERR {type(e).__name__}: {str(e).splitlines()[0][:150]}")
print("installed in env:", sorted(env.installed())[:60])
