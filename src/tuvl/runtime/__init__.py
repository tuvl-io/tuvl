"""tuvl 2.0 durable runtime: run records, journal, queue, runner (spec §14)."""


def __getattr__(name: str) -> object:
    if name in ("BundleRuntime", "PreparedBundle", "RunningBundle", "RuntimeContext"):
        from tuvl.bundle import runtime

        return getattr(runtime, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
