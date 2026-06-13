"""Template service — renders the outbound message for a given stage from config
(templates.yaml). No copy is hardcoded in logic; versions are recorded on send.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RenderedTemplate:
    key: str
    version: str
    body: str


class TemplateService:
    def __init__(self, templates_by_stage: dict[str, dict]) -> None:
        self._templates = templates_by_stage

    @classmethod
    def from_config(cls, data: dict) -> TemplateService:
        return cls(dict(data.get("templates") or {}))

    def render(self, stage: str) -> RenderedTemplate:
        t = self._templates.get(stage)
        if not t:
            raise KeyError(f"No template configured for stage {stage!r}")
        return RenderedTemplate(
            key=t["key"], version=str(t["version"]), body=" ".join(t["body"].split())
        )
