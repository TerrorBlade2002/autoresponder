"""ReplyParserPort — extracts the latest reply from a raw email body, stripping
quoted history and signatures. Swappable: HeuristicReplyParser (no deps, default)
or TalonReplyParser (Mailgun talon/claw, production). Core never hand-rolls this
inline — it depends on this port.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from core.domain.models import ParsedReply


class ReplyParserPort(ABC):
    @abstractmethod
    def parse(self, raw_body: str) -> ParsedReply:
        """Return the latest reply text with quoted history + signature removed."""

    @property
    def name(self) -> str:
        return self.__class__.__name__
