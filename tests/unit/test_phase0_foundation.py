"""Phase 0 smoke tests: enums, config loading, clock, swappable classifier,
and the fake mailbox — all without Postgres/Redis/network.
"""
from __future__ import annotations

from core.config_objects import ClassificationConfig, PolicyConfig
from core.domain.enums import TERMINAL_STATUSES, Intent, LeadStatus
from shared.time import FrozenClock


def test_nine_canonical_statuses():
    assert len(LeadStatus) == 9
    assert LeadStatus.AWAITING_DETAILS in LeadStatus
    assert LeadStatus.NEW not in TERMINAL_STATUSES
    assert LeadStatus.FAILED in TERMINAL_STATUSES


def test_policy_config_defaults_are_from_yaml(policy_config: PolicyConfig):
    # Reconciled cadence rule must hold.
    assert policy_config.cadence.max_followups == 1
    assert policy_config.cadence.max_automated_messages == 2
    assert policy_config.cadence.followup_delay_hours == 24
    # Documented default behaviors.
    assert policy_config.rules.partial_details_behavior == "stop_handoff"
    assert policy_config.rules.offer_question_behavior == "stage1_and_flag"


def test_frozen_clock_fast_forwards_without_sleeping():
    clock = FrozenClock()
    start = clock.now()
    clock.advance(days=1)
    assert (clock.now() - start).total_seconds() == 24 * 3600


def test_rule_classifier_uses_config_keywords(classification_config: ClassificationConfig):
    from connectors.llm.rule_based_classifier import RuleBasedClassifier

    clf = RuleBasedClassifier(classification_config)
    assert clf.classify("Not interested, thanks").intent is Intent.NOT_INTERESTED
    interested = clf.classify("Interested! share more details")
    assert interested.intent is Intent.INTERESTED_MISSING_DETAILS
    assert clf.classify("can we continue on email?").intent is Intent.CONTINUE_ON_EMAIL
    assert clf.classify("zzz nothing here").intent is Intent.UNKNOWN


def test_classifier_factory_swaps_strategy(classification_config: ClassificationConfig):
    from connectors.llm.factory import build_classifier
    from harness.mock_llm import MockLLMConnector

    rule = build_classifier(classification_config, strategy_override="rule")
    assert rule.name == "RuleBasedClassifier"

    hybrid = build_classifier(
        classification_config, llm=MockLLMConnector(), strategy_override="hybrid"
    )
    # Ambiguous text -> hybrid escalates to (mock) LLM and still returns an intent.
    result = hybrid.classify("hmm, tell me about the retainer?")
    assert result.intent in set(Intent)


def test_fake_mailbox_inject_send_and_unread_state():
    from harness.fake_mailbox import FakeMailboxConnector

    mb = FakeMailboxConnector()
    mb.inject_inbound(mailbox_id="m1", thread_id="t1", body="Interested!")
    assert mb.unread["t1"] is True

    mb.send_reply("m1", "t1", "Could you share your WhatsApp and address?")
    mb.mark_read("m1", "t1")
    assert mb.unread["t1"] is False
    assert len(mb.sent) == 1

    mb.mark_unread("m1", "t1")
    mb.apply_label("m1", "t1", "AutoResponder/Needs Human")
    assert mb.unread["t1"] is True
    assert "AutoResponder/Needs Human" in mb.labels["t1"]
