"""benchmark-vision: lightweight vLLM benchmark auto-capture & tuning-path visualization.

Keep this module import-cost free: the auto-hook imports it in every Python
interpreter (via ``benchvision_dump_hook.pth``), so this file must stay
dependency-free and do no work at import time.

``__version__`` is resolved lazily (PEP 562) because
``importlib.metadata.version()`` costs ~25ms per interpreter start — far too
much to pay in every process on the machine just to know the version.
"""

__all__ = ["__version__"]


def __getattr__(name: str):
    if name == "__version__":
        try:
            from importlib.metadata import version as _v

            value = _v("benchvision-dump")
        except Exception:
            value = "0.0.0"
        globals()["__version__"] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")