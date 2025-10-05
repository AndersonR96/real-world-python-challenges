import functools
from typing import Dict, List, Any, Callable, Optional, Type, Set


# EXCEPTIONS
class ContractViolationError(Exception):
    """Raised when a class violates the defined API contract."""

    pass


class ValidationError(Exception):
    """Raised when runtime validation fails."""

    pass


# CLASS REGISTRY
class ClassRegistry:
    """Global registry for all contracted classes."""

    def __init__(self):
        self._classes: Dict[str, Type] = {}
        self._contracts: Dict[str, "Contract"] = {}

    def register(self, cls: Type, contract: "Contract") -> None:
        """Register a class with its contract."""
        name = cls.__name__
        self._classes[name] = cls
        self._contracts[name] = contract
        print(f"✓ Registered {name} with contract '{contract.name}'")

    def get_classes(self) -> List[str]:
        """Get list of all registered class names."""
        return list(self._classes.keys())

    def get_contract(self, class_name: str) -> Optional["Contract"]:
        """Get contract for a class."""
        return self._contracts.get(class_name)


# Global registry instance
registry = ClassRegistry()


# CONTRACT DEFINITION
class Contract:
    """Defines API contract that classes must follow."""

    def __init__(
        self,
        name: str,
        methods: list = None,
        attributes: dict = None,
        forbidden: list = None,
    ):
        self.name = name
        self.required_methods: Dict[str, Dict] = {}
        self.required_attributes: Dict[str, Dict] = {}
        self.forbidden_methods: Set[str] = set()

        # Bulk registration in constructor
        if methods:
            self.methods(methods)
        if attributes:
            self.attributes(attributes)
        if forbidden:
            self.forbid(forbidden)

    def method(self, name: str, return_type: Type = None, validator: Callable = None):
        """Add single required method to contract."""
        self.required_methods[name] = {
            "return_type": return_type,
            "validator": validator,
        }
        return self

    def methods(
        self, method_list: list, return_type: Type = None, validator: Callable = None
    ):
        """Add multiple required methods at once."""
        for method_name in method_list:
            self.method(method_name, return_type, validator)
        return self

    def attribute(
        self,
        name: str,
        attr_type: Type = None,
        default=None,
        validator: Callable = None,
        readonly: bool = False,
    ):
        """Add single required attribute to contract."""
        self.required_attributes[name] = {
            "type": attr_type,
            "default": default,
            "validator": validator,
            "readonly": readonly,
        }
        return self

    def attributes(self, attr_dict: dict):
        """Add multiple required attributes at once.
        Format: {'attr_name': {'type': Type, 'default': value, 'validator': func, 'readonly': bool}}
        """
        for attr_name, config in attr_dict.items():
            self.attribute(
                attr_name,
                attr_type=config.get("type"),
                default=config.get("default"),
                validator=config.get("validator"),
                readonly=config.get("readonly", False),
            )
        return self

    def forbid(self, method_names):
        """Forbid method(s) from being defined."""
        if isinstance(method_names, str):
            self.forbidden_methods.add(method_names)
        else:
            self.forbidden_methods.update(method_names)
        return self


# VALIDATED ATTRIBUTE DESCRIPTOR
class ValidatedAttribute:
    """Descriptor for runtime attribute validation."""

    def __init__(self, name: str, config: Dict):
        self.name = name
        self.config = config
        self.private_name = f"_{name}"

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self
        return getattr(obj, self.private_name, self.config.get("default"))

    def __set__(self, obj, value):
        # Check if readonly
        if self.config.get("readonly") and hasattr(obj, self.private_name):
            raise ValidationError(f"Attribute '{self.name}' is readonly")

        # Type validation
        expected_type = self.config.get("type")
        if expected_type and not isinstance(value, expected_type):
            raise ValidationError(
                f"'{self.name}' must be {getattr(expected_type, '__name__', expected_type)}, "
                f"got {type(value).__name__}"
            )

        # Custom validation
        validator = self.config.get("validator")
        if validator and not validator(value):
            raise ValidationError(f"'{self.name}' failed validation")

        setattr(obj, self.private_name, value)


# RUNTIME METHOD VALIDATION DECORATOR
def validate_method(method):
    """Decorator for runtime method validation."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        method_name = method.__name__
        class_name = self.__class__.__name__
        contract = registry.get_contract(class_name)

        if contract and method_name in contract.required_methods:
            method_config = contract.required_methods[method_name]

            # Pre-execution validation
            validator = method_config.get("validator")
            if validator:
                try:
                    validator(self, *args, **kwargs)
                except Exception as e:
                    raise ValidationError(
                        f"Method {method_name} validation failed: {e}"
                    )

            # Execute method
            result = method(self, *args, **kwargs)

            # Return type validation (supports tuple of types)
            expected_return_type = method_config.get("return_type")
            if expected_return_type and not isinstance(result, expected_return_type):
                # expected_return_type can be a tuple or a single type
                type_name = (
                    getattr(expected_return_type, "__name__", str(expected_return_type))
                    if not isinstance(expected_return_type, tuple)
                    else " or ".join(
                        getattr(t, "__name__", str(t)) for t in expected_return_type
                    )
                )
                raise ValidationError(
                    f"Method {method_name} must return {type_name}, "
                    f"got {type(result).__name__}"
                )

            return result
        else:
            return method(self, *args, **kwargs)

    return wrapper


# CONTRACT ENFORCER METACLASS
def _any_base_defines_callable(bases: tuple, name: str) -> bool:
    """Check across full MRO of bases (excluding object) if a callable is defined."""
    for base in bases:
        for t in getattr(base, "__mro__", (base,)):
            if t is object:
                continue
            if hasattr(t, name) and callable(getattr(t, name)):
                return True
    return False


class ContractMeta(type):
    """Metaclass that enforces contracts and registers classes."""

    def __new__(mcs, name, bases, namespace, contract: Contract = None):
        # Allow base Contracted class to be created without a contract
        if name == "Contracted" and not bases:
            cls = super().__new__(mcs, name, bases, namespace)
            return cls

        # Gather contracts from bases (multiple inheritance)
        base_contracts = [
            getattr(b, "_contract") for b in bases if hasattr(b, "_contract")
        ]

        # Resolve contract: explicit beats inherited
        if contract is None:
            if not base_contracts:
                raise ContractViolationError(
                    f"Class '{name}' must have a contract or inherit from one"
                )
            # Detect conflicting base contracts (by name / shape)
            names = {c.name for c in base_contracts}
            if len(names) > 1:
                raise ContractViolationError(
                    f"Multiple base contracts found for '{name}': {sorted(names)}"
                )

            # (Optional strictness) ensure shapes are equivalent
            def _shape(c: Contract):
                return (
                    tuple(sorted(c.required_methods.keys())),
                    tuple(sorted(c.required_attributes.keys())),
                    tuple(sorted(c.forbidden_methods)),
                )

            shapes = {_shape(c) for c in base_contracts}
            if len(shapes) > 1:
                raise ContractViolationError(
                    f"Conflicting contract definitions inherited for '{name}'"
                )
            contract = base_contracts[0]

        # Validate contract compliance against namespace + bases' MRO
        mcs._validate_contract(name, namespace, contract, bases)

        # Add validated attributes (only if not defined in this class)
        for attr_name, attr_config in contract.required_attributes.items():
            if attr_name not in namespace:
                namespace[attr_name] = ValidatedAttribute(attr_name, attr_config)

        # Wrap methods defined in this class
        for method_name in contract.required_methods:
            if method_name in namespace and callable(namespace[method_name]):
                namespace[method_name] = validate_method(namespace[method_name])

        # Create class first to access full MRO
        cls = super().__new__(mcs, name, bases, namespace)
        cls._contract = contract

        # Ensure inherited required methods are also wrapped
        for method_name in contract.required_methods:
            fn = getattr(cls, method_name, None)
            if callable(fn) and getattr(fn, "__wrapped__", None) is None:
                # Attach a wrapped proxy on the subclass without touching the base
                setattr(cls, method_name, validate_method(fn))

        # Register class
        registry.register(cls, contract)

        return cls

    @staticmethod
    def _validate_contract(
        class_name: str, namespace: dict, contract: Contract, bases: tuple = ()
    ):
        """Validate class against its contract (namespace + bases' MRO)."""
        errors = []

        # Check required methods: in this namespace OR anywhere in bases' MRO
        for method_name in contract.required_methods:
            method_in_namespace = method_name in namespace and callable(
                namespace[method_name]
            )
            method_inherited = _any_base_defines_callable(bases, method_name)
            if not method_in_namespace and not method_inherited:
                errors.append(f"Missing required method: {method_name}")

        # Check forbidden methods: in this namespace OR inherited via bases' MRO
        for forbidden_method in contract.forbidden_methods:
            in_namespace = forbidden_method in namespace
            inherited = _any_base_defines_callable(bases, forbidden_method)
            if in_namespace or inherited:
                errors.append(f"Forbidden method found: {forbidden_method}")

        if errors:
            raise ContractViolationError(
                f"Contract violation in '{class_name}':\n"
                + "\n".join(f"  - {error}" for error in errors)
            )


# BASE CONTRACTED CLASS
class Contracted(metaclass=ContractMeta):
    """Base class for all contracted classes."""

    def __init_subclass__(cls, contract: Contract = None, **kwargs):
        # Reserved for future use; actual work is in ContractMeta
        super().__init_subclass__(**kwargs)

    def validate(self) -> bool:
        """Validate this instance against its contract."""
        contract = self._contract

        for attr_name, attr_config in contract.required_attributes.items():
            if not hasattr(self, attr_name):
                raise ValidationError(f"Missing required attribute: {attr_name}")

            value = getattr(self, attr_name)
            expected_type = attr_config.get("type")
            if expected_type and not isinstance(value, expected_type):
                raise ValidationError(
                    f"Attribute '{attr_name}' type mismatch: "
                    f"expected {getattr(expected_type, '__name__', expected_type)}, "
                    f"got {type(value).__name__}"
                )

            validator = attr_config.get("validator")
            if validator and not validator(value):
                raise ValidationError(f"Attribute '{attr_name}' validation failed")

        return True

    @classmethod
    def contract_info(cls) -> Dict[str, Any]:
        """Get contract information."""
        contract = cls._contract
        return {
            "name": contract.name,
            "required_methods": list(contract.required_methods.keys()),
            "required_attributes": list(contract.required_attributes.keys()),
            "forbidden_methods": list(contract.forbidden_methods),
        }


# EXAMPLE USAGE
if __name__ == "__main__":
    # Example 1: Basic Service Contract

    def validate_positive(value):
        return isinstance(value, (int, float)) and value > 0

    def validate_connected(instance, *args, **kwargs):
        if not getattr(instance, "connected", False):
            raise RuntimeError("Service must be connected first")

    # Define service contract - concise
    service_contract = Contract(
        name="Service",
        methods=["connect", "disconnect", "process"],
        attributes={
            "timeout": {"type": float, "default": 30.0, "validator": validate_positive},
            "connected": {"type": bool, "default": False},
        },
        forbidden=["__del__"],
    )

    # Method-specific return types/validators
    service_contract.method("connect", return_type=bool)
    service_contract.method("disconnect", return_type=bool)
    service_contract.method("process", validator=validate_connected)

    class NetworkService(Contracted, contract=service_contract):
        """Example service implementation."""

        def __init__(self, name: str):
            self.name = name
            self.timeout = 45.0
            self.connected = False
            self.validate()

        def connect(self) -> bool:
            print(f"Connecting {self.name}...")
            self.connected = True
            return True

        def disconnect(self) -> bool:
            print(f"Disconnecting {self.name}...")
            self.connected = False
            return True

        def process(self, data: str) -> str:
            return f"Processed: {data}"

        # Test to verify forbidden methods are catched
        # def __del__(self):
        #     return

    # Example 2: Database Service with Inheritance
    database_contract = Contract(
        name="Database",
        methods=["connect", "disconnect", "process", "query", "execute"],
        attributes={
            "timeout": {"type": float, "default": 30.0, "validator": validate_positive},
            "connected": {"type": bool, "default": False},
            "connection_string": {"type": str},
        },
    )

    database_contract.method("connect", return_type=bool)
    database_contract.method("disconnect", return_type=bool)
    database_contract.method("process", validator=validate_connected)
    database_contract.method("query", return_type=list)
    database_contract.method("execute", return_type=bool)

    class DatabaseService(Contracted, contract=database_contract):
        """Database service example."""

        def __init__(self, name: str, connection_string: str):
            self.name = name
            self.connection_string = connection_string
            self.timeout = 60.0
            self.connected = False
            self.validate()

        def connect(self) -> bool:
            print(f"Connecting to database: {self.connection_string}")
            self.connected = True
            return True

        def disconnect(self) -> bool:
            print("Disconnecting from database")
            self.connected = False
            return True

        def process(self, data: str) -> str:
            return f"DB processed: {data}"

        def query(self, sql: str) -> list:
            print(f"Executing query: {sql}")
            return [{"id": 1, "data": "example"}]

        def execute(self, sql: str) -> bool:
            print(f"Executing command: {sql}")
            return True

    class CachedDatabaseService(DatabaseService):
        """Inherited database service with caching."""

        def __init__(self, name: str, connection_string: str):
            super().__init__(name, connection_string)
            self._cache = {}

        def query(self, sql: str) -> list:
            if sql in self._cache:
                print("Cache hit!")
                return self._cache[sql]
            result = super().query(sql)
            self._cache[sql] = result
            return result

    # Example 3: User Model with Validation
    def validate_email(email):
        return isinstance(email, str) and "@" in email

    def validate_age(age):
        return isinstance(age, int) and 0 <= age <= 150

    user_contract = Contract(
        name="User",
        methods=["to_dict", "is_adult"],
        attributes={
            "name": {"type": str},
            "email": {"type": str, "validator": validate_email},
            "age": {"type": int, "validator": validate_age},
            "id": {"type": int, "readonly": True},
        },
    )

    user_contract.method("to_dict", return_type=dict)
    user_contract.method("is_adult", return_type=bool)

    class User(Contracted, contract=user_contract):
        """User model with validation."""

        def __init__(self, user_id: int, name: str, email: str, age: int):
            self.id = user_id
            self.name = name
            self.email = email
            self.age = age
            self.validate()

        def to_dict(self) -> dict:
            return {
                "id": self.id,
                "name": self.name,
                "email": self.email,
                "age": self.age,
            }

        def is_adult(self) -> bool:
            return self.age >= 18

        def __str__(self):
            return f"User({self.name}, {self.email}, {self.age})"

    # DEMONSTRATIONS
    print("ADVANCED META-PROGRAMMING SYSTEM DEMO")

    # Demo 1: Basic service
    print("\n1. Basic Service Demo:")
    service = NetworkService("TestService")
    print(f"Service info: {service.contract_info()}")
    service.connect()
    result = service.process("test data")
    print(f"Result: {result}")
    service.disconnect()

    # Demo 2: Database with inheritance
    print("\n2. Database Service Demo:")
    db = DatabaseService("MyDB", "postgresql://localhost/mydb")
    cached_db = CachedDatabaseService("CachedDB", "postgresql://localhost/cached")

    db.connect()
    db.execute("CREATE TABLE users (id INT, name TEXT)")
    results = db.query("SELECT * FROM users")
    db.disconnect()

    # Demo 3: User model validation
    print("\n3. User Model Demo:")
    user = User(1, "John Doe", "john@example.com", 25)
    print(f"User: {user}")
    print(f"Is adult: {user.is_adult()}")
    print(f"User dict: {user.to_dict()}")

    # Demo 4: Validation errors
    print("\n4. Validation Error Demo:")
    try:
        user.email = "invalid-email"
    except ValidationError as e:
        print(f"✓ Email validation caught: {e}")

    try:
        user.age = -5
    except ValidationError as e:
        print(f"✓ Age validation caught: {e}")

    try:
        user.id = 999  # Should fail - readonly
    except ValidationError as e:
        print(f"✓ Readonly validation caught: {e}")

    # Demo 5: Contract violations
    print("\n5. Contract Violation Demo:")
    try:
        incomplete_contract = Contract("Incomplete").method("required_method")

        class IncompleteClass(Contracted, contract=incomplete_contract):
            def other_method(self):
                pass  # Missing required_method

    except ContractViolationError as e:
        print(f"✓ Contract violation caught: {e}")

    # Demo 6: Registry info
    print("\n6. Registry Info:")
    print("Registered classes:", registry.get_classes())
    print("\nALL DEMONSTRATIONS COMPLETED SUCCESSFULLY!")
