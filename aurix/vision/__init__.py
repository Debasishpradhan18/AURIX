"""AURIX M4 screen capture, multimodal vision, and UI recognition package."""

from aurix.vision.analyzer import (
    VisualAnalysisResult,
    VisualAnalyzer,
    VisualElement,
)
from aurix.vision.screen_capture import (
    CaptureRect,
    CapturedScreen,
    MonitorInfo,
    ScreenCaptureEngine,
    ScreenPermissionError,
)
from aurix.vision.ui_recognition import (
    UIElementInfo,
    UIRecognitionEngine,
    UITreeSnapshot,
    Win32UIABackend,
    match_ui_element,
)

__all__ = [
    "CaptureRect",
    "CapturedScreen",
    "MonitorInfo",
    "ScreenCaptureEngine",
    "ScreenPermissionError",
    "UIElementInfo",
    "UIRecognitionEngine",
    "UITreeSnapshot",
    "VisualAnalysisResult",
    "VisualAnalyzer",
    "VisualElement",
    "Win32UIABackend",
    "match_ui_element",
]
