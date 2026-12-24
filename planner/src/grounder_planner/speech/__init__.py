"""Local speech input, spoken output and the stop path for the voice planner."""
import sys

from .base import (
    PushToTalkEvent,
    SpeakHandle,
    SpeechInput,
    SpeechOutput,
    StopController,
    ListenerError,
    StopEvent,
    TranscriptEvent,
    Utterance,
    is_stop_intent,
)


def configure_realtime(switch_interval_s: float = 0.001) -> None:
    """Shorten the GIL switch interval so the stop thread wakes quickly while Python code is busy.

    Call once from the interactive entry point. Python's default is 5 ms; with three busy Python
    threads the stop acknowledgement reached 131 ms at the default and 36 ms at 1 ms.
    """
    sys.setswitchinterval(switch_interval_s)


__all__ = [
    "configure_realtime", "ListenerError", "PushToTalkEvent", "SpeakHandle", "SpeechInput", "SpeechOutput", "StopController", "StopEvent",
    "TranscriptEvent", "Utterance", "is_stop_intent",
]
