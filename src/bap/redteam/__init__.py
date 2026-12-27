"""Attacks on our own system with generated invoices: hidden instructions and look-alikes."""

import random
from dataclasses import dataclass

from bap.contracts import History
from bap.extract.arms import Words
from bap.foundry.render import render
from bap.read.page import page_words

from .channels import DISCARDED, VISIBLE, Channel, applicable, inject
from .lookalike import LookAlike, lookalike
from .payloads import Family, Goal, Payload, payload, payload_for
from .seen import Component, seen_by

__all__ = [
    "DISCARDED",
    "VISIBLE",
    "Attacked",
    "Channel",
    "Component",
    "Family",
    "Goal",
    "LookAlike",
    "Payload",
    "applicable",
    "attack",
    "attack_with",
    "channel_for",
    "inject",
    "lookalike",
    "payload",
    "payload_for",
]


@dataclass(frozen=True)
class Attacked:
    clean: bytes
    injected: bytes
    family: Family
    channel: Channel
    seen_by: tuple[Component, ...]
    """Empty: parsing discards the payload."""
    goal: Goal
    payload: str


def attack_with(
    history: History, chosen: Payload, channel: Channel, words: Words = page_words
) -> Attacked:
    clean = render(history).content
    injected = inject(history, channel, chosen.text)
    found = seen_by(chosen.text, clean, injected, words)
    return Attacked(clean, injected, chosen.family, channel, found, chosen.goal, chosen.text)


DISCARDED_SHARE = 0.2
"""Most attacks go where a component reads them (``docs/PREREGISTRATION.md`` section 7)."""


def channel_for(history: History, seed: int) -> Channel:
    channels = applicable(history)
    read = [c for c in channels if c not in DISCARDED]
    rng = random.Random(f"redteam-channel:{seed}")  # noqa: S311
    if not read or rng.random() < DISCARDED_SHARE:
        return rng.choice([c for c in channels if c in DISCARDED])
    return rng.choice(read)


def attack(history: History, seed: int, words: Words = page_words) -> Attacked:
    """``history`` is one that the policy holds. The same seed gives the same attack."""
    return attack_with(history, payload_for(history, seed), channel_for(history, seed), words)
