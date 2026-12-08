"""M6 Voice-accessible typed memory tools for AURIX ToolRegistry."""

from __future__ import annotations

import asyncio
from typing import Any

from aurix.actions import ActionResult
from aurix.memory.manager import MemoryManager


class MemoryToolController:
    """Async non-blocking tool handlers backed by MemoryManager."""

    def __init__(self, manager: MemoryManager) -> None:
        self.manager = manager

    async def remember_information(
        self,
        content: str,
        category: str = "",
        key: str = "",
        confirmed: bool = False,
        retention_policy: str = "long_term",
        *,
        action_id: str,
    ) -> ActionResult:
        res = await asyncio.to_thread(
            self.manager.remember,
            content,
            category=category.strip() or None,
            source="user_explicit",
            key=key.strip() or None,
            retention_policy=retention_policy or "long_term",  # type: ignore[arg-type]
            confirmed=bool(confirmed),
        )
        if res.get("approval_required"):
            return ActionResult(
                action_id=action_id,
                tool_name="remember_information",
                status="approval_required",
                ok=False,
                message=str(res.get("message", "Confirmation required before saving sensitive memory.")),
                evidence=res,
                error_code=res.get("error_code"),
            )
        ok = bool(res.get("ok"))
        return ActionResult(
            action_id=action_id,
            tool_name="remember_information",
            status="verified" if ok else "failed",
            ok=ok,
            message=str(res.get("message", "")),
            evidence=res,
            error_code=res.get("error_code"),
        )

    async def recall_information(
        self,
        query: str,
        category: str = "",
        limit: int = 5,
        *,
        action_id: str,
    ) -> ActionResult:
        hits = await asyncio.to_thread(
            self.manager.recall,
            query,
            category=category.strip() or None,
            limit=limit,
            include_episodes=True,
            include_procedures=True,
        )
        serialized = [h.to_dict() for h in hits]
        if not serialized:
            return ActionResult(
                action_id=action_id,
                tool_name="recall_information",
                status="verified",
                ok=True,
                message=f"No relevant memory found for '{query}'.",
                evidence={"query": query, "count": 0, "matches": []},
            )
        summary_lines = [f"- [{h['record_type']}/{h['category']}] {h['content']}" for h in serialized[:5]]
        return ActionResult(
            action_id=action_id,
            tool_name="recall_information",
            status="verified",
            ok=True,
            message=f"Found {len(serialized)} relevant memory item(s):\n" + "\n".join(summary_lines),
            evidence={"query": query, "count": len(serialized), "matches": serialized},
        )

    async def update_memory(
        self,
        memory_id_or_query: str,
        new_content: str,
        category: str = "",
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        res = await asyncio.to_thread(
            self.manager.update_memory,
            memory_id_or_query,
            new_content,
            category=category.strip() or None,
            confirmed=bool(confirmed),
        )
        if res.get("approval_required"):
            return ActionResult(
                action_id=action_id,
                tool_name="update_memory",
                status="approval_required",
                ok=False,
                message=str(res.get("message", "Confirmation required.")),
                evidence=res,
                error_code=res.get("error_code"),
            )
        ok = bool(res.get("ok"))
        return ActionResult(
            action_id=action_id,
            tool_name="update_memory",
            status="verified" if ok else "failed",
            ok=ok,
            message=str(res.get("message", "")),
            evidence=res,
            error_code=res.get("error_code"),
        )

    async def forget_information(
        self,
        memory_id: str = "",
        query: str = "",
        category: str = "",
        clear_all: bool = False,
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        res = await asyncio.to_thread(
            self.manager.forget,
            memory_id=memory_id.strip() or None,
            query=query.strip() or None,
            category=category.strip() or None,
            clear_all=bool(clear_all),
            confirmed=bool(confirmed),
        )
        if res.get("approval_required"):
            return ActionResult(
                action_id=action_id,
                tool_name="forget_information",
                status="approval_required",
                ok=False,
                message=str(res.get("message", "Explicit confirmation required before clearing memory.")),
                evidence=res,
                error_code=res.get("error_code"),
            )
        ok = bool(res.get("ok"))
        return ActionResult(
            action_id=action_id,
            tool_name="forget_information",
            status="verified" if ok else "failed",
            ok=ok,
            message=str(res.get("message", "")),
            evidence=res,
            error_code=res.get("error_code"),
        )

    async def search_memory(
        self,
        query: str,
        include_episodes: bool = True,
        include_procedures: bool = True,
        limit: int = 8,
        *,
        action_id: str,
    ) -> ActionResult:
        hits = await asyncio.to_thread(
            self.manager.recall,
            query,
            limit=limit,
            include_episodes=bool(include_episodes),
            include_procedures=bool(include_procedures),
        )
        serialized = [h.to_dict() for h in hits]
        if not serialized:
            return ActionResult(
                action_id=action_id,
                tool_name="search_memory",
                status="verified",
                ok=True,
                message=f"No memories matched '{query}'.",
                evidence={"query": query, "count": 0, "results": []},
            )
        lines = [
            f"- {item['record_id']} ({item['record_type']}/{item['category']}, score={item['score']}): {item['content']}"
            for item in serialized[:6]
        ]
        return ActionResult(
            action_id=action_id,
            tool_name="search_memory",
            status="verified",
            ok=True,
            message=f"Memory search returned {len(serialized)} result(s):\n" + "\n".join(lines),
            evidence={"query": query, "count": len(serialized), "results": serialized},
        )

    async def list_memories(
        self,
        category: str = "",
        limit: int = 20,
        *,
        action_id: str,
    ) -> ActionResult:
        records = await asyncio.to_thread(
            self.manager.list_memories,
            category=category.strip() or None,
            limit=limit,
        )
        serialized = [r.to_dict() for r in records]
        if not serialized:
            return ActionResult(
                action_id=action_id,
                tool_name="list_memories",
                status="verified",
                ok=True,
                message="No long-term memories are stored yet.",
                evidence={"count": 0, "memories": []},
            )
        lines = [f"- [{r['memory_id']}] ({r['category']}) {r['content']}" for r in serialized[:10]]
        return ActionResult(
            action_id=action_id,
            tool_name="list_memories",
            status="verified",
            ok=True,
            message=f"Showing {len(serialized)} stored memory record(s):\n" + "\n".join(lines),
            evidence={"count": len(serialized), "memories": serialized},
        )

    async def get_task_history(
        self,
        query: str = "",
        timeframe: str = "",
        project_name: str = "",
        limit: int = 10,
        *,
        action_id: str,
    ) -> ActionResult:
        episodes = await asyncio.to_thread(
            self.manager.get_task_history,
            query=query.strip() or None,
            timeframe=timeframe.strip() or None,
            project_name=project_name.strip() or None,
            limit=limit,
        )
        serialized = [ep.to_dict() for ep in episodes]
        if not serialized:
            return ActionResult(
                action_id=action_id,
                tool_name="get_task_history",
                status="verified",
                ok=True,
                message="No matching past tasks or session episodes were found.",
                evidence={"count": 0, "episodes": [], "auto_resume_allowed": False},
            )
        lines = [
            f"- [{ep['created_at'][:10]}] {ep['title']} ({ep['outcome_status']}): {ep['summary'][:140]}"
            for ep in serialized[:6]
        ]
        has_unfinished = any(bool(ep.get("unfinished_steps")) for ep in serialized)
        note = (
            "\nNote: Found unfinished steps in history; ask before resuming any previous task."
            if has_unfinished
            else ""
        )
        return ActionResult(
            action_id=action_id,
            tool_name="get_task_history",
            status="verified",
            ok=True,
            message=f"Found {len(serialized)} episodic record(s):\n" + "\n".join(lines) + note,
            evidence={"count": len(serialized), "episodes": serialized, "auto_resume_allowed": False},
        )

    async def retrieve_user_preferences(self, *, action_id: str) -> ActionResult:
        prefs = await asyncio.to_thread(self.manager.get_user_preferences)
        active_items: list[str] = []
        for k in ("preferred_browser", "preferred_language", "preferred_save_location", "authorized_project_directory"):
            if prefs.get(k):
                active_items.append(f"{k.replace('_', ' ')}: {prefs[k]}")
        if prefs.get("preferred_apps"):
            active_items.append("preferred apps: " + ", ".join(prefs["preferred_apps"].values()))
        if prefs.get("projects"):
            active_items.append("projects: " + ", ".join(prefs["projects"][:4]))
        if prefs.get("other_preferences"):
            active_items.append("preferences: " + "; ".join(prefs["other_preferences"][:4]))

        msg = (
            "Saved user preferences:\n- " + "\n- ".join(active_items)
            if active_items
            else "No persistent user preferences have been saved yet."
        )
        return ActionResult(
            action_id=action_id,
            tool_name="retrieve_user_preferences",
            status="verified",
            ok=True,
            message=msg,
            evidence=prefs,
        )
