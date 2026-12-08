"""Configurable action-safety policy for web and native surfaces."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from grounder.action_safety import BLOCKED_WORDS

@dataclass(frozen=True)
class SafetyRule:
    """One named whole-word/whole-phrase refusal rule.

    `surfaces` contains `web`, `desktop`, or both. Keeping the identifier explicit lets hosts relax exactly
    one conservative default instead of editing a shared opaque regex.
    """

    id: str
    pattern: str
    surfaces: frozenset[str]
    reason: str = "destructive, purchase, account or otherwise irreversible action"

    def matches(self, text: str) -> bool:
        return re.search(rf"\b{re.escape(self.pattern)}\b", text, flags=re.IGNORECASE) is not None


def _rule(identifier: str, pattern: str, surfaces: Iterable[str]) -> SafetyRule:
    return SafetyRule(identifier, pattern, frozenset(surfaces))


def default_safety_rules() -> tuple[SafetyRule, ...]:
    """The conservative default: the previous web list plus native account/disk terms."""
    web = tuple(
        _rule(f"shared.blocked.{word.replace(' ', '_')}", word, ("web", "desktop"))
        for word in BLOCKED_WORDS
    )
    desktop_terms = (
        "account", "apple id", "sign in", "sign-in", "log in", "login", "password", "credential",
        "erase", "format", "empty trash", "permanently delete", "delete account", "remove account",
        "subscribe", "billing", "card", "transfer ownership",
    )
    desktop = tuple(
        _rule(f"desktop.blocked.{word.replace(' ', '_').replace('-', '_')}", word, ("desktop",))
        for word in desktop_terms
    )
    return web + desktop


@dataclass(frozen=True)
class SafetyPolicy:
    """Configurable action-refusal policy shared by web and desktop adapters.

    `rules` is the base rule set. `disabled_rule_ids` relaxes base rules globally. `surface_disabled` and
    `app_disabled` relax rules for one surface kind (`web`/`desktop`) or one case-normalised application name.
    `additional_rules` extends the policy. Refusals always report the matched rule id.
    """

    rules: tuple[SafetyRule, ...] = field(default_factory=default_safety_rules)
    disabled_rule_ids: frozenset[str] = frozenset()
    surface_disabled: dict[str, frozenset[str]] = field(default_factory=dict)
    app_disabled: dict[str, frozenset[str]] = field(default_factory=dict)
    additional_rules: tuple[SafetyRule, ...] = ()
    allow_desktop_click_at: bool = False

    @classmethod
    def default(cls) -> SafetyPolicy:
        return cls()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SafetyPolicy:
        """Build a policy from documented JSON configuration.

        Shape:
        `{"disabled_rule_ids": [...], "surface_disabled": {"desktop": [...]},
          "app_disabled": {"fixtureapp": [...]},
          "additional_rules": [{"id": "desktop.custom", "pattern": "phrase", "surfaces": ["desktop"]}]}`.
        Omitting `rules` keeps the conservative defaults; supplying `rules` replaces them.
        """
        def parse_rule(item: dict[str, Any]) -> SafetyRule:
            surfaces = frozenset(str(part) for part in item.get("surfaces", ["web", "desktop"]))
            return SafetyRule(str(item["id"]), str(item["pattern"]), surfaces, str(item.get("reason", "")))

        base = tuple(parse_rule(item) for item in raw.get("rules", [])) or default_safety_rules()
        return cls(
            rules=base,
            disabled_rule_ids=frozenset(str(item) for item in raw.get("disabled_rule_ids", [])),
            surface_disabled={
                str(surface): frozenset(str(item) for item in ids)
                for surface, ids in dict(raw.get("surface_disabled", {})).items()
            },
            app_disabled={
                normalise_app_name(app): frozenset(str(item) for item in ids)
                for app, ids in dict(raw.get("app_disabled", {})).items()
            },
            additional_rules=tuple(parse_rule(item) for item in raw.get("additional_rules", [])),
            allow_desktop_click_at=raw.get("allow_desktop_click_at") is True,
        )

    @classmethod
    def from_file(cls, path: str | Path) -> SafetyPolicy:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def _disabled(self, surface_kind: str, app: str) -> frozenset[str]:
        return frozenset(
            set(self.disabled_rule_ids)
            | set(self.surface_disabled.get(surface_kind, frozenset()))
            | set(self.app_disabled.get(normalise_app_name(app), frozenset()))
        )

    def matching_rules(self, text: str, *, surface_kind: str, app: str = "") -> list[SafetyRule]:
        """Return every enabled rule matching `text` in rule-definition order."""
        if not text:
            return []
        disabled = self._disabled(surface_kind, app)
        return [
            rule for rule in (*self.rules, *self.additional_rules)
            if rule.id not in disabled and surface_kind in rule.surfaces and rule.matches(text)
        ]

    def match(self, text: str, *, surface_kind: str, app: str = "") -> SafetyRule | None:
        """Return the first enabled rule matching `text` in rule-definition order."""
        matches = self.matching_rules(text, surface_kind=surface_kind, app=app)
        return matches[0] if matches else None

    def refusal_detail(self, op: str, rule: SafetyRule) -> str:
        reason = rule.reason or "blocked action"
        return f"refused {op}: target or menu label matched safety rule {rule.id!r} ({reason}) [rule_id={rule.id}]"


def normalise_app_name(name: str) -> str:
    return " ".join(str(name).casefold().split())


def menu_path_text(path: Any) -> str:
    if isinstance(path, str):
        return path
    if isinstance(path, (list, tuple)):
        return " ".join(str(part) for part in path)
    return ""


@dataclass(frozen=True)
class CreatedDocument:
    """One unsaved document whose lifetime is owned by this adapter instance."""

    app: str
    window_title: str
    path: str = ""


class CreatedDocumentRegistry:
    """Track adapter-created documents independently from generic destructive-label rules."""

    def __init__(self) -> None:
        self._documents: set[CreatedDocument] = set()

    def register(self, app: str, window_title: str, path: str = "") -> CreatedDocument:
        document = CreatedDocument(normalise_app_name(app), " ".join(window_title.casefold().split()), str(path))
        self._documents.add(document)
        return document

    def owns(self, app: str, window_title: str) -> bool:
        probe = CreatedDocument(normalise_app_name(app), " ".join(window_title.casefold().split()), "")
        return any(doc.app == probe.app and doc.window_title == probe.window_title for doc in self._documents)

    def discard(self, app: str, window_title: str) -> None:
        self._documents = {
            doc for doc in self._documents
            if not (doc.app == normalise_app_name(app) and doc.window_title == " ".join(window_title.casefold().split()))
        }

