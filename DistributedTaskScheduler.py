import heapq
import multiprocessing as mp
import threading
import time
import uuid
from enum import Enum
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Set, List


# =========================
# Core domain
# =========================


class TaskStatus(Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


class TaskPriority(Enum):
    LOW = 1
    NORMAL = 5
    HIGH = 10


_task_counter = 0


@dataclass
class Task:
    """Represents one unit of work."""

    func: Callable
    args: tuple = ()
    kwargs: dict = field(default_factory=dict)
    priority: TaskPriority = TaskPriority.NORMAL
    dependencies: Set[str] = field(default_factory=set)
    max_retries: int = 3
    timeout: Optional[float] = None  # hard per-task timeout, enforced inside worker

    # Auto-generated / runtime
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    status: TaskStatus = TaskStatus.PENDING
    result: Any = None
    error: Optional[str] = None
    retry_count: int = 0
    sort_index: int = field(init=False, repr=False)

    def __post_init__(self):
        global _task_counter
        self.sort_index = _task_counter
        _task_counter += 1

    def __lt__(self, other):
        # Higher priority first, then deterministic tiebreaker.
        if self.priority.value != other.priority.value:
            return self.priority.value > other.priority.value
        # to maintain the order in which they were created
        return self.sort_index < other.sort_index

    def can_execute(self, completed_tasks: Set[str]) -> bool:
        return self.dependencies.issubset(completed_tasks)

    def should_retry(self) -> bool:
        return self.retry_count < self.max_retries


# =========================
# Task queue with deps
# =========================


class TaskQueue:
    """Holds all tasks, manages priority and dependency release."""

    def __init__(self):
        self._lock = threading.RLock()
        self._ready_queue: List[Task] = []
        self._waiting_tasks: Dict[str, Task] = {}
        self._all_tasks: Dict[str, Task] = {}
        self._completed_tasks: Set[str] = set()
        self._dependents: Dict[str, Set[str]] = {}

    def add_task(self, task: Task) -> bool:
        with self._lock:
            if task.id in self._all_tasks:
                return False

            self._all_tasks[task.id] = task

            if task.can_execute(self._completed_tasks):
                heapq.heappush(self._ready_queue, task)
                print(f"[QUEUE] Task {task.id} ready with priority {task.priority.name}")
            else:
                self._waiting_tasks[task.id] = task
                print(f"[QUEUE] Task {task.id} waiting for deps {task.dependencies}")
                for dep_id in task.dependencies:
                    if dep_id not in self._dependents:
                        self._dependents[dep_id] = set()
                    self._dependents[dep_id].add(task.id)
            return True

    def get_next_task(self) -> Optional[Task]:
        with self._lock:
            while self._ready_queue:
                task = heapq.heappop(self._ready_queue)
                if task.status == TaskStatus.PENDING:
                    return task
            return None

    def complete_task(
        self, task_id: str, success: bool = True, is_timeout: bool = False
    ):
        """Mark task as finished; on failure optionally requeue if retry is allowed."""
        with self._lock:
            if task_id not in self._all_tasks:
                return
            task = self._all_tasks[task_id]

            if success:
                task.status = TaskStatus.COMPLETED
                self._completed_tasks.add(task_id)
                self._resolve_dependencies(task_id)
            else:
                # Timeout is a terminal state (do not retry automatically unless you want to)
                if is_timeout:
                    task.status = TaskStatus.TIMEOUT
                    return
                # Non-timeout failures can retry
                if task.should_retry():
                    task.retry_count += 1
                    task.status = TaskStatus.PENDING
                    if task.can_execute(self._completed_tasks):
                        heapq.heappush(self._ready_queue, task)
                    else:
                        self._waiting_tasks[task.id] = task
                else:
                    task.status = TaskStatus.FAILED

    def requeue_as_pending(self, task_id: str):
        """Used when a worker dies with a running task: put it back if retry allowed."""
        with self._lock:
            t = self._all_tasks.get(task_id)
            if not t or t.status not in (TaskStatus.RUNNING, TaskStatus.PENDING):
                return
            # Move back to pending (do not automatically increment retry here;
            # it will retry when dispatched and fails again if needed).
            t.status = TaskStatus.PENDING
            if t.can_execute(self._completed_tasks):
                heapq.heappush(self._ready_queue, t)
            else:
                self._waiting_tasks[t.id] = t

    def cancel_task(self, task_id: str) -> bool:
        with self._lock:
            if task_id in self._all_tasks:
                task = self._all_tasks[task_id]
                # Only truly effective if not yet running
                task.status = TaskStatus.CANCELLED
                self._waiting_tasks.pop(task_id, None)
                return True
            return False

    def get_task(self, task_id: str) -> Optional[Task]:
        with self._lock:
            return self._all_tasks.get(task_id)

    def _resolve_dependencies(self, completed_task_id: str):
        dependent_ids = self._dependents.pop(completed_task_id, set())
        for dep_id in dependent_ids:
            if dep_id in self._waiting_tasks:
                task = self._waiting_tasks[dep_id]
                if task.can_execute(self._completed_tasks):
                    del self._waiting_tasks[dep_id]
                    heapq.heappush(self._ready_queue, task)

    def get_stats(self) -> Dict[str, int]:
        with self._lock:
            stats = {
                "ready": len(self._ready_queue),
                "waiting": len(self._waiting_tasks),
            }
            status_counts = {}
            for task in self._all_tasks.values():
                status_counts[task.status.value] = (
                    status_counts.get(task.status.value, 0) + 1
                )
            stats.update(status_counts)
            return stats


# =========================
# Worker side execution
# =========================


def _exec_callable(func: Callable, args: tuple, kwargs: dict, outq: mp.Queue):
    """
    Execute the callable in a dedicated process and send back result or error.
    This function must be top-level (picklable).
    """
    try:
        res = func(*args, **kwargs)
        outq.put(("ok", res))
    except Exception as e:
        outq.put(("err", repr(e)))


def worker_process(task_queue: mp.Queue, result_queue: mp.Queue, worker_id: str):
    """
    Worker main loop:
      - Pull a Task from task_queue
      - Run it in a dedicated child process to enforce per-task timeout
      - Report started/completed to result_queue
    """
    try:
        while True:
            try:
                task: Optional[Task] = task_queue.get(timeout=1.0)
            except Exception:
                continue

            if task is None:
                break

            # Notify that this task started on this worker
            print(f"[WORKER-{worker_id}] Received task {task.id} ({task.func.__name__})")
            result_queue.put(("task_started", worker_id, task.id))

            start_time = time.time()
            outq: mp.Queue = mp.Queue()
            p = mp.Process(
                target=_exec_callable,
                args=(task.func, task.args, task.kwargs, outq),
                daemon=True,
            )
            p.start()

            timed_out = False
            try:
                if task.timeout is not None:
                    p.join(task.timeout)
                    if p.is_alive():
                        # Hard timeout: kill the task’s subprocess
                        p.terminate()
                        p.join()
                        timed_out = True
                else:
                    p.join()  # wait indefinitely
            except Exception:
                # Any unexpected error → ensure process is cleaned up
                if p.is_alive():
                    p.terminate()
                    p.join()
                # Treat as failure
                result_queue.put(
                    (
                        "task_completed",
                        worker_id,
                        {
                            "task_id": task.id,
                            "success": False,
                            "error": "Worker join error",
                            "execution_time": time.time() - start_time,
                        },
                    )
                )
                continue

            exec_time = time.time() - start_time

            if timed_out:
                result_queue.put(
                    (
                        "task_completed",
                        worker_id,
                        {
                            "task_id": task.id,
                            "success": False,
                            "is_timeout": True,
                            "execution_time": exec_time,
                        },
                    )
                )
                continue

            # Collect callable result
            try:
                status, payload = outq.get_nowait()
            except Exception:
                status, payload = ("err", "No result from child process")

            if status == "ok":
                result_queue.put(
                    (
                        "task_completed",
                        worker_id,
                        {
                            "task_id": task.id,
                            "success": True,
                            "result": payload,
                            "execution_time": exec_time,
                        },
                    )
                )
                print(f"[WORKER-{worker_id}] Finished task {task.id} -> success={status == 'ok'}")
            else:
                result_queue.put(
                    (
                        "task_completed",
                        worker_id,
                        {
                            "task_id": task.id,
                            "success": False,
                            "error": payload,
                            "execution_time": exec_time,
                        },
                    )
                )

    except KeyboardInterrupt:
        pass
    finally:
        # Signal worker stopped so scheduler can clean up and possibly requeue tasks
        result_queue.put(("worker_stopped", worker_id, None))


# =========================
# Scheduler
# =========================


class TaskScheduler:
    """
    Distributed scheduler:
      - Multiprocess worker pool with per-task hard timeout.
      - Priority queue and dependency release.
      - In-flight tracking to requeue tasks if a worker dies.
      - Dynamic scaling (best-effort).
    """

    def __init__(self, min_workers: int = 1, max_workers: int = 4):
        self.min_workers = min_workers
        self.max_workers = max_workers
        self.task_queue = TaskQueue()

        self.workers: Dict[str, mp.Process] = {}
        self.work_queue: mp.Queue = mp.Queue()
        self.result_queue: mp.Queue = mp.Queue()

        self._running = False
        self._stop_event = threading.Event()

        self._result_handler_thread: Optional[threading.Thread] = None
        self._monitor_thread: Optional[threading.Thread] = None
        self._dispatcher_thread: Optional[threading.Thread] = None

        # Stats
        self.stats = {
            "submitted": 0,
            "completed": 0,
            "failed": 0,
            "timeouts": 0,
            "start_time": None,
        }

        # In-flight mapping: task_id -> worker_id
        self._inflight: Dict[str, str] = {}

    # ----- lifecycle -----
    def start(self):
        if self._running:
            return
        self._running = True
        self._stop_event.clear()
        self.stats["start_time"] = time.time()

        for _ in range(self.min_workers):
            self._add_worker()

        self._result_handler_thread = threading.Thread(
            target=self._handle_results, daemon=True
        )
        self._monitor_thread = threading.Thread(
            target=self._monitor_workers, daemon=True
        )
        self._dispatcher_thread = threading.Thread(
            target=self._dispatch_tasks, daemon=True
        )

        self._result_handler_thread.start()
        self._monitor_thread.start()
        self._dispatcher_thread.start()

    def stop(self):
        if not self._running:
            return
        self._running = False
        self._stop_event.set()

        # Ask workers to stop
        for _ in self.workers:
            self.work_queue.put(None)

        # Join workers
        for proc in self.workers.values():
            proc.join(timeout=2.0)
            if proc.is_alive():
                proc.terminate()
        self.workers.clear()

    # ----- submission / control -----
    def submit_task(
        self,
        func: Callable,
        args: tuple = (),
        kwargs: dict = None,
        priority: TaskPriority = TaskPriority.NORMAL,
        dependencies: Set[str] = None,
        timeout: Optional[float] = None,
        max_retries: int = 3,
    ) -> str:
        t = Task(
            func=func,
            args=args,
            kwargs=kwargs or {},
            priority=priority,
            dependencies=dependencies or set(),
            max_retries=max_retries,
            timeout=timeout,
        )
        if self.task_queue.add_task(t):
            self.stats["submitted"] += 1
            print(f"[SUBMIT] Task {t.id} ({t.func.__name__}) with priority {t.priority.name} submitted.")
            return t.id
        raise ValueError(f"Task {t.id} already exists")

    def cancel_task(self, task_id: str) -> bool:
        # Effective for pending/waiting tasks; running tasks cannot be killed without IPC protocol.
        return self.task_queue.cancel_task(task_id)

    def scale_workers(self, target_count: int) -> bool:
        target_count = max(self.min_workers, min(target_count, self.max_workers))
        current = len(self.workers)
        if target_count > current:
            for _ in range(target_count - current):
                self._add_worker()
        elif target_count < current:
            # best-effort: send stop signals; specific worker selection is not deterministic
            for _ in range(current - target_count):
                self._remove_one_worker()
        return True

    def get_task_status(self, task_id: str) -> Optional[TaskStatus]:
        t = self.task_queue.get_task(task_id)
        return t.status if t else None

    def get_task_result(self, task_id: str, timeout: float = 30.0) -> Any:
        end = time.time() + timeout
        while time.time() < end:
            t = self.task_queue.get_task(task_id)
            if not t:
                raise ValueError(f"Task {task_id} not found")
            if t.status == TaskStatus.COMPLETED:
                return t.result
            if t.status in (
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
                TaskStatus.TIMEOUT,
            ):
                raise RuntimeError(f"Task {task_id} {t.status.value}: {t.error}")
            time.sleep(0.05)
        raise TimeoutError(f"Task {task_id} did not complete within {timeout} seconds")

    def get_statistics(self) -> Dict[str, Any]:
        queue_stats = self.task_queue.get_stats()
        uptime = (
            time.time() - self.stats["start_time"] if self.stats["start_time"] else 0.0
        )
        return {
            "workers": len(self.workers),
            "uptime": uptime,
            "submitted": self.stats["submitted"],
            "completed": self.stats["completed"],
            "failed": self.stats["failed"],
            "timeouts": self.stats["timeouts"],
            "queue": queue_stats,
            "throughput": self.stats["completed"] / max(uptime, 1.0),
            "success_rate": self.stats["completed"] / max(self.stats["submitted"], 1),
        }

    # ----- internals -----
    def _add_worker(self) -> bool:
        if len(self.workers) >= self.max_workers:
            return False
        wid = f"worker-{uuid.uuid4().hex[:8]}"
        p = mp.Process(
            target=worker_process,
            args=(self.work_queue, self.result_queue, wid),
            name=wid,
        )
        p.start()
        self.workers[wid] = p
        return True

    def _remove_one_worker(self) -> bool:
        if len(self.workers) <= self.min_workers:
            return False
        # Send a poison pill; whichever worker consumes it will exit.
        self.work_queue.put(None)
        return True

    def _monitor_workers(self):
        """Replace dead workers and requeue their in-flight tasks."""
        while not self._stop_event.wait(1.0):
            if not self._running:
                break

            dead = [
                wid for wid, proc in list(self.workers.items()) if not proc.is_alive()
            ]
            for wid in dead:
                # Remove record
                self.workers.pop(wid, None)
                # Requeue tasks owned by this worker (if any)
                self._requeue_lost_tasks_for_worker(wid)
                # Keep minimum pool size
                if len(self.workers) < self.min_workers:
                    self._add_worker()

    def _dispatch_tasks(self):
        """Continuously dispatch PENDING tasks to workers via work_queue."""
        while not self._stop_event.wait(0.05):
            try:
                t = self.task_queue.get_next_task()
                if not t:
                    continue
                if t.status == TaskStatus.CANCELLED:
                    continue
                t.status = TaskStatus.RUNNING
                # We do not yet know which worker will pick it; we will learn it on "task_started"
                print(f"[DISPATCH] Dispatching {t.id} ({t.func.__name__}) with priority {t.priority.name}")
                self.work_queue.put(t)
            except Exception:
                # Avoid crashing dispatch loop
                pass

    def _handle_results(self):
        """Consume results from workers: record starts, completions, and worker stops."""
        while not self._stop_event.wait(0.05):
            try:
                msg = self.result_queue.get_nowait()
            except Exception:
                continue

            try:
                msg_type, worker_id, data = msg
            except Exception:
                continue

            if msg_type == "task_started":
                task_id = data
                # Map task to worker for requeue-on-death
                self._inflight[task_id] = worker_id

            elif msg_type == "task_completed":
                task_id = data["task_id"]
                success = data["success"]
                is_timeout = data.get("is_timeout", False)
                print(f"[RESULT] Task {task_id} completed: success={success}, timeout={is_timeout}")

                # Remove from inflight mapping
                self._inflight.pop(task_id, None)

                task = self.task_queue.get_task(task_id)
                if task:
                    if success:
                        task.result = data.get("result")
                        self.stats["completed"] += 1
                        self.task_queue.complete_task(task_id, success=True)
                    else:
                        if is_timeout:
                            task.error = "Timed out"
                            self.stats["timeouts"] += 1
                            self.stats["failed"] += 1
                            self.task_queue.complete_task(
                                task_id, success=False, is_timeout=True
                            )
                        else:
                            task.error = data.get("error")
                            self.stats["failed"] += 1
                            self.task_queue.complete_task(task_id, success=False)

            elif msg_type == "worker_stopped":
                # Worker exited: clean registry and requeue any in-flight tasks for it
                if worker_id in self.workers:
                    self.workers.pop(worker_id, None)
                self._requeue_lost_tasks_for_worker(worker_id)
                # Keep minimum pool size
                if self._running and len(self.workers) < self.min_workers:
                    self._add_worker()

    def _requeue_lost_tasks_for_worker(self, worker_id: str):
        """Requeue tasks that were running on a dead worker."""
        lost_tids = [
            tid for tid, wid in list(self._inflight.items()) if wid == worker_id
        ]
        for tid in lost_tids:
            self._inflight.pop(tid, None)
            # Move task back to pending so it can be dispatched again
            self.task_queue.requeue_as_pending(tid)

    # Context manager helpers
    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()


# =========================
# Test functions / Demo
# =========================


def compute_square(x):
    time.sleep(0.1)
    return x * x


def failing_task():
    time.sleep(0.1)
    raise ValueError("This task always fails")


def timeout_task():
    time.sleep(3)
    return "Should timeout"


def compute_sum(a, b):
    time.sleep(0.1)
    return a + b


def worker_crash_task():
    # Simulate a hard crash (exits the whole worker process)
    time.sleep(0.1)
    import os

    os._exit(1)


if __name__ == "__main__":
    mp.freeze_support()  # Windows compatibility

    print(
        "=== Distributed Task Scheduler Demo (with hard timeout + inflight recovery) ===\n"
    )
    with TaskScheduler(min_workers=2, max_workers=6) as scheduler:
        print(f"Started scheduler with {len(scheduler.workers)} workers\n")

        # 1) Basic execution with priorities
        ids = []
        for i in range(6):
            ids.append(
                scheduler.submit_task(
                    compute_square,
                    args=(i + 1,),
                    priority=(TaskPriority.HIGH if i % 2 == 0 else TaskPriority.NORMAL),
                )
            )
        results = []
        for tid in ids:
            try:
                results.append(scheduler.get_task_result(tid, timeout=5))
            except Exception as e:
                results.append(f"Error: {e}")
        print("1) Results:", results, "\n")

        # 2) Failure + retries
        print("2) Failure handling...")
        t_fail = scheduler.submit_task(failing_task, max_retries=1)
        time.sleep(1.0)
        try:
            scheduler.get_task_result(t_fail, timeout=3)
            print("Unexpected success")
        except Exception as e:
            print("Expected failure:", e, "\n")

        # 3) Cancellation (pending)
        print("3) Cancellation (pending)...")
        t_cancel = scheduler.submit_task(compute_square, args=(100,))
        cancelled = scheduler.cancel_task(t_cancel)
        print(
            "Cancelled:",
            cancelled,
            "Status:",
            scheduler.get_task_status(t_cancel),
            "\n",
        )

        # 4) Hard timeout
        print("4) Per-task hard timeout...")
        t_timeout = scheduler.submit_task(timeout_task, timeout=1.0)
        time.sleep(2.0)
        print("Timeout status:", scheduler.get_task_status(t_timeout), "\n")

        # 5) Dynamic scaling
        print("5) Dynamic scaling...")
        print("Workers before:", len(scheduler.workers))
        scheduler.scale_workers(4)
        time.sleep(0.5)
        print("Workers after scale up:", len(scheduler.workers))
        scheduler.scale_workers(2)
        time.sleep(0.5)
        print("Workers after scale down:", len(scheduler.workers), "\n")

        # 6) Worker crash recovery (requeue inflight)
        print("6) Worker crash recovery...")
        before = len(scheduler.workers)
        print("Workers before crash:", before)
        t_crash = scheduler.submit_task(worker_crash_task)
        # wait a bit to let it start and crash
        time.sleep(2.0)
        after = len(scheduler.workers)
        print("Workers after crash + auto-replace:", after)
        # Submit another task to verify system is healthy
        t_rec = scheduler.submit_task(compute_square, args=(12,))
        print("Recovery result:", scheduler.get_task_result(t_rec, timeout=5), "\n")

        # 7) Dependencies
        print("7) Dependencies...")
        t_a = scheduler.submit_task(compute_sum, args=(10, 20))
        t_b = scheduler.submit_task(compute_square, args=(0,), dependencies={t_a})
        print("A:", scheduler.get_task_result(t_a, timeout=3))
        print("B:", scheduler.get_task_result(t_b, timeout=3), "\n")

        # 8) Stats
        print("8) Final stats:", scheduler.get_statistics())
