"""Dynamic, schema-validated tool registry exposing structured tools to Gemini Live."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import inspect
from typing import Any, Awaitable, Callable, Literal

try:
    from google.genai import types
except ImportError:  # pragma: no cover - optional when running pure local unit tests
    types = None  # type: ignore[assignment]

from aurix.actions import ActionResult
from aurix.security import PolicyError, ValidatedToolCall


ParamType = Literal["string", "integer", "number", "boolean"]


@dataclass(frozen=True, slots=True)
class ToolParam:
    """Typed parameter definition for a registered AURIX tool."""

    name: str
    param_type: ParamType
    description: str
    required: bool = False
    enum: tuple[str, ...] | None = None


ValidatorFn = Callable[[dict[str, Any]], dict[str, Any]]
HandlerFn = Callable[..., ActionResult | Awaitable[ActionResult]]


@dataclass(slots=True)
class ToolSpec:
    """Metadata, validation, and execution binding for one tool."""

    name: str
    description: str
    params: tuple[ToolParam, ...] = ()
    handler: HandlerFn | None = None
    validator: ValidatorFn | None = None
    risk_level: Literal["low", "medium", "high"] = "low"
    timeout_seconds: float | None = None
    close_fn: Callable[[], Awaitable[None] | None] | None = None

    def to_gemini_declaration(self) -> Any:
        """Convert this ToolSpec to a google.genai.types.FunctionDeclaration."""
        if types is None:
            raise RuntimeError("google-genai is not installed.")

        type_map = {
            "string": types.Type.STRING,
            "integer": types.Type.INTEGER,
            "number": types.Type.NUMBER,
            "boolean": types.Type.BOOLEAN,
        }
        properties: dict[str, Any] = {}
        required: list[str] = []
        for param in self.params:
            schema_kwargs: dict[str, Any] = {
                "type": type_map[param.param_type],
                "description": param.description,
            }
            if param.enum:
                schema_kwargs["enum"] = list(param.enum)
            properties[param.name] = types.Schema(**schema_kwargs)
            if param.required:
                required.append(param.name)

        schema = types.Schema(
            type=types.Type.OBJECT,
            properties=properties,
            **({"required": required} if required else {}),
        )
        return types.FunctionDeclaration(
            name=self.name,
            description=self.description,
            parameters=schema,
            behavior=types.Behavior.BLOCKING,
        )


def _validate_param_types(spec: ToolSpec, args: dict[str, Any]) -> dict[str, Any]:
    """Enforce parameter allowlist, required fields, types, and enums before running tool."""
    allowed_names = {p.name for p in spec.params}
    unexpected = set(args) - allowed_names
    if unexpected:
        raise PolicyError(
            "INVALID_ARGUMENT",
            f"Unexpected arguments for {spec.name}: {sorted(unexpected)}",
        )

    cleaned: dict[str, Any] = {}
    for param in spec.params:
        if param.name not in args or args[param.name] is None:
            if param.required:
                raise PolicyError(
                    "INVALID_ARGUMENT",
                    f"{spec.name} requires '{param.name}'.",
                )
            continue

        val = args[param.name]
        if param.param_type == "string":
            if not isinstance(val, str):
                raise PolicyError("INVALID_ARGUMENT", f"{spec.name}.{param.name} must be a string.")
            val = val.strip()
            if param.required and not val:
                raise PolicyError("INVALID_ARGUMENT", f"{spec.name}.{param.name} cannot be empty.")
        elif param.param_type == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                raise PolicyError("INVALID_ARGUMENT", f"{spec.name}.{param.name} must be an integer.")
        elif param.param_type == "number":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise PolicyError("INVALID_ARGUMENT", f"{spec.name}.{param.name} must be a number.")
            val = float(val)
        elif param.param_type == "boolean":
            if not isinstance(val, bool):
                raise PolicyError("INVALID_ARGUMENT", f"{spec.name}.{param.name} must be a boolean.")

        if param.enum and str(val).lower() not in {e.lower() for e in param.enum}:
            raise PolicyError(
                "INVALID_ARGUMENT",
                f"{spec.name}.{param.name} must be one of {list(param.enum)} (got '{val}').",
            )
        cleaned[param.name] = val

    return cleaned


class ToolRegistry:
    """Central registry for typed tools, policy validation, Gemini schemas, and dispatch."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._closers: list[Callable[[], Awaitable[None] | None]] = []

    def register(self, spec: ToolSpec) -> None:
        """Register a ToolSpec by unique tool name."""
        if spec.handler is None:
            raise ValueError(f"ToolSpec '{spec.name}' must define a handler.")
        self._specs[spec.name] = spec
        if spec.close_fn is not None and spec.close_fn not in self._closers:
            self._closers.append(spec.close_fn)

    def register_closer(self, close_fn: Callable[[], Awaitable[None] | None]) -> None:
        """Register a cleanup hook invoked on shutdown."""
        if close_fn not in self._closers:
            self._closers.append(close_fn)

    @property
    def tool_names(self) -> tuple[str, ...]:
        """Return registered tool names in insertion order."""
        return tuple(self._specs.keys())

    def get(self, name: str) -> ToolSpec | None:
        """Return ToolSpec for `name`, or None if unknown."""
        return self._specs.get(name)

    def validate_call(self, name: str, args: dict[str, Any] | None) -> ValidatedToolCall:
        """Validate tool existence, schema constraints, and custom policy rules."""
        if not isinstance(name, str) or name not in self._specs:
            raise PolicyError("UNKNOWN_TOOL", f"Tool '{name}' is not in the approved registry.")

        if args is None:
            raw_args: dict[str, Any] = {}
        elif isinstance(args, dict):
            raw_args = dict(args)
        else:
            raise PolicyError("INVALID_ARGUMENT", "Tool arguments must be a dictionary.")

        spec = self._specs[name]
        cleaned = _validate_param_types(spec, raw_args)
        if spec.validator is not None:
            cleaned = spec.validator(cleaned)
        return ValidatedToolCall(name=name, args=cleaned)

    async def execute(self, validated: ValidatedToolCall, *, action_id: str) -> ActionResult:
        """Invoke a validated tool handler (sync via threadpool or async coroutine)."""
        spec = self._specs.get(validated.name)
        if spec is None or spec.handler is None:
            return ActionResult(
                action_id=action_id,
                tool_name=validated.name,
                status="failed",
                ok=False,
                message=f"Tool '{validated.name}' is not registered.",
                error_code="UNKNOWN_TOOL",
            )

        kwargs = dict(validated.args)
        kwargs["action_id"] = action_id

        if inspect.iscoroutinefunction(spec.handler):
            return await spec.handler(**kwargs)

        result = await asyncio.to_thread(spec.handler, **kwargs)
        if inspect.isawaitable(result):
            return await result
        return result

    def build_gemini_tools(self) -> list[Any]:
        """Build Gemini Live Tool list containing all registered FunctionDeclarations."""
        if types is None:
            raise RuntimeError("google-genai is not installed.")
        declarations = [spec.to_gemini_declaration() for spec in self._specs.values()]
        return [types.Tool(function_declarations=declarations)]

    async def close(self) -> None:
        """Run all registered async/sync cleanup hooks safely."""
        for closer in list(self._closers):
            try:
                res = closer()
                if inspect.isawaitable(res):
                    await res
            except Exception:
                pass
