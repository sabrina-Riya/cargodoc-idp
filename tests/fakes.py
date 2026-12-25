"""Test double for the Gemini client. Used by tests only."""
import json
from types import SimpleNamespace

from google.genai import types


class FakeClient:
    def __init__(self, *replies, finish=types.FinishReason.STOP):
        self.replies, self.finish, self.calls = list(replies), finish, []
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(text=text,
                               candidates=[SimpleNamespace(finish_reason=self.finish)])


def value(name, val, source="p1b1", confidence=0.95):
    return {"name": name, "value": val, "source_id": source, "confidence": confidence}