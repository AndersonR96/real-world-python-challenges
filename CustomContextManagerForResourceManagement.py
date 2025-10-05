from __future__ import annotations

import logging
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Callable, Dict, Optional, TypeVar

T = TypeVar("T")


# Metrics model
@dataclass
class Metrics:
    started_at: float = field(default_factory=time.perf_counter)
    finished_at: Optional[float] = None
    acquire_seconds: Dict[str, float] = field(default_factory=dict)
    errors: Dict[str, str] = field(default_factory=dict)

    @property
    def total_seconds(self) -> Optional[float]:
        return (
            None if self.finished_at is None else (self.finished_at - self.started_at)
        )


# ResourceManager
class ResourceManager:
    """
    Manage multiple resources.

    API:
      - add_cm(name, cm): enter an existing context manager (e.g., open(...)).
      - add_pair(name, acquire, release): register an acquire/release pair.
      - acquire_cm / acquire_pair: friendly aliases for add_cm / add_pair.
      - release(name): **explicitly release** a single resource early if needed.
      - __getitem__(name): retrieve an acquired resource.
    """

    def __init__(self, logger: Optional[logging.Logger] = None) -> None:
        self._stack = ExitStack()
        self._resources: Dict[str, Any] = {}
        self._finalizers: Dict[str, Callable[[], None]] = {}
        self.metrics = Metrics()
        self.log = logger or logging.getLogger("ResourceManager")

    def __enter__(self) -> "ResourceManager":
        self.log.debug("ResourceManager enter")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        # Close all resources (ExitStack handles exceptions during cleanup).
        self._stack.close()
        self.metrics.finished_at = time.perf_counter()
        if exc:
            self.log.exception("Exiting with exception; all resources cleaned up")
        else:
            self.log.debug("Exiting normally; all resources cleaned up")
        # Optionally, emit a metrics summary
        self.log.info(
            "RM metrics: total=%.3fs, per_resource=%s, errors=%s",
            self.metrics.total_seconds or 0.0,
            {k: round(v, 3) for k, v in self.metrics.acquire_seconds.items()},
            self.metrics.errors,
        )
        # Returning None propagates exceptions
        return None

    # Acquisition helpers
    def add_cm(self, name: str, cm: Any) -> Any:
        """
        Acquire using an *existing context manager* instance.

        Example: rm.add_cm("f", open("foo.txt", "w"))
        Returns the acquired resource (e.g., the file object).
        """
        self.log.debug("Acquiring '%s' via add_cm", name)
        t0 = time.perf_counter()
        try:
            # Manually enter the CM so we can build a one-shot finalizer we can also call early.
            res = cm.__enter__()

            def _finalize_once(
                called=[False],
            ):  # default-mutable to hold state; simple and local
                if not called[0]:
                    called[0] = True
                    try:
                        cm.__exit__(None, None, None)
                    except Exception as e:
                        self.log.warning("Error during '%s' finalizer: %r", name, e)

            # Register finalizer both in our dict and in ExitStack (for auto-cleanup on exit)
            self._finalizers[name] = _finalize_once
            self._stack.callback(_finalize_once)

            dt = time.perf_counter() - t0
            self.metrics.acquire_seconds[name] = dt
            self._resources[name] = res
            self.log.info("Acquired '%s' in %.3fs", name, dt)
            return res
        except Exception as e:
            self.metrics.errors[name] = repr(e)
            self.log.exception("Failed to acquire '%s'", name)
            raise

    def add_pair(
        self, name: str, acquire: Callable[[], T], release: Callable[[T], None]
    ) -> T:
        """
        Acquire using an acquire/release pair.

        We create a one-shot finalizer that we can also invoke early via release(name).
        Returns the acquired resource.
        """
        self.log.debug("Acquiring '%s' via add_pair", name)
        t0 = time.perf_counter()
        try:
            res = acquire()

            def _finalize_once(called=[False], _res=res):
                if not called[0]:
                    called[0] = True
                    try:
                        release(_res)
                    except Exception as e:
                        self.log.warning("Error during '%s' finalizer: %r", name, e)

            self._finalizers[name] = _finalize_once
            self._stack.callback(_finalize_once)

            dt = time.perf_counter() - t0
            self.metrics.acquire_seconds[name] = dt
            self._resources[name] = res
            self.log.info("Acquired '%s' in %.3fs", name, dt)

            # Raise an exception to see error metrics
            # raise RuntimeError("boom")

            return res
        except Exception as e:
            self.metrics.errors[name] = repr(e)
            self.log.exception("Failed to acquire '%s'", name)
            raise

    def __getitem__(self, name: str) -> Any:
        return self._resources[name]

    def get(self, name: str, default: Any = None) -> Any:
        return self._resources.get(name, default)

    # Explicit early release
    def release(self, name: str) -> None:
        """Release a single resource early. Safe to call once; subsequent calls no-op.
        The resource will not be released again on manager exit.
        """
        fn = self._finalizers.get(name)
        if not fn:
            self.log.debug(
                "release('%s'): no finalizer (already released or unknown)", name
            )
            self._resources.pop(name, None)
            return
        # Call once; subsequent ExitStack close will no-op due to guard.
        fn()
        self._finalizers.pop(name, None)
        self._resources.pop(name, None)
        self.log.info("Released '%s' early", name)


# Dummy resources for demo
class DummyDB:
    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.opened_at = datetime.now(UTC)
        self.closed = False

    @classmethod
    def connect(cls, dsn: str) -> "DummyDB":
        time.sleep(0.05)  # simulate connection delay
        return cls(dsn)

    def close(self) -> None:
        self.closed = True


class DummyAPI:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.opened_at = datetime.now(UTC)
        self.closed = False

    def open(self) -> "DummyAPI":
        time.sleep(0.02)
        return self

    def close(self) -> None:
        self.closed = True

    # Make it a real context manager too (to demo add_cm)
    def __enter__(self) -> "DummyAPI":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()


#  Demo
if __name__ == "__main__":
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # Top‑level manager
    with ResourceManager() as rm:
        # acquire via pair (db)
        db = rm.add_pair(
            "db",
            acquire=lambda: DummyDB.connect("db://local"),
            release=lambda c: c.close(),
        )
        # acquire via existing CM (api)
        api = rm.add_cm("api", DummyAPI("https://api.example.com"))

        # Early release example: close API before DB
        rm.release("api")

        # import ipdb
        # ipdb.set_trace()

        # Nested manager (independent): demonstrates nested context managers
        with ResourceManager() as sub:
            f = sub.add_cm("tmp", open("demo.txt", "w", encoding="utf-8"))
            f.write("hello from nested manager")

        # Raise an exception to see cleanup behavior
        # raise RuntimeError("boom")

    print("Metrics summary:")
    print(
        {
            "total_seconds": round(rm.metrics.total_seconds or 0.0, 3),
            "acquire_seconds": {
                k: round(v, 3) for k, v in rm.metrics.acquire_seconds.items()
            },
            "errors": rm.metrics.errors,
        }
    )
