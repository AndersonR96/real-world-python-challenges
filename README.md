> **Note:** This code runs on **Python 3.13** and does **not require any external libraries** to execute.  
> Installing `ipdb` is optional but recommended for debugging purposes.


## Memory-Efficient Event Pipeline
**Overview**

This project implements a streaming data pipeline in Python that processes events from a JSON Lines (.jsonl) file using lazy generators.
It reads each line, normalizes data, filters invalid entries, and sends results to a sink — all while keeping constant memory usage (O(1)).

**Pipeline Flow**
```
jsonl_stream → normalize → filter_invalid → project → sink
```

1. jsonl_stream(path) – Reads one JSON object per line.

2. normalize(events) – Ensures standard fields:

        ts: timestamp (ISO-8601 UTC—Coordinated Universal Time; defaults to now)

        source: original event source

        value: coerced to float or None

3. filter_invalid(events) – Removes events with value = None.

4. project(events) – Pass-through stage (placeholder for future transformations).

5. noop_sink(event) – Dummy sink; replace with a database or message queue later.

**Examples of performance**

```
Events:  2466
peak=0.046 MiB

Events:  7398
peak=0.046 MiB

Events:  36990
peak=0.046 MiB

Events:  73980
peak=0.047 MiB
```


## Custom Context Manager for resource management

ResourceManager is a small utility that acquires, tracks, and releases multiple resources with clear lifecycles. It wraps Python’s contextlib.ExitStack to coordinate cleanup, exposes early release, and records metrics (per-resource acquire time, total runtime, and errors). It works with both:

Existing context managers (CM—context manager), e.g., open(...).

Plain acquire/release pairs (e.g., connect/close for a database).

**Design Decision: Why I don’t use @contextmanager / enter_context**

For this exercise I prioritized two goals:

* A clear early-release API: rm.release(name)

* Exactly-once finalization with per-resource logging and metrics

Using `ExitStack.enter_context(cm)` is great when you only need automatic cleanup at the end of the with block, but it doesn’t offer a simple public way to unregister a single context if you want to free it earlier. To support early release safely, I:

Manually enter resources (cm.__enter__() / acquire()).

Register a one-shot finalizer (_finalize_once) via `ExitStack.callback(...)` that performs the real close exactly once—either when you call `release(name)` or when the with block exits.

Keep a dict of finalizers so we can call them early. The finalizer has a guard, so if ExitStack calls it again at exit, it’s a no-op (no double close).

### What we gain

Early release: rm.release(name) closes an individual resource before exiting the block.

Idempotent cleanup: one code path with a guard to prevent double-close.

Observability: straightforward per-resource timing and error logging around release.

### What we lose

The resource’s __exit__ does not receive the real exception triple.
Our finalizer calls cm.__exit__(None, None, None) (i.e., “normal” exit). If a context manager relies on (exc_type, exc, tb) to make decisions (e.g., selectively suppress errors), it won’t see that information here.

The return value of __exit__ (which can suppress exceptions if it returns True) is ignored.
By design, our ResourceManager does not suppress exceptions; it always propagates them after cleanup. This keeps error handling explicit and aligns with “proper cleanup in case of exceptions” plus detailed logging.

## Advanced Meta-Programming

A meta-programming system that declares, enforces, and validates class contracts in Python. It guarantees consistent API (Application Programming Interface) shapes across implementations, catches violations early, and keeps instances safe at runtime.

**What it provides**

* Contract: Declarative spec of required methods (with optional return type and call validator), required attributes (type, default, validator, read-only), and forbidden methods (e.g., __del__).

* ContractMeta: Metaclass that, at class creation time, enforces the contract, injects validated attribute descriptors, wraps required methods, checks for forbidden methods, and registers the class.

* ValidatedAttribute: Descriptor that enforces type, custom validation, defaults, and read-only semantics on attribute assignment.

* validate_method: Decorator automatically applied to required methods to run pre-call validation and verify return types.

* Contracted: Base class that exposes validate() (re-checks instance attributes) and contract_info() (introspection of the active contract).

* ClassRegistry: Global registry listing all contracted classes and their contracts for observability and auditing.

**How it works**

1. Define a Contract with required/forbidden elements.

2. Declare a class as class MyType(Contracted, contract=...).

3. At definition time, the metaclass validates presence of required methods/attributes, rejects forbidden methods (including those inherited through MRO — Method Resolution Order), wraps methods, and registers the class.

4. At runtime, attribute sets and method calls are validated; failures raise clear ValidationErrors.


## Custom Iterator with Lazy Evaluation

A tiny utility for building lazy data pipelines with composable operations that keep memory usage proportional to the output, not the input. It offers the essentials—map, filter, reduce—plus pagination and chunking for real-world streams and large ranges.


**Features**

Lazy evaluation: nothing runs until you iterate or call a terminal operation.

Composable transformations: chain `filter(…).map(…).take(…)` naturally.

Memory-efficient: processes items on demand; memory scales with the resulting page/chunk, not with the whole input.

Pagination & chunking: page slices and fixed-size blocks for streaming use cases.

**Design Notes & Guarantees**

* **Single-pass vs multi-pass:**

    If the source is a generator/iterator, the collection is single-use (once consumed, it is exhausted). If it is a re-iterable (e.g., a list), you can iterate multiple times (each pass recomputes lazily).

* **Space bounds:**

    Transform chains hold at most the current item (constant space).

    `paginate(k).collect()` uses `O(k)`.

    `chunks(k)` uses `O(k)` per emitted chunk.

* **Errors:**

    first() raises StopIteration on empty sequences

    paginate and chunks validate arguments (page_number >= 1, chunk_size > 0).



## Distributed Task Scheduler

A Python-based distributed task scheduling system that distributes work across multiple processes with support for priorities, dependencies, timeouts, retries, dynamic scaling, and worker failure recovery.

This scheduler coordinates multiple worker processes using multiprocessing, assigning tasks through a shared work queue.
It supports:

Task Priorities: Tasks are ordered by priority and execution time.

Dependencies: Tasks execute only when their prerequisites are completed.

Timeouts: Each task runs in an isolated subprocess with enforced time limits.

Retries: Failed tasks can be retried up to a configurable limit.

Dynamic Scaling: Workers can be added or removed at runtime.

Worker Recovery: If a worker crashes, its running tasks are automatically requeued.

Monitoring: Real-time statistics include throughput, success rate, and queue status.

**Core Components** 

TaskQueue: Maintains all tasks, their states, priorities, and dependencies.

Worker Process: Executes tasks in isolated subprocesses with timeout enforcement.

TaskScheduler: Manages worker pool lifecycle, dispatching, results, and failure recovery.