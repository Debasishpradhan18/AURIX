"""AURIX Desktop UI pages package (M10 10-page unified layout)."""

from aurix.ui.pages.about_page import AboutPage
from aurix.ui.pages.conversation_page import ConversationPage
from aurix.ui.pages.dashboard_page import DashboardPage
from aurix.ui.pages.health_page import SystemHealthPage
from aurix.ui.pages.history_page import ActivityHistoryPage
from aurix.ui.pages.memory_page import MemoryManagerPage
from aurix.ui.pages.memory_workflow_page import MemoryWorkflowPage
from aurix.ui.pages.permissions_page import PermissionsPage
from aurix.ui.pages.settings_page import SettingsPage
from aurix.ui.pages.tasks_page import TasksPage
from aurix.ui.pages.workflow_page import WorkflowManagerPage

__all__ = [
    "AboutPage",
    "ActivityHistoryPage",
    "ConversationPage",
    "DashboardPage",
    "MemoryManagerPage",
    "MemoryWorkflowPage",
    "PermissionsPage",
    "SettingsPage",
    "SystemHealthPage",
    "TasksPage",
    "WorkflowManagerPage",
]
