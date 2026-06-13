"""Dependency-free reply parser. Strips quoted history and signatures so the
contact extractor and classifier only ever see the creator's LATEST reply.

This directly enables the correctness fix: a phone/address in quoted history or a
signature must NOT be mistaken for a contact shared in this reply.
"""
from __future__ import annotations

import re

from core.domain.models import ParsedReply
from core.ports.reply_parser import ReplyParserPort

# Lines that mark the start of quoted history — everything from here down is old.
_QUOTE_MARKERS = [
    re.compile(r"^\s*>"),                                   # ">" quoted lines
    re.compile(r"^\s*On\b.+\bwrote:\s*$", re.IGNORECASE),   # "On <date>, X wrote:"
    re.compile(r"^\s*-+\s*Original Message\s*-+", re.IGNORECASE),
    re.compile(r"^\s*From:\s.+", re.IGNORECASE),            # Outlook header block
    re.compile(r"^\s*Sent:\s.+", re.IGNORECASE),
    re.compile(r"^_{5,}\s*$"),                              # Outlook divider
]

# Standard signature delimiter ("-- " on its own line).
_SIG_DELIM = re.compile(r"^--\s*$")


class HeuristicReplyParser(ReplyParserPort):
    def parse(self, raw_body: str) -> ParsedReply:
        if not raw_body:
            return ParsedReply(latest_reply="")

        lines = raw_body.splitlines()

        # 1) Cut quoted history at the earliest marker.
        quote_idx = next(
            (
                i
                for i, line in enumerate(lines)
                if any(m.search(line) for m in _QUOTE_MARKERS)
            ),
            None,
        )
        quoted_removed = quote_idx is not None
        reply_lines = lines[:quote_idx] if quoted_removed else lines

        # 2) Cut signature at the "-- " delimiter (if present).
        sig_idx = next(
            (i for i, line in enumerate(reply_lines) if _SIG_DELIM.match(line)), None
        )
        signature_removed = sig_idx is not None
        if signature_removed:
            reply_lines = reply_lines[:sig_idx]

        latest = "\n".join(reply_lines).strip()
        return ParsedReply(
            latest_reply=latest,
            quoted_history_removed=quoted_removed,
            signature_removed=signature_removed,
        )
