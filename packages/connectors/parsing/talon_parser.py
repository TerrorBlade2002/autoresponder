"""TalonReplyParser — production reply parser using Mailgun talon (or the lighter
`claw` fork). Seam defined now; enable with the `parsing` extra on a supported
runtime (talon's cchardet dep currently has no wheel on Python 3.13).
"""
from __future__ import annotations

from core.domain.models import ParsedReply
from core.ports.reply_parser import ReplyParserPort


class TalonReplyParser(ReplyParserPort):
    def __init__(self) -> None:
        try:
            import talon  # noqa: PLC0415
            from talon import quotations  # noqa: PLC0415

            talon.init()
            self._quotations = quotations
        except Exception as exc:  # pragma: no cover - depends on optional extra
            raise RuntimeError(
                "TalonReplyParser requires the `parsing` extra (talon). It is "
                "unavailable here; use reply_parser: heuristic instead."
            ) from exc

    def parse(self, raw_body: str) -> ParsedReply:  # pragma: no cover - optional
        reply = self._quotations.extract_from_plain(raw_body or "")
        return ParsedReply(
            latest_reply=(reply or "").strip(), quoted_history_removed=True
        )
