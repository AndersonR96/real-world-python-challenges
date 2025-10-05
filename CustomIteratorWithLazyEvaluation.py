from typing import Iterable, Iterator, Callable, List, TypeVar, Generic
from functools import reduce
import itertools


T = TypeVar("T")
U = TypeVar("U")


class LazyCollection(Generic[T]):
    """A simple lazy collection that defers computation until needed."""

    def __init__(self, source: Iterable[T]):
        self._source = source

    def __iter__(self) -> Iterator[T]:
        """Make the collection iterable."""
        return iter(self._source)

    # Transformation operations (return new LazyCollection)

    def map(self, func: Callable[[T], U]) -> "LazyCollection[U]":
        """Apply a function to each element lazily."""
        return LazyCollection(map(func, self._source))

    def filter(self, predicate: Callable[[T], bool]) -> "LazyCollection[T]":
        """Filter elements based on a predicate lazily."""
        return LazyCollection(filter(predicate, self._source))

    def take(self, n: int) -> "LazyCollection[T]":
        """Take the first n elements lazily."""
        return LazyCollection(itertools.islice(self._source, n))

    def skip(self, n: int) -> "LazyCollection[T]":
        """Skip the first n elements lazily."""
        return LazyCollection(itertools.islice(self._source, n, None))

    # Terminal operations (execute the lazy chain)

    def collect(self) -> List[T]:
        """Collect all elements into a list."""
        return list(self)

    def reduce(self, func: Callable[[T, T], T], initial: T = None) -> T:
        """Reduce the collection to a single value."""
        if initial is not None:
            return reduce(func, self, initial)
        return reduce(func, self)

    def count(self) -> int:
        """Count the number of elements."""
        return sum(1 for _ in self)

    def sum(self) -> T:
        """Sum all elements."""
        return sum(self)

    def first(self) -> T:
        """Get the first element."""
        return next(iter(self))

    def any(self, predicate: Callable[[T], bool] = None) -> bool:
        """Check if any element satisfies the predicate."""
        if predicate is None:
            return any(self)
        return any(predicate(item) for item in self)

    def all(self, predicate: Callable[[T], bool] = None) -> bool:
        """Check if all elements satisfy the predicate."""
        if predicate is None:
            return all(self)
        return all(predicate(item) for item in self)

    # Pagination and chunking methods

    def paginate(self, page_size: int, page_number: int = 1) -> "LazyCollection[T]":
        """Get a specific page of results."""
        if page_number < 1:
            raise ValueError("Page number must be >= 1")

        skip_count = (page_number - 1) * page_size
        return self.skip(skip_count).take(page_size)

    def chunks(self, chunk_size: int) -> "LazyCollection[List[T]]":
        """Split the collection into chunks of specified size."""
        if chunk_size <= 0:
            raise ValueError("Chunk size must be > 0")

        def chunk_generator():
            iterator = iter(self)
            while True:
                chunk = list(itertools.islice(iterator, chunk_size))
                if not chunk:
                    break
                yield chunk

        return LazyCollection(chunk_generator())


def from_iterable(iterable: Iterable[T]) -> LazyCollection[T]:
    """Create a LazyCollection from any iterable."""
    return LazyCollection(iterable)


def range_lazy(start: int, end: int = None, step: int = 1) -> LazyCollection[int]:
    """Create a lazy range collection."""
    if end is None:
        end = start
        start = 0
    return LazyCollection(range(start, end, step))


# Example usage and demonstrations
if __name__ == "__main__":
    print("Simple LazyCollection Demo\n")

    # 1. Basic lazy evaluation
    print("1. Basic Lazy Evaluation:")
    numbers = range_lazy(1, 1000000)  # Million numbers - no memory used yet!

    result = (
        numbers.filter(lambda x: x % 2 == 0)  # Even numbers
        .map(lambda x: x * 2)  # Double them
        .take(5)
    )  # Take first 5

    print("Operations defined, computation happens only now:")
    print(f"Result: {result.collect()}")
    print()

    # 2. Memory efficiency demonstration
    print("2. Memory Efficiency:")

    def expensive_computation(x):
        # Simulate expensive operation
        return x**2 + 2 * x + 1

    # Process only what's needed from large dataset
    large_result = (
        range_lazy(1, 100000)
        .filter(lambda x: x % 1000 == 0)  # Every 1000th number
        .map(expensive_computation)  # Expensive operation
        .take(5)  # Only need 5 results
        .collect()
    )

    print(f"Processed large dataset efficiently: {large_result}")
    print()

    # 3. Composable operations
    print("3. Composable Operations:")
    words = ["hello", "world", "lazy", "evaluation", "python"]

    processed = (
        from_iterable(words)
        .filter(lambda w: len(w) > 4)  # Words longer than 4 chars
        .map(str.upper)  # Convert to uppercase
        .map(lambda w: f">> {w} <<")  # Add decorations
        .collect()
    )

    print(f"Word processing: {processed}")
    print()

    # 4. Pagination
    print("4. Pagination:")
    data = range_lazy(1, 101)  # Numbers 1 to 100

    for page_num in range(1, 4):  # First 3 pages
        page = data.paginate(10, page_num).collect()
        print(f"Page {page_num}: {page}")
    print()

    # 5. Chunking
    print("5. Chunking:")
    chunks = range_lazy(1, 21).chunks(5).collect()
    for i, chunk in enumerate(chunks, 1):
        print(f"Chunk {i}: {chunk}")
    print()

    # 6. Reduction operations
    print("6. Reduction Operations:")
    numbers = range_lazy(1, 11)  # 1 to 10

    total = numbers.sum()
    count = numbers.count()
    product = numbers.reduce(lambda a, b: a * b, 1)

    print(f"Sum: {total}")
    print(f"Count: {count}")
    print(f"Product: {product}")
    print()

    # 7. Real-world example: Log processing
    print("7. Real-world Example - Log Processing:")

    log_entries = [
        "2024-01-01 INFO User login: user123",
        "2024-01-01 ERROR Database failed",
        "2024-01-01 INFO User logout: user123",
        "2024-01-01 ERROR Network timeout",
        "2024-01-01 WARN Memory usage high",
        "2024-01-01 ERROR File not found",
    ]

    # Extract and process error messages
    errors = (
        from_iterable(log_entries)
        .filter(lambda log: "ERROR" in log)  # Only errors
        .map(lambda log: log.split(" ", 2)[2])  # Extract message
        .map(lambda msg: f"🚨 {msg}")  # Add warning icon
        .collect()
    )

    print("Error messages:")
    for error in errors:
        print(f"  {error}")

    print("\nDemo Complete")
