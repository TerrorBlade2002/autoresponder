"""Phase 2 end-to-end: raw email -> PerceptionService (parse+extract+classify) ->
policy engine decision. Uses the real composition root (build_perception_service)
with heuristic parser + rule extractor + hybrid classifier (MockLLM). Proves the
perception layer and the engine agree on every golden fixture, including the
signature/quoted-history false-positive guard and the confidence gate.
"""
from __future__ import annotations

from datetime import UTC, datetime

from connectors.perception import build_perception_service
from core.domain.enums import Intent, LeadStatus, PolicyDecision
from core.domain.models import Classification, InboundEvent, LeadState
from core.services.perception_service import PerceptionService
from core.services.policy_engine import decide
from harness.mock_llm import MockClassifier, MockLLMConnector
from shared.config import get_settings

NOW = datetime(2026, 6, 7, tzinfo=UTC)


def _decide_for(perceived, policy_config):
    event = InboundEvent(
        classification=perceived.classification,
        contact=perceived.contact,
        received_at=NOW,
    )
    return decide(LeadState(status=LeadStatus.NEW), event, policy_config)


def test_pipeline_interested_no_contact_sends_stage1(
    classification_config, policy_config, load_email
):
    svc = build_perception_service(classification_config, settings=get_settings())
    perceived = svc.perceive(load_email("interested_no_contact.txt"))
    # Signature/quoted phone+address must NOT register as shared.
    assert perceived.contact.whatsapp_present is False
    assert perceived.contact.address_present is False
    decision = _decide_for(perceived, policy_config)
    assert decision.decision == PolicyDecision.SEND_INITIAL_REPLY.value


def test_pipeline_shares_whatsapp_is_partial(
    classification_config, policy_config, load_email
):
    svc = build_perception_service(classification_config, settings=get_settings())
    perceived = svc.perceive(load_email("shares_whatsapp.txt"))
    assert perceived.contact.whatsapp_present is True
    assert perceived.contact.address_present is False
    assert _decide_for(perceived, policy_config).new_status is LeadStatus.PARTIAL_DETAILS


def test_pipeline_shares_both_is_complete(
    classification_config, policy_config, load_email
):
    svc = build_perception_service(classification_config, settings=get_settings())
    perceived = svc.perceive(load_email("shares_both.txt"))
    assert perceived.contact.whatsapp_present is True
    assert perceived.contact.address_present is True
    assert _decide_for(perceived, policy_config).new_status is LeadStatus.DETAILS_COMPLETE


def test_pipeline_not_interested(classification_config, policy_config, load_email):
    svc = build_perception_service(classification_config, settings=get_settings())
    perceived = svc.perceive(load_email("not_interested.txt"))
    assert _decide_for(perceived, policy_config).new_status is LeadStatus.NOT_INTERESTED


def test_pipeline_offer_question_sends_stage1_and_flags(
    classification_config, policy_config, load_email
):
    svc = build_perception_service(classification_config, settings=get_settings())
    perceived = svc.perceive(load_email("offer_question.txt"))
    decision = _decide_for(perceived, policy_config)
    assert decision.decision == PolicyDecision.SEND_INITIAL_REPLY.value
    assert decision.requires_human_review is True


def test_confidence_gate_routes_low_confidence_to_human(
    classification_config, policy_config
):
    """A genuinely ambiguous reply the LLM is unsure about -> needs_human."""
    from connectors.extraction.factory import build_contact_extractor
    from connectors.parsing.factory import build_reply_parser

    # MockClassifier returns a deliberately low-confidence classification.
    low_conf = MockClassifier(
        fixed=Classification(intent=Intent.INTERESTED_MISSING_DETAILS, confidence=0.30)
    )
    svc = PerceptionService(
        build_reply_parser("heuristic"),
        build_contact_extractor(classification_config),
        low_conf,
    )
    perceived = svc.perceive("hmm, maybe, idk, depends")
    decision = _decide_for(perceived, policy_config)
    assert decision.new_status is LeadStatus.NEEDS_HUMAN
    assert decision.metadata.get("low_confidence") is True


def test_hybrid_short_circuits_on_clear_rule_hit(classification_config):
    """Rule-confident inputs should not call the LLM at all (cost control)."""
    llm = MockLLMConnector()
    svc = build_perception_service(classification_config, settings=get_settings(), llm=llm)
    svc.perceive("Not interested, please remove me.")
    assert llm.calls == []  # rule short-circuited; LLM untouched
