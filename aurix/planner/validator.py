"""Independent validation of ExecutionPlans against ToolRegistry, DAG invariants, and ApprovalPolicy."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from aurix.approvals import ApprovalPolicy
from aurix.planner.task_models import ExecutionPlan, PlanStep
from aurix.security import PolicyError
from aurix.tools.registry import ToolRegistry


_TEMPLATE_RE = re.compile(r"\{\{[A-Za-z0-9_.-]+\}\}")


@dataclass(slots=True)
class ValidationReport:
    """Result of validating an ExecutionPlan prior to execution."""

    valid: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _contains_template(val: Any) -> bool:
    return isinstance(val, str) and bool(_TEMPLATE_RE.search(val))


class PlanValidator:
    """Validates tool existence, DAG dependencies, argument schemas, and risk approvals."""

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        approval_policy: ApprovalPolicy | None = None,
    ) -> None:
        self.registry = registry
        self.approval_policy = approval_policy or ApprovalPolicy()

    def validate(self, plan: ExecutionPlan) -> ValidationReport:
        """Validate all steps, DAG order, and security policies; sets plan status on success."""
        errors: list[str] = []
        warnings: list[str] = []

        if plan.unsupported_reason:
            return ValidationReport(valid=False, errors=[plan.unsupported_reason])

        if plan.missing_info:
            return ValidationReport(
                valid=False,
                errors=[f"Missing required information: {', '.join(plan.missing_info)}"],
            )

        if not plan.steps:
            return ValidationReport(valid=False, errors=["Execution plan contains no steps."])

        step_ids = [s.step_id for s in plan.steps]
        if len(step_ids) != len(set(step_ids)):
            errors.append("Execution plan contains duplicate step IDs.")

        known_ids = set(step_ids)
        for step in plan.steps:
            for dep in step.depends_on:
                if dep not in known_ids:
                    errors.append(f"Step '{step.step_id}' depends on unknown step '{dep}'.")
                elif dep == step.step_id:
                    errors.append(f"Step '{step.step_id}' cannot depend on itself.")

        if not errors and self._has_cycle(plan.steps):
            errors.append("Execution plan contains a dependency cycle.")

        for step in plan.steps:
            self._validate_step(step, errors, warnings)

        if errors:
            plan.status = "failed"
            return ValidationReport(valid=False, errors=errors, warnings=warnings)

        plan.status = "validated"
        return ValidationReport(valid=True, errors=[], warnings=warnings)

    def _validate_step(self, step: PlanStep, errors: list[str], warnings: list[str]) -> None:
        spec = self.registry.get(step.tool_name)
        if spec is None:
            errors.append(f"Step '{step.step_id}' uses unregistered tool '{step.tool_name}'.")
            return

        # Substitute placeholder strings with safe dummy strings just for static schema check.
        static_args: dict[str, Any] = {}
        has_templates = False
        for k, v in step.tool_args.items():
            if _contains_template(v):
                has_templates = True
                static_args[k] = _TEMPLATE_RE.sub("placeholder_value", str(v))
            else:
                static_args[k] = v

        try:
            self.registry.validate_call(step.tool_name, static_args)
        except PolicyError as exc:
            # Allow dynamic url/path placeholders to pass static check; re-validated at runtime!
            if not has_templates:
                errors.append(f"Step '{step.step_id}' invalid args ({exc.error_code}): {exc.message}")
            else:
                warnings.append(f"Step '{step.step_id}' has templated args to validate at runtime.")

        decision = self.approval_policy.evaluate_step(step)
        step.risk_level = decision.risk_level
        if decision.requires_approval:
            step.requires_approval = True

    @staticmethod
    def _has_cycle(steps: list[PlanStep]) -> bool:
        deps = {s.step_id: list(s.depends_on) for s in steps}
        state: dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=visited

        def _dfs(node: str) -> bool:
            st = state.get(node, 0)
            if st == 1:
                return True
            if st == 2:
                return False
            state[node] = 1
            for nxt in deps.get(node, []):
                if _dfs(nxt):
                    return True
            state[node] = 2
            return False

        return any(_dfs(s.step_id) for s in steps)
