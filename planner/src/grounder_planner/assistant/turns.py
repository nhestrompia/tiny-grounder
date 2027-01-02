"""What a committed utterance is for: the addressee filter (idle) and the interrupt kinds (while the agent acts).

Idle, an utterance starts work only when it reads as a request (a command verb or a request frame, and the step rules
or the E4B splitter make steps of it), an answer to the open question, a correction or a stop. Everything else
(fillers, talk to someone else, a podcast in the room) is ignored. There is no wake word.

While the agent acts, an utterance is one of:

* ``stop``: "stop", "never mind", "cancel that", "forget it", "that's enough"
* ``correction``: "no, the other one", "not that, the blue one", "actually Lisbon", or a new request said over the
  agent ("open Notes instead")
* ``hold``: "wait", "hang on", "one sec"
* ``addition``: "and also mute it", "then email it to me", "mute it too"
* ``resume``: "ok go on", "carry on" (after a hold)
* ``other``: not for the agent; the executor resumes at once

Rules decide first. Only an utterance the rules can't place (content words, no marker, not a parseable request) goes to
E4B, as one constrained call that picks a kind; it never writes steps. No command vocabulary is required: the rules are
about how people talk (markers, frames), not a fixed phrase list, and E4B covers the rest.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal

from .cleanup import clean

Kind = Literal["request", "answer", "stop", "correction", "hold", "addition", "resume", "other"]
INTERRUPT_KINDS = ("stop", "correction", "hold", "addition", "other")


@dataclass
class Verdict:
    kind: Kind
    text: str  # what the utterance asks for, cleaned: the request, the correction's new words, the added request
    source: str = "rules"  # rules | e4b | e4b-failed
    reason: str = ""
    ms: float = 0.0
    steps: list[Any] = field(default_factory=list)
    choice: Any = None  # choices.Choice the utterance refers to ("the other one", "the second one")

    @property
    def directed(self) -> bool:
        return self.kind != "other"


def _norm(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    return " ".join(t.split())


FILLER = r"(?:(?:um+|uh+|erm|er|hmm+|mm+|ah+|oh|ok(?:ay)?|so|well|hey|yeah|yes|right|sorry|please|just|actually)\s+)*"
_FILLER_WORDS = {"um", "umm", "uh", "uhh", "erm", "er", "hmm", "hmmm", "mm", "mmm", "ah", "oh", "ok", "okay", "so", "well",
                 "hey", "please", "just", "now", "right", "sorry", "a", "the", "it", "that", "this", "there", "for", "me",
                 "you", "on", "no", "second", "minute", "moment", "sec", "bit", "little", "real", "quick", "quickly"}

# stop: the whole utterance says "stop what you're doing"
STOP = re.compile(
    r"^" + FILLER + r"(?:no+\s+)*(?:"
    r"stop(?:\s+(?:it|that|this|now|everything|there|right there|please|stop))*|cancel(?:\s+(?:it|that|this|everything|please))*|"
    r"never\s*mind(?:\s+(?:that|it|then))?|nevermind|forget\s+(?:it|that|about\s+it|about\s+that|the\s+whole\s+thing)|"
    r"(?:that's|that\s+is|thats)\s+enough|enough(?:\s+already)?|abort|halt|quit\s+it|leave\s+it(?:\s+there)?|"
    r"don't\s+(?:do\s+(?:it|that)|bother|worry\s+about\s+it)|dont\s+(?:do\s+(?:it|that)|bother)|"
    r"i\s+changed\s+my\s+mind|scratch\s+that|call\s+it\s+off|drop\s+it|no\s+no(?:\s+no)*|"
    r"(?:(?:shh+|shush|hush|sh)\s+)?(?:stop\s+talking|be\s+quiet|quiet(?:\s+please)?|shut\s+up|enough\s+talking)|shh+|shush|hush"
    r")(?:\s+(?:please|now|thanks|thank\s+you|then|for\s+now|okay|ok))*$")
# hold: the whole utterance says "pause"
HOLD = re.compile(
    r"^" + FILLER + r"(?:"
    r"wait(?:\s+(?:wait|(?:a|one|the)\s+(?:sec(?:ond)?|minute|moment|bit)|up|for\s+me))*|"
    r"hang\s+on(?:\s+(?:a|one|the)\s+(?:sec(?:ond)?|minute|moment))?|"
    r"hold\s+(?:on|up|it)(?:\s+(?:a|one|the)\s+(?:sec(?:ond)?|minute|moment))?|"
    r"(?:just\s+)?(?:one|a)\s+(?:sec(?:ond)?|moment|minute)|give\s+me\s+a\s+(?:sec(?:ond)?|moment|minute)|"
    r"pause(?:\s+(?:it|that|for\s+a\s+(?:sec(?:ond)?|moment)))?|let\s+me\s+(?:think|see|check)|not\s+yet|"
    r"(?:hold|wait)\s+(?:on\s+)?a\s+(?:sec(?:ond)?|minute|moment)"
    r")(?:\s+(?:please|now|okay|ok|there))*$")
RESUME = re.compile(
    r"^" + FILLER + r"(?:"
    r"(?:ok(?:ay)?\s+)?(?:go\s+on|go\s+ahead|carry\s+on|continue|keep\s+going|resume|proceed|you\s+can\s+(?:go|continue))|"
    r"(?:ok(?:ay)?\s+)?(?:go|done|all\s+good|that's\s+fine|fine|never\s+mind\s+go\s+on)"
    r")(?:\s+(?:please|now|then|thanks))*$")
# correction markers at the start: the rest is the new words (may be empty: "no, that's wrong")
CORRECTION_HEAD = re.compile(
    r"^" + FILLER + r"(?:"
    r"no+(?:pe)?(?:\s+no)*|nah|not\s+(?:that|this|those|these|there|him|her|it)(?:\s+one)?|"
    r"wrong(?:\s+one)?|that's\s+(?:wrong|not\s+(?:it|right|the\s+one|what\s+i\s+(?:said|meant|asked|wanted)))|"
    r"that\s+is\s+(?:wrong|not\s+(?:it|right))|thats\s+(?:wrong|not\s+(?:it|right))|"
    r"actually|i\s+meant|i\s+mean|i\s+said|instead|rather|make\s+(?:it|that)|change\s+(?:it|that)\s+to|"
    r"wait\s+(?:no|not)|oops|whoops|my\s+bad|correction"
    r")\b[\s,]*(?P<rest>.*)$")
CORRECTION_ANY = re.compile(r"\b(?:instead|the other one|the other|other one|not that one|wrong one|i meant|"
                            r"not the|rather than)\b")
ADDITION_HEAD = re.compile(
    r"^" + FILLER + r"(?:"
    r"and\s+also|and\s+then|and\s+after\s+that|also|then|after\s+that|afterwards|plus|oh\s+and|and|"
    r"one\s+more\s+thing|while\s+you're\s+at\s+it|while\s+you\s+are\s+at\s+it|when\s+you're\s+done|"
    r"when\s+you\s+are\s+done|once\s+you're\s+done|once\s+that's\s+done|after\s+you're\s+done"
    r")\b[\s,]*(?P<rest>.+)$")
ADDITION_TAIL = re.compile(r"\b(?:too|as\s+well|also)$")

# a request: a command verb first (after cleanup), or a frame that addresses the agent
COMMAND_VERB = re.compile(
    r"^(?:open|launch|start|play|pause|resume|search|google|look\s+up|look\s+for|"
    r"(?:bing|duckduckgo)\s+(?!is\b|are\b|was\b|were\b|has\b|have\b|had\b|will\b|would\b|can\b|could\b|should\b|"
    r"does\b|did\b|do\b)|"
    r"go|head|navigate|visit|browse|turn|set|show|"
    r"find|close|quit|exit|add|create|make|type|write|read|tell\s+me|switch|change|put|take|move|copy|rename|delete|"
    r"remove|save|mute|unmute|zip|compress|unzip|remind|new|empty|check|translate|define|convert|mark|bookmark|"
    r"duplicate|enable|disable|increase|decrease|raise|lower|bring|pull\s+up|minimize|maximise|maximize|scroll|"
    r"click|press|select|send|reply|email|call|schedule|book|empty|lock|restart|refresh|reload|download|upload|"
    r"install|uninstall|calculate|compute|count|list|sort|print|share|post|record|capture|screenshot|wake|dim|"
    r"brighten|connect|disconnect|pair|give\s+me|get\s+me|show\s+me|find\s+me)\b")
REQUEST_FRAME = re.compile(
    r"\b(?:can\s+you|could\s+you|would\s+you|will\s+you|would\s+you\s+mind|i\s+want\s+you\s+to|i\s+need\s+you\s+to|"
    r"i'd\s+like\s+you\s+to|please|let's\s+(?:open|go|check|see|look|play|search|find)|help\s+me|i\s+want\s+to\s+"
    r"(?:open|see|check|find|play|watch|listen|know|read|search|look)|i\s+need\s+to\s+(?:open|see|check|find|know|"
    r"search|look)|remind\s+me|tell\s+me|show\s+me|look\s+up|search\s+for)\b")
# the opening of a request that isn't the action itself: "can you", "please", "I want you to", ...
FRAME_LEAD = re.compile(
    r"^(?:(?:hey|hi|ok(?:ay)?|so|um+|uh+|oh|alright|please|can\s+you|could\s+you|would\s+you(?:\s+mind)?|will\s+you|"
    r"would\s+you\s+please|i\s+want\s+you\s+to|i\s+need\s+you\s+to|i'd\s+like\s+you\s+to|help\s+me|go\s+ahead\s+and|"
    r"just|quickly|computer)\b[\s,]*)+")
# after "I want to" / "I need to" / "let's": the user's own wish ("I want to listen to jazz")
WISH_LEAD = re.compile(r"^(?:i\s+want\s+to|i\s+wanna|i\s+need\s+to|i'd\s+like\s+to|let's|let\s+me)\s+")
WISH_VERB = re.compile(r"^(?:listen|watch|hear|see|know|look|learn|check|find|read|open|play|search|go)\b")


def names_an_action(text: str) -> bool:
    """A request from the model path must name something this agent does: an action verb it has steps for, or a
    question it answers. "Can you hear about the new restaurant…" asks the listener about its own hearing."""
    t = FRAME_LEAD.sub("", _norm(text)).strip()
    if COMMAND_VERB.match(t) or ASSISTANT_QUESTION.match(t):
        return True
    m = WISH_LEAD.match(t)
    return bool(m) and bool(WISH_VERB.match(t[m.end():]) or COMMAND_VERB.match(t[m.end():]))


# questions the step rules can answer (a web intent with a specific kind), asked directly
ASSISTANT_QUESTION = re.compile(
    r"^(?:what's|what\s+is|whats|how's|how\s+is|how\s+much|how\s+many|what\s+time|when\s+is|where\s+is|who\s+is|"
    r"what\s+does|what\s+are|is\s+it\s+going\s+to|will\s+it|how\s+do\s+you\s+say|how\s+far|how\s+long)\b")
# "uh-huh", "ok", "yeah", "right", "got it", "I see": the listener is following, the reply goes on
BACKCHANNEL = re.compile(
    r"^(?:(?:uh\s*huh|mm+\s*hmm+|mhm+|m+hm+|hmm+|mm+|ok(?:ay)?|yeah|yep|yes|yup|right|sure|got\s+it|i\s+see|alright|"
    r"all\s+right|cool|nice|great|good|oh|ah|wow|really|interesting|makes\s+sense|uh|um)\s*)+$")
EXCLAIM = re.compile(r"^(?:what\s+a|what\s+an|how\s+about|how\s+come|how\s+crazy|how\s+cool|who\s+knows|what\s+if)\b")
BROADCAST = re.compile(r"\b(?:we|we'll|we're|we've|our|us|today|tonight|this week|the show|this show|episode|listeners|"
                       r"viewers|folks|everyone|everybody|you guys|you all|the break|sponsor|mentioned)\b")
SPECIFIC_INTENTS = {"weather", "time", "convert", "currency", "define", "translate", "price", "stock", "crypto",
                    "directions", "news", "music", "video", "sports", "score", "recipe"}


def _only_fillers(t: str) -> bool:
    return all(w in _FILLER_WORDS for w in t.split())


def _rules_parse(text: str, platform: str) -> tuple[list[Any], str] | None:
    from .steps import compile_request

    try:
        return compile_request(text, platform)
    except Exception:  # a rule bug must not take the listener down
        return None


def _weak(step: Any) -> bool:
    """A rule parse that a sentence from a conversation can produce by accident."""
    a = step.args
    if step.type == "read" and not a.get("intent"):
        return True  # any question at all
    if step.type in ("toggle", "setting") and not (a.get("appearance") or a.get("uri") or a.get("pane")) \
            and len(str(a.get("setting", "")).split()) > 3:
        return True
    if step.type in ("type", "click", "key", "select") and not a:
        return True
    return False


def _tail(raw: str, k: int) -> str:
    """The last ``k`` words of ``raw`` with their case (the normalized text lowercases names)."""
    words = re.findall(r"[\w'’.-]+", raw or "")
    return " ".join(words[-k:]).strip(" .") if k else ""


def looks_like_request(raw: str, platform: str = "macos") -> tuple[bool, list[Any], str]:
    """(is a request, rule steps, why). Verb- or frame-anchored, and the step rules parse it (or it is a frame/verb
    utterance the rules don't know, which the splitter then gets: ``why == "unparsed"``)."""
    t = _norm(raw)
    c = clean(raw)
    cn = _norm(c)
    if not cn or _only_fillers(cn):
        return False, [], "filler"
    if EXCLAIM.match(cn):
        return False, [], "exclamation"
    verb = bool(COMMAND_VERB.match(cn))
    frame = bool(REQUEST_FRAME.search(t))
    question = bool(ASSISTANT_QUESTION.match(cn))
    if not (verb or frame or question):
        return False, [], "no command verb or request frame"
    parsed = _rules_parse(c, platform)
    steps = list(parsed[0]) if parsed else []
    if steps and any(_weak(st) for st in steps):
        return True, steps, "unparsed"  # a loose parse ("check out our sponsor" as a toggle): the model decides
    if question and not (verb or frame):
        # a bare question counts only when the rules read it as one they can answer (weather, time, a definition...)
        intents = {str(s.args.get("intent", "")) for s in steps}
        if not intents & SPECIFIC_INTENTS:
            return False, steps, "a question the rules can't place"
    if steps:
        return True, steps, "rules"
    return True, [], "unparsed"


def complete_request(text: str, acting: bool = False, platform: str = "macos") -> bool:
    """The listener's text check: the step rules read all of the transcript as a request with no loose step. "Open Safari and" or "set a timer for" never pass (the listener's dangling-word
    check runs first, and the rules don't parse them)."""
    t = (text or "").strip()
    if not t:
        return False
    from .choices import is_selection

    if is_selection(t):
        return True  # "the second one", "no, the other one": a whole answer to a choice
    if acting:
        # while the agent acts, a whole interrupt phrase ("stop", "wait", "and also mute it", "actually Lisbon") is a
        # finished turn too
        v = rule_kind(t, True, platform)
        if v is not None and v.kind in ("stop", "hold", "resume", "addition") or \
                (v is not None and v.kind == "correction" and v.text):
            return True
    ok, steps, why = looks_like_request(t, platform)
    if ok and why == "rules" and any(_unknown_app(s) for s in steps):
        # "Open Notes and" heard as "Open boatsand." / "Open Safari Ann...": the recognizer folds a dangling "and" into
        # an app name nobody has; the words can't end that turn early (the prosody wait still can)
        return False
    return ok and why == "rules" and bool(steps)


def _known_apps() -> set[str]:
    from .steps import APP_ALIASES

    names = set(APP_ALIASES)
    for mac, win in APP_ALIASES.values():
        names |= {n.lower() for n in (mac, win) if n}
    return names


def _unknown_app(step: Any) -> bool:
    app = step.args.get("app") if step.type == "open" else None
    return bool(app) and str(app).lower() not in _known_apps()


def rule_kind(raw: str, acting: bool, platform: str = "macos", ask_open: bool = False) -> Verdict | None:
    """The rules' verdict, or None when they can't place it (then E4B decides)."""
    t = _norm(raw)
    from ..speech.base import is_stop_intent

    if t and (STOP.match(t) or is_stop_intent(raw)):
        return Verdict("stop", "", reason="stop words")
    if not t or _only_fillers(t):
        return Verdict("other", "", reason="filler")
    if HOLD.match(t):
        return Verdict("hold" if acting else "other", "", reason="hold words")
    if acting and RESUME.match(t):
        return Verdict("resume", "", reason="resume words")
    if ask_open and not acting:
        from .session import VoiceSession

        said = raw.strip().rstrip(".!?…").strip()  # the recognizer's "Yes." / "Okay!"
        if VoiceSession.CONFIRM.match(said) or VoiceSession.NAMED.match(raw.strip()):
            return Verdict("answer", said if VoiceSession.CONFIRM.match(said) else raw.strip(),
                           reason="answers the open question")
    m = CORRECTION_HEAD.match(t)
    if m and m.group("rest") and t[:len(t) - len(m.group("rest"))].split()[-1:] in (["no"], ["nope"], ["nah"], ["noo"]) \
            and not re.search(r"\bno+(?:pe)?\s*[,.;!?-]|\bnah\s*[,.;!?-]", (raw or "").lower()) \
            and not looks_like_request(clean(_tail(raw, len(m.group("rest").split()))), platform)[2] == "rules":
        m = None  # "no idea", "no problem", "no way": a bare "no" without a pause after it is not a correction
    if m:
        words = m.group("rest")
        for _ in range(3):  # stacked markers: "no, I meant Porto", "no no, actually Lisbon"
            m2 = CORRECTION_HEAD.match(words)
            if not (m2 and m2.group("rest") and m2.group("rest") != words):
                break
            words = m2.group("rest")
        rest = clean(_tail(raw, len(words.split())))
        if not acting:
            # idle: "no, open Notes" is a new request; "no, that's wrong" with nothing to fix is not for us
            ok, steps, why = looks_like_request(rest, platform) if rest else (False, [], "empty")
            if ok:
                return Verdict("request", clean(raw), reason="correction marker + request", steps=steps)
            # "actually Lisbon" with nothing running: a correction of the last request, if there was one
            return Verdict("correction", rest, reason="correction marker, idle") if rest else \
                Verdict("other", "", reason="correction with nothing running")
        return Verdict("correction", rest, reason="correction marker")
    if acting:
        m = ADDITION_HEAD.match(t)
        if m and len(m.group("rest").split()) >= 1:
            rest = clean(_tail(raw, len(m.group("rest").split())))
            ok, steps, _ = looks_like_request(rest, platform)
            if ok:
                return Verdict("addition", rest, reason="addition marker", steps=steps)
        if ADDITION_TAIL.search(t):
            words = re.findall(r"[\w'’.-]+", raw)
            cut = len(t.split()) - len(ADDITION_TAIL.sub("", t).split())
            body = clean(" ".join(words[:max(0, len(words) - cut)]))
            ok, steps, _ = looks_like_request(body, platform)
            if ok:
                return Verdict("addition", body, reason="too/as well", steps=steps)
        if CORRECTION_ANY.search(t):
            return Verdict("correction", clean(raw), reason="correction words")
    ok, steps, why = looks_like_request(raw, platform)
    if ok and why == "rules":
        # a whole request said over the agent replaces what it was doing
        return Verdict("correction" if acting else "request", clean(raw), reason="request said over the agent" if acting else "rules",
                       steps=steps)
    if ok:
        return None  # verb or frame, but the rules don't parse it: the model decides
    if why in ("filler", "exclamation", "no command verb or request frame") and len(t.split()) >= 3:
        # content words but no command shape: talk in the room unless the model hears an instruction in it
        return Verdict("other", "", reason=why) if not acting else None
    return Verdict("other", "", reason=why)


CLASSIFY_SYSTEM = (
    "You sort one utterance heard by a voice computer assistant. The assistant {state}. Pick the kind:\n"
    "- request: the user asks the assistant to do or look up something on the computer\n"
    "- stop: the user wants the assistant to stop what it is doing\n"
    "- correction: the user says the assistant got something wrong or wants something different from what it is doing\n"
    "- hold: the user asks the assistant to pause or wait\n"
    "- addition: the user adds one more thing to do after the current task\n"
    "- other: not addressed to the assistant (talking to someone else, thinking aloud, TV, radio, podcast)\n"
    "If unsure between other and anything else, answer other. Return the kind and the words that say what to do "
    "(empty if none)."
)
CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {"kind": {"type": "string", "enum": ["request", "stop", "correction", "hold", "addition", "other"]},
                   "words": {"type": "string"}},
    "required": ["kind", "words"],
    "additionalProperties": False,
}


def is_echo(heard: str, spoken: str) -> bool:
    """The transcript is our own reply coming back: at least three words, and at least 85% of them appear in the
    reply in the same order (recognition drops and swaps a word or two). What a user says over a reply doesn't:
    "open notes" over "I opened Notes" has two words, and different ones."""
    if not spoken:
        return False
    h, r = _norm(heard).split(), _norm(spoken).split()
    if len(h) < 3:
        return False
    prev = [0] * (len(r) + 1)  # longest common subsequence, word level
    for w in h:
        cur = [0]
        for j, v in enumerate(r):
            cur.append(prev[j] + 1 if w == v else max(prev[j + 1], cur[j]))
        prev = cur
    return prev[-1] >= 0.85 * len(h)


class TurnClassifier:
    """Rules first; E4B only when the rules can't place an utterance. ``provider``: a LlamaCppProvider (or None:
    rules only, an unplaceable utterance is then ``other``)."""

    def __init__(self, provider: Any = None, platform: str = "macos", slot: int | None = 2,
                 clock: Callable[[], float] = time.perf_counter, choices: Any = None) -> None:
        self.provider = provider
        self.choices = choices  # choices.ChoiceLog: the last ask's options and the last silent pick
        self.replying: Callable[[], bool] = lambda: False  # a spoken reply is playing (speech/duplex.py)
        self.spoken: Callable[[], str] = lambda: ""  # the reply being spoken or just spoken (ReplyPlayer.recent_text)
        self.platform = platform
        self.slot = slot
        self.clock = clock
        self.model_calls = 0

    def classify(self, raw: str, acting: bool, ask_open: bool = False, request: str = "") -> Verdict:
        t0 = self.clock()
        if is_echo(raw, self.spoken()):
            # the agent's own voice got past the echo cancelling and the gate: never act on it
            return Verdict("other", "", reason="echo of our reply", ms=round((self.clock() - t0) * 1000, 1))
        if not acting and not ask_open and self.replying():
            # a reply that asks something ("Did you mean 20 percent?") takes "yes" / "okay" as the answer, below
            t = _norm(raw)
            if RESUME.match(t) or BACKCHANNEL.match(t):
                return Verdict("other", "", reason="resume words" if RESUME.match(t) else "backchannel",
                               ms=round((self.clock() - t0) * 1000, 1))
        v = self._choice(raw, acting, ask_open, request)
        if v is not None:
            v.ms = round((self.clock() - t0) * 1000, 1)
            return v
        v = rule_kind(raw, acting, self.platform, ask_open)
        if v is None:
            v = self._model(raw, acting, request)
        if not acting and v.kind in ("hold", "addition", "resume"):
            v = Verdict("other", "", v.source, f"{v.kind} with nothing running")
        if not acting and v.kind == "correction" and request and v.text:
            # a correction right after a request finished: do the request again with the new words
            merged = merge_correction(request, v.text)
            ok, steps, _ = looks_like_request(merged, self.platform)
            if ok and merged != request:
                v = Verdict("request", merged, v.source, "follow-up correction of the last request", steps=steps)
        if not acting and v.kind == "correction":
            ok, steps, _ = looks_like_request(v.text or raw, self.platform)
            v = Verdict("request", clean(raw), v.source, "correction with nothing running", steps=steps) if ok else \
                Verdict("other", "", v.source, "correction with nothing running")
        if v.kind == "request" and not v.steps and v.source != "rules":
            ok, steps, _ = looks_like_request(raw, self.platform)
            v.steps = steps
        v.ms = round((self.clock() - t0) * 1000, 1)
        return v

    def _choice(self, raw: str, acting: bool, ask_open: bool, request: str = "") -> Verdict | None:
        """A reply that picks one of the remembered options (choices.py), or None (not a selection: the rules go on).
        Idle, a silent pick counts only inside the follow-up window (the listener passes ``request`` only then)."""
        from .choices import corrected_request, is_selection, pick

        ch = self.choices.current(ask_open and not acting) if self.choices is not None else None
        if ch is not None and ch.source == "pick" and not acting and not request:
            ch = None
        p = pick(raw, ch)
        if p.how == "no" or (ch is not None and ch.source == "pick" and p.label and p.label == ch.chosen):
            return None
        if p.how in ("ordinal", "other", "label") and ch is not None and p.label:
            if ch.source == "ask" and not acting:
                return Verdict("answer", f"I meant {p.label}", reason=f"choice: {p.how} of the open question", choice=ch)
            new = corrected_request(ch, p.label)
            if acting:
                return Verdict("correction", new, reason=f"choice: {p.how} of the last {ch.source}", choice=ch)
            ok, steps, _ = looks_like_request(new, self.platform)
            return Verdict("request", new, reason=f"choice: {p.how} of the last {ch.source}", steps=steps, choice=ch)
        if p.how == "none":
            return Verdict("other", "", reason="choice: none of the options", choice=ch)
        # ambiguous: while acting, the gate asks which one; idle, only a bare selection phrase is held back (it can't
        # be a request), the rest goes on to the rules
        if acting:
            return Verdict("correction", "", reason=f"choice: ambiguous ({p.reason})", choice=ch)
        if is_selection(_norm(raw)) or ch is not None:
            return Verdict("other", "", reason=f"choice: ambiguous ({p.reason})", choice=ch)
        return None

    def _model(self, raw: str, acting: bool, request: str) -> Verdict:
        if self.provider is None:
            return Verdict("other", "", "rules", "unplaced, no model")
        from ..decisions import response_format

        state = (f"is busy doing this request: {request!r}" if request else "is busy with a request") if acting \
            else "is idle, waiting for a request"
        msgs = [{"role": "system", "content": CLASSIFY_SYSTEM.format(state=state)},
                {"role": "user", "content": json.dumps({"utterance": raw})}]
        kw: dict[str, Any] = {"response_format": response_format(CLASSIFY_SCHEMA)}
        if self.slot is not None:
            kw["slot"] = self.slot
        try:
            turn = self.provider.chat(msgs, [], thinking=False, **kw)
            data = json.loads(turn.content)
            self.model_calls += 1
            kind = data.get("kind", "other")
            words = clean(str(data.get("words") or ""))
        except Exception as exc:  # the server is down or the output broke: never act on a guess
            return Verdict("other", "", "e4b-failed", f"{type(exc).__name__}: {exc}"[:200])
        if kind not in ("request", "stop", "correction", "hold", "addition", "other"):
            kind = "other"
        if kind == "request" and not acting:
            ok, steps, why = looks_like_request(raw, self.platform)
            if not ok and why != "unparsed" and not REQUEST_FRAME.search(_norm(raw)):
                return Verdict("other", "", "e4b", f"model said request, but {why}")
            if not (ok and steps) and not names_an_action(raw):
                return Verdict("other", "", "e4b", "model said request, but it names nothing this computer does")
            if BROADCAST.search(_norm(raw)) and not REQUEST_FRAME.search(_norm(raw)):
                # an instruction to this computer is about the user ("me", "my"), not "we"/"our"/"the show"
                return Verdict("other", "", "e4b", "model said request, but it talks like a broadcast")
            return Verdict("request", clean(raw), "e4b", "model", steps=steps)
        if kind == "request" and acting:
            kind = "correction"
        return Verdict(kind, words if kind in ("correction", "addition") else "", "e4b", "model")  # type: ignore[arg-type]


def merge_correction(request: str, words: str) -> str:
    """The request with the correction applied, through cleanup's own "X, actually Y" rule."""
    words = (words or "").strip(" ,.")
    if not words:
        return request
    return clean(f"{request}, actually {words}")
