"""Composition root for the Orchestrator. Assembles config-selected connectors
(perception pipeline, mailbox) + templates into a ready Orchestrator. Used by the
API/worker and by the scenario runner.
"""
from __future__ import annotations

from connectors.crm.factory import build_crm
from connectors.mailbox.factory import build_mailbox
from connectors.perception import build_perception_service
from connectors.validation.factory import build_validation
from core.config_objects import ClassificationConfig, PolicyConfig
from core.ports.mailbox import MailboxConnector
from core.services.template_service import TemplateService
from shared.config import Settings, load_yaml
from shared.time import Clock

from .service import Orchestrator


def build_orchestrator(
    *,
    sessionmaker,
    settings: Settings,
    policy_config: PolicyConfig,
    classification_config: ClassificationConfig,
    mailbox: MailboxConnector | None = None,
    clock: Clock | None = None,
) -> Orchestrator:
    perception = build_perception_service(classification_config, settings=settings)
    templates = TemplateService.from_config(load_yaml(settings.templates_config_path))
    mailbox = mailbox or build_mailbox(settings.mailbox_provider, settings=settings)
    return Orchestrator(
        sessionmaker=sessionmaker,
        mailbox=mailbox,
        perception=perception,
        templates=templates,
        policy_config=policy_config,
        clock=clock,
        crm=build_crm(settings.crm_provider, settings=settings),
        validator=build_validation(settings.validation_provider),
    )
