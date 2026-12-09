"""Risk-based human approval classification for AURIX M5 autonomous tasks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from aurix.planner.task_models import PlanStep, RiskLevel


_HIGH_RISK_TERMS = (
    "send",
    "email",
    "mail",
    "pay",
    "payment",
    "purchase",
    "buy",
    "checkout",
    "delete",
    "remove",
    "erase",
    "submit",
    "share",
    "publish",
    "transfer",
    "format",
    "uninstall",
    "security",
    "password",
    "credential",
)


@dataclass(frozen=True, slots=True)
class ApprovalDecision:
    """Outcome of evaluating a step against AURIX's risk-based approval policy."""

    risk_level: RiskLevel
    requires_approval: bool
    reason: str = ""


class ApprovalPolicy:
    """Determines whether a planned step can run automatically or requires user confirmation."""

    def evaluate_step(self, step: PlanStep) -> ApprovalDecision:
        """Inspect tool name, arguments, and description for consequential or sensitive actions."""
        if step.approved:
            return ApprovalDecision(risk_level=step.risk_level, requires_approval=False)

        tool = step.tool_name
        args = step.tool_args

        if tool in {"inspect_screen", "capture_screenshot"} and not bool(args.get("confirmed", False)):
            return ApprovalDecision(
                risk_level="medium",
                requires_approval=True,
                reason="Capturing or reading the screen requires explicit user permission.",
            )

        if tool == "manage_window" and str(args.get("action", "")).lower() == "close" and not bool(args.get("confirmed", False)):
            return ApprovalDecision(
                risk_level="medium",
                requires_approval=True,
                reason="Closing a desktop window requires confirmation.",
            )

        if tool in {"interact_ui", "browser_interact"} and not bool(args.get("confirmed", False)):
            action = str(args.get("action", "")).lower()
            target = str(args.get("target", "")).lower()
            shortcut = str(args.get("shortcut", "")).lower()
            if shortcut in {"alt+f4", "ctrl+enter"}:
                return ApprovalDecision(
                    risk_level="high",
                    requires_approval=True,
                    reason=f"Shortcut '{shortcut}' may close a window or send/submit content.",
                )
            if action in {"click", "double_click", "select", "press_key"}:
                if any(term in target for term in _HIGH_RISK_TERMS):
                    return ApprovalDecision(
                        risk_level="high",
                        requires_approval=True,
                        reason=f"Interacting with '{args.get('target')}' requires explicit confirmation.",
                    )

        combined_desc = f"{step.description} {args}".lower()
        # Only flag if the step is actually trying to send/delete/submit/pay rather than drafting "without sending".
        if "without sending" not in combined_desc and "do not send" not in combined_desc:
            if any(
                phrase in combined_desc
                for phrase in ("send message", "send email", "submit form", "delete file", "make payment", "share document")
            ):
                return ApprovalDecision(
                    risk_level="high",
                    requires_approval=True,
                    reason="Consequential external or destructive action requires user confirmation.",
                )

        return ApprovalDecision(risk_level=step.risk_level, requires_approval=step.requires_approval)
