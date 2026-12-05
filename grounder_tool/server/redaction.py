"""Exact-value redaction for secrets typed through the server."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Safety:
    """Exact-value redaction for secrets typed through the server."""

    redact_passwords: bool = True
    secrets: set[str] = field(default_factory=set)

    def remember(self, text: str) -> None:
        if self.redact_passwords and text:
            self.secrets.add(text)

    def redact(self, obj: Any) -> Any:
        if not self.redact_passwords or not self.secrets:
            return obj
        if isinstance(obj, str):
            out = obj
            for secret in sorted(self.secrets, key=len, reverse=True):
                if secret:
                    out = out.replace(secret, "[redacted]")
            return out
        if isinstance(obj, list):
            return [self.redact(v) for v in obj]
        if isinstance(obj, tuple):
            return [self.redact(v) for v in obj]
        if isinstance(obj, dict):
            return {k: self.redact(v) for k, v in obj.items()}
        return obj
