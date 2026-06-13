"""Reply-parser factory. Maps the `reply_parser` config string to an
implementation. Falls back to the heuristic parser if talon is unavailable.
"""
from __future__ import annotations

from core.ports.reply_parser import ReplyParserPort

from .heuristic_parser import HeuristicReplyParser


def build_reply_parser(strategy: str = "heuristic") -> ReplyParserPort:
    strategy = (strategy or "heuristic").lower()
    if strategy == "heuristic":
        return HeuristicReplyParser()
    if strategy == "talon":
        from .talon_parser import TalonReplyParser

        try:
            return TalonReplyParser()
        except RuntimeError:
            # Graceful degradation: never break the pipeline over an optional dep.
            return HeuristicReplyParser()
    raise ValueError(f"Unknown reply_parser strategy: {strategy!r}")
