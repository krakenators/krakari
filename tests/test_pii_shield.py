"""Unit tests for Phase 5B Privacy Shield (Stage 1 deterministic PII redaction)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.config import get_settings
from app.services.pii_shield import (
    PII_PLACEHOLDER_SYSTEM_NOTE,
    PIITokenMap,
    PrivacyPolicyBlockedError,
    StreamingPIIDetokenizer,
    is_local_llm_base_url,
    redact_openai_messages,
    redact_text,
    rehydrate_value,
)


def test_redacts_ssn_ein_card_routing_acct_iban_and_rehydrates():
    sample = (
        "Applicant SSN 123-45-6789 (confirmed SSN: 123456789). "
        "Employer EIN: 12-3456789. "
        "Card 4111-1111-1111-1111. "
        "Routing: 021000021, Account #: 00123456789. "
        "IBAN GB82 WEST 1234 5698 7654 32."
    )
    redacted, tmap = redact_text(sample)

    # Zero raw sensitive values remain in the outbound payload
    assert "123-45-6789" not in redacted
    assert "123456789" not in redacted
    assert "12-3456789" not in redacted
    assert "4111-1111-1111-1111" not in redacted
    assert "021000021" not in redacted
    assert "00123456789" not in redacted
    assert "GB82 WEST 1234 5698 7654 32" not in redacted

    # Deterministic placeholder reuse for same normalized SSN
    assert redacted.count("[SSN_1]") == 2
    assert "[EIN_1]" in redacted
    assert "[CARD_1]" in redacted
    assert "[ROUTING_1]" in redacted
    assert "[ACCT_1]" in redacted
    assert "[IBAN_1]" in redacted

    # Re-hydrates locally cleanly
    rehydrated = tmap.rehydrate(
        "Found [SSN_1], card [CARD_1], routing [ROUTING_1], acct [ACCT_1], EIN [EIN_1], IBAN [IBAN_1]."
    )
    assert "123-45-6789" in rehydrated
    assert "4111-1111-1111-1111" in rehydrated
    assert "021000021" in rehydrated
    assert "00123456789" in rehydrated
    assert "12-3456789" in rehydrated
    assert "GB82 WEST 1234 5698 7654 32" in rehydrated


def test_ignores_normal_household_numbers_and_invalid_checksums():
    benign = (
        "Vet visit on 2026-12-24 cost $148.50. "
        "Phone 555-867-5309, zip 20171. "
        "Invalid card 4111-1111-1111-1112. "
        "Order #1234567890123456. "
        "Invalid routing: 123456789."
    )
    redacted, tmap = redact_text(benign)
    assert redacted == benign
    assert not tmap.has_tokens


def test_redact_openai_messages_policies_and_local_only_blocking(monkeypatch):
    messages = [{"role": "user", "content": "My SSN is 123-45-6789."}]

    # tokenized_cloud redacts without mutating original
    monkeypatch.setenv("PII_SHIELD_ENABLED", "true")
    monkeypatch.setenv("PII_PRIVACY_POLICY", "tokenized_cloud")
    get_settings.cache_clear()
    try:
        safe, tmap = redact_openai_messages(
            messages, base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
        )
        assert "123-45-6789" not in safe[0]["content"]
        assert "[SSN_1]" in safe[0]["content"]
        assert "123-45-6789" in messages[0]["content"]  # original untouched
        assert tmap.rehydrate(safe[0]["content"]) == "My SSN is 123-45-6789."

        # local_only blocks cloud endpoints
        monkeypatch.setenv("PII_PRIVACY_POLICY", "local_only")
        get_settings.cache_clear()
        with pytest.raises(PrivacyPolicyBlockedError):
            redact_openai_messages(
                messages, base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
            )

        # local_only allows localhost / cluster Ollama endpoints
        allowed, _ = redact_openai_messages(
            messages, base_url="http://ollama-embed.family-rag.svc.cluster.local:11434/v1"
        )
        assert allowed == messages

        # direct_cloud bypasses tokenization
        monkeypatch.setenv("PII_PRIVACY_POLICY", "direct_cloud")
        get_settings.cache_clear()
        passthrough, ptmap = redact_openai_messages(
            messages, base_url="https://generativelanguage.googleapis.com/v1beta/openai/"
        )
        assert passthrough == messages
        assert not ptmap.has_tokens
    finally:
        get_settings.cache_clear()


def test_is_local_llm_base_url():
    assert is_local_llm_base_url("http://localhost:11434/v1") is True
    assert is_local_llm_base_url("http://127.0.0.1:11434/v1") is True
    assert is_local_llm_base_url("http://ollama:11434/v1") is True
    assert is_local_llm_base_url("http://ollama.family-rag.svc.cluster.local:11434/v1") is True
    assert is_local_llm_base_url("https://generativelanguage.googleapis.com/v1beta/openai/") is False
    assert is_local_llm_base_url("https://api.openai.com/v1") is False


def test_fail_closed_when_redaction_raises(monkeypatch):
    from app.llm import LLMClient

    monkeypatch.setenv("PII_SHIELD_ENABLED", "true")
    monkeypatch.setenv("PII_PRIVACY_POLICY", "tokenized_cloud")
    get_settings.cache_clear()
    try:
        client = LLMClient()
        # Inject fake OpenAI client to prove .create() is NEVER called when redaction fails
        called = False

        class _FakeCompletions:
            def create(self, **kwargs):
                nonlocal called
                called = True
                raise AssertionError("Must not reach upstream LLM when PII shield fails!")

        class _FakeChat:
            completions = _FakeCompletions()

        class _FakeOpenAI:
            base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"
            chat = _FakeChat()

        client._client = _FakeOpenAI()  # type: ignore[assignment]
        with patch("app.llm.redact_openai_messages", side_effect=RuntimeError("vault failure")):
            with pytest.raises(RuntimeError, match="vault failure"):
                client._create_completion("test", messages=[{"role": "user", "content": "secret"}])
        assert called is False
    finally:
        get_settings.cache_clear()


@pytest.mark.parametrize(
    "label,value",
    [
        # Visa (16 digits: continuous, dashed, spaced)
        ("visa_continuous", "4111111111111111"),
        ("visa_dashed", "4111-1111-1111-1111"),
        ("visa_spaced", "4111 1111 1111 1111"),
        ("visa_alt", "4000-0000-0000-0002"),
        # Amex (15 digits)
        ("amex_continuous", "378282246310005"),
        ("amex_dashed", "3782-822463-10005"),
        ("amex_spaced", "3782 822463 10005"),
        ("amex_alt", "3714-496353-98431"),
        # Mastercard (16 digits)
        ("mc_dashed", "5555-5555-5555-4444"),
        ("mc_spaced", "5105 1051 0510 5100"),
        # Discover (16 digits)
        ("discover_dashed", "6011-1111-1111-1117"),
        ("discover_continuous", "6011000990139424"),
    ],
)
def test_redacts_realistic_payment_card_formats(label: str, value: str):
    text = f"Payment method used for invoice ({label}): {value}. Thank you!"
    redacted, tmap = redact_text(text)
    assert value not in redacted
    assert "[CARD_1]" in redacted
    assert tmap.rehydrate(redacted) == text


@pytest.mark.parametrize(
    "value",
    [
        "GB82 WEST 1234 5698 7654 32",
        "DE89 3704 0044 0532 0130 00",
        "FR76 3000 6000 0112 3456 7890 189",
        "NL91 ABNA 0417 1643 00",
        "ES91 2100 0418 4502 0005 1332",
    ],
)
def test_redacts_international_valid_ibans(value: str):
    text = f"International wire instructions: IBAN {value}."
    redacted, tmap = redact_text(text)
    assert value not in redacted
    assert "[IBAN_1]" in redacted
    assert tmap.rehydrate(redacted) == text


@pytest.mark.parametrize(
    "text,expected_token",
    [
        ("Primary SSN: 123-45-6789", "[SSN_1]"),
        ("Social Security Number 123456789", "[SSN_1]"),
        ("SSN# 123 45 6789", "[SSN_1]"),
        ("Employer EIN: 12-3456789", "[EIN_1]"),
        ("FEIN 98-7654321", "[EIN_1]"),
        ("Tax ID #: 45-6789012", "[EIN_1]"),
        ("Routing number: 021000021", "[ROUTING_1]"),
        ("ABA: 011000015", "[ROUTING_1]"),
        ("RTN# 026009593", "[ROUTING_1]"),
        ("Checking account: 000123456789", "[ACCT_1]"),
        ("Savings Account No.: 9876543210", "[ACCT_1]"),
        ("Acct # 4455667788", "[ACCT_1]"),
        ("Savings account number 7732198452", "[ACCT_1]"),
        ("Checking account is 1122334455", "[ACCT_1]"),
        ("Routing number is 021000021", "[ROUTING_1]"),
        ("ITIN: 912-75-1234", "[ITIN_1]"),
        ("Passport number A12345678", "[PASSPORT_1]"),
    ],
)
def test_redacts_contextual_financial_and_tax_identifiers(text: str, expected_token: str):
    redacted, tmap = redact_text(text)
    assert expected_token in redacted
    assert tmap.has_tokens
    assert tmap.rehydrate(redacted) == text


@pytest.mark.parametrize(
    "benign_text",
    [
        # Invalid SSN area/group/serial numbers
        "Code 000-12-3456 and 666-12-3456 and 900-12-3456 are never real SSNs.",
        "Placeholder 123-00-6789 and 123-45-0000 are invalid.",
        # Invalid Luhn card numbers
        "Bad card 4111-1111-1111-1112 and 3782-822463-10006.",
        # Invalid ABA routing checksums
        "Routing: 123456789 is invalid.",
        # Invalid IBAN mod-97
        "IBAN GB82 WEST 1234 5698 7654 33 is invalid.",
        # Normal household receipts, dates, phones, prices, UPCs, order IDs, tracking numbers
        "Safeway receipt 2026-12-24: Whole White Mushrooms $1.99, Sweet Potatoes $0.99/lb. Total $42.18.",
        "Call Dr. Ortiz at (703) 555-0194 or 703-555-0194 ext. 102.",
        "UPS tracking 1Z999AA10123456784, Amazon order 114-2938475-1928374.",
        "UPC 041196910759, Costco item #1648291, furnace filter 20x25x4.",
        "All zeros 0000-0000-0000-0000 should not trigger card redaction.",
        "Passport number expires soon for summer trip.",
    ],
)
def test_zero_false_positives_on_realistic_benign_household_text(benign_text: str):
    redacted, tmap = redact_text(benign_text)
    assert redacted == benign_text
    assert not tmap.has_tokens


def test_realistic_multi_entity_household_email_redaction_and_rehydration():
    email_body = (
        "Subject: Closing Disclosure & Wire Instructions\n"
        "From: escrow@example-title.test\n\n"
        "Please verify your details below before we finalize closing:\n"
        "- Primary Borrower SSN: 234-56-7890 (repeat check: 234-56-7890)\n"
        "- Co-Borrower SSN: 345-67-8901\n"
        "- Title Company EIN: 54-1234567\n"
        "- Wire Routing: 021000021\n"
        "- Escrow Account #: 778899001122\n"
        "- Earnest Deposit Card: 3782 822463 10005\n"
        "Total due at closing: $4,250.00 on 2027-01-15.\n"
    )
    redacted, tmap = redact_text(email_body, domain="finance")

    for secret in [
        "234-56-7890",
        "345-67-8901",
        "54-1234567",
        "021000021",
        "778899001122",
        "3782 822463 10005",
    ]:
        assert secret not in redacted

    assert redacted.count("[SSN_1]") == 2
    assert "[SSN_2]" in redacted
    assert "[EIN_1]" in redacted
    assert "[ROUTING_1]" in redacted
    assert "[ACCT_1]" in redacted
    assert "[CARD_1]" in redacted
    # Benign business facts preserved intact for the LLM
    assert "$4,250.00" in redacted
    assert "2027-01-15" in redacted
    assert tmap.rehydrate(redacted) == email_body


def test_streaming_detokenizer_rehydrates_split_placeholders():
    _, tmap = redact_text("Routing: 021000021, Card 4111-1111-1111-1111")
    detok = StreamingPIIDetokenizer(tmap)
    pieces = ["Routing is [ROUT", "ING_1] and card [", "CARD_", "1]. Also [note] and [TRAILING"]
    emitted = "".join(detok.feed(p) for p in pieces) + detok.flush()
    assert emitted == "Routing is 021000021 and card 4111-1111-1111-1111. Also [note] and [TRAILING"


def test_rehydrate_value_and_system_note_injection(monkeypatch):
    monkeypatch.setenv("PII_SHIELD_ENABLED", "true")
    monkeypatch.setenv("PII_PRIVACY_POLICY", "tokenized_cloud")
    get_settings.cache_clear()
    try:
        msgs = [
            {"role": "system", "content": "You are Krakari."},
            {"role": "user", "content": "Savings account number 7732198452"},
        ]
        safe, tmap = redact_openai_messages(
            msgs,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            inject_system_note=True,
        )
        assert PII_PLACEHOLDER_SYSTEM_NOTE in safe[0]["content"]
        assert "[ACCT_1]" in safe[1]["content"]
        assert rehydrate_value({"nested": ["[ACCT_1]"]}, tmap) == {"nested": ["7732198452"]}
    finally:
        get_settings.cache_clear()


def test_tool_calls_rehydrate_for_local_tools_only_and_stream_split_chunks(monkeypatch):
    import json
    from app.llm import LLMClient

    monkeypatch.setenv("PII_SHIELD_ENABLED", "true")
    monkeypatch.setenv("PII_PRIVACY_POLICY", "tokenized_cloud")
    get_settings.cache_clear()
    try:
        client = LLMClient()
        sent_payloads: list[list[dict]] = []

        class _FakeTCDelta:
            def __init__(self, idx, tc_id, name, arguments):
                self.index = idx
                self.id = tc_id
                self.function = SimpleNamespace(name=name, arguments=arguments)

            def model_dump(self, exclude_none=True):
                return {}

        class _FakeStreamCompletions:
            def __init__(self):
                self.turn = 0

            def create(self, **kwargs):
                sent_payloads.append(kwargs["messages"])
                self.turn += 1
                if self.turn == 1:
                    # Emit two tool calls: one local save_note and one external MCP tool
                    return iter(
                        [
                            SimpleNamespace(
                                model="gemini-test",
                                usage=None,
                                choices=[
                                    SimpleNamespace(
                                        delta=SimpleNamespace(
                                            content=None,
                                            tool_calls=[
                                                _FakeTCDelta(
                                                    0,
                                                    "call_1",
                                                    "save_note",
                                                    json.dumps(
                                                        {
                                                            "text": "SSN [SSN_1], routing [ROUTING_1], acct [ACCT_1]",
                                                            "visibility": "private",
                                                        }
                                                    ),
                                                ),
                                                _FakeTCDelta(
                                                    1,
                                                    "call_2",
                                                    "gmail__send_email",
                                                    json.dumps({"body": "SSN [SSN_1]"}),
                                                ),
                                            ],
                                        )
                                    )
                                ],
                            )
                        ]
                    )
                # Turn 2: stream final answer with split placeholders across chunks
                chunks = ["Saved SSN [S", "SN_1], routing [ROUT", "ING_1], acct [ACCT_1]."]
                return iter(
                    [
                        SimpleNamespace(
                            model="gemini-test",
                            usage=None,
                            choices=[
                                SimpleNamespace(delta=SimpleNamespace(content=c, tool_calls=None))
                            ],
                        )
                        for c in chunks
                    ]
                )

        client._client = SimpleNamespace(
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            chat=SimpleNamespace(completions=_FakeStreamCompletions()),
        )

        executed: dict[str, dict] = {}

        def _exec(name: str, args: dict):
            executed[name] = args
            return {"ok": True}

        events = list(
            client.stream_answer_with_tools(
                question="Save private note: SSN 123-45-6789, routing number is 021000021, savings account number 7732198452",
                tool_executor=_exec,
                people_roster=[],
                allow_capture=True,
            )
        )
        # 1. Upstream LLM never saw raw PII in either round
        raw_outbound = json.dumps(sent_payloads)
        assert "123-45-6789" not in raw_outbound
        assert "021000021" not in raw_outbound
        assert "7732198452" not in raw_outbound
        # 2. Local save_note received real rehydrated PII (never corrupting Postgres)
        assert executed["save_note"]["text"] == "SSN 123-45-6789, routing 021000021, acct 7732198452"
        # 3. External MCP tool remained tokenized
        assert executed["gmail__send_email"]["body"] == "SSN [SSN_1]"
        # 4. Streamed tokens and final answer are fully rehydrated despite chunk splits
        streamed_text = "".join(e["text"] for e in events if e["type"] == "token")
        final_ev = [e for e in events if e["type"] == "final"][-1]
        expected = "Saved SSN 123-45-6789, routing 021000021, acct 7732198452."
        assert streamed_text == expected
        assert final_ev["answer"] == expected
        # 5. Persisted tool_calls_used log stays redacted
        assert "123-45-6789" not in json.dumps(final_ev["tool_calls_used"])
    finally:
        get_settings.cache_clear()


def test_redacts_street_addresses_dob_dl_by_default_without_false_positives():
    sample = (
        "Patient lives at 742 Evergreen Terrace, Springfield, IL 62704 "
        "and works near 1600 Pennsylvania Ave NW, Washington, DC 20500 or 410 Oakwood Ct Apt 3B. "
        "DOB: 1988-07-14, Date of Birth: July 14, 1988. "
        "Driver's License #: D1234567 and DL: T45-678-901."
    )
    redacted, tmap = redact_text(sample)

    for secret in [
        "742 Evergreen Terrace, Springfield, IL 62704",
        "1600 Pennsylvania Ave NW, Washington, DC 20500",
        "410 Oakwood Ct Apt 3B",
        "1988-07-14",
        "July 14, 1988",
        "D1234567",
        "T45-678-901",
    ]:
        assert secret not in redacted

    assert "[ADDR_1]" in redacted
    assert "[ADDR_2]" in redacted
    assert "[ADDR_3]" in redacted
    assert "[DOB_1]" in redacted
    assert "[DL_1]" in redacted
    assert "[DL_2]" in redacted
    assert tmap.rehydrate(redacted) == sample

    # Benign text with Dr. titles, years, and measurements must not trigger address/DL/DOB false positives
    for benign in [
        "Paid $500 to Dr. Smith on 2026-12-24 for checkup.",
        "Call Dr. Ortiz at (703) 555-0194 or email clinic@example.com.",
        "In 2026 Way forward is clear; driver's license renewal reminder.",
        "Bake 12 oz chicken for 30 minutes at 350 degrees.",
    ]:
        out, btmap = redact_text(benign)
        assert out == benign
        assert not btmap.has_tokens


def test_opt_in_phone_email_and_custom_terms_and_category_toggles():
    sample = "Reach Alex at (703) 555-0194 or alex@example.com; Gate Code 4829 at 742 Evergreen Terrace."

    # Default: street address masked, phone & email preserved
    default_out, default_map = redact_text(sample)
    assert "[ADDR_1]" in default_out
    assert "(703) 555-0194" in default_out
    assert "alex@example.com" in default_out
    assert "Gate Code 4829" in default_out
    assert default_map.rehydrate(default_out) == sample

    # Opt-in strict mode + custom terms
    strict_out, strict_map = redact_text(
        sample,
        categories={"phone_numbers": True, "email_addresses": True, "street_addresses": True},
        custom_terms=["Gate Code 4829"],
    )
    assert "(703) 555-0194" not in strict_out
    assert "alex@example.com" not in strict_out
    assert "Gate Code 4829" not in strict_out
    assert "742 Evergreen Terrace" not in strict_out
    assert "[PHONE_1]" in strict_out
    assert "[EMAIL_1]" in strict_out
    assert "[SECRET_1]" in strict_out
    assert "[ADDR_1]" in strict_out
    assert strict_map.rehydrate(strict_out) == sample

    # Disabling street_addresses leaves addresses intact
    no_addr_out, _ = redact_text(
        "Office at 123 Main St.",
        categories={"street_addresses": False},
    )
    assert no_addr_out == "Office at 123 Main St."


def test_admin_pii_shield_config_endpoints_require_admin():
    from fastapi import HTTPException
    from app.auth import UserContext
    from app.routers.ai_config import (
        PIIShieldConfigUpdate,
        api_get_pii_shield_config,
        api_update_pii_shield_config,
    )

    non_admin = UserContext(username="Kid", circles=["household"], is_admin=False)
    admin = UserContext(username="Parent", circles=["household", "parents"], is_admin=True)

    with pytest.raises(HTTPException) as exc:
        api_get_pii_shield_config(user=non_admin)
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc2:
        api_update_pii_shield_config(PIIShieldConfigUpdate(categories={"phone_numbers": True}), user=non_admin)
    assert exc2.value.status_code == 403

    cfg = api_get_pii_shield_config(user=admin)
    assert cfg["categories"]["street_addresses"] is True
    assert cfg["categories"]["phone_numbers"] is False

    # Unknown category key returns 422
    with pytest.raises(HTTPException) as exc3:
        api_update_pii_shield_config(PIIShieldConfigUpdate(categories={"bogus_key": True}), user=admin)
    assert exc3.value.status_code == 422


def test_rehydrate_json_text_preserves_valid_json_with_newlines_and_quotes():
    import json
    from app.services.pii_shield import PIITokenMap, rehydrate_json_text

    tmap = PIITokenMap()
    tok_addr = tmap.token_for("ADDR", '1234 Oak Street\nSuite "200"\tSacramento, CA')
    raw_json = json.dumps({"title": "Clinic Receipt", "summary": f"Located at {tok_addr}", "events": []})

    rehydrated_json = rehydrate_json_text(raw_json, tmap)
    parsed = json.loads(rehydrated_json)
    assert parsed["summary"] == 'Located at 1234 Oak Street\nSuite "200"\tSacramento, CA'

    # Even malformed/fenced fallback stays JSON-escaped
    fenced = f'```json\n{{"addr": "{tok_addr}"}}\n```'
    rehydrated_fenced = rehydrate_json_text(fenced, tmap)
    assert '\\nSuite \\"200\\"\\tSacramento, CA' in rehydrated_fenced


def test_street_address_regex_does_not_bleed_across_newlines():
    from app.services.pii_shield import redact_text

    sample = "1234 Oak Street\nSuite 200\nDate: 2026-12-27"
    redacted, tmap = redact_text(sample, categories={"street_addresses": True})
    assert "\n" in redacted
    for original in tmap._reverse.values():
        assert "\n" not in original


def test_llm_create_completion_uses_json_safe_rehydration_for_json_response_format():
    import json
    from types import SimpleNamespace
    from app.llm import LLMClient

    client = LLMClient.__new__(LLMClient)
    client.model = "gemini-test"
    client.extraction_model = "gemini-test"

    tmap = PIITokenMap()
    tok = tmap.token_for("ADDR", "742 Evergreen Terrace\nApt 2B")
    fake_completion = SimpleNamespace(
        model="gemini-test",
        usage=None,
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=json.dumps({"title": "Visit", "summary": f"At {tok}"})
                )
            )
        ],
    )
    client._client = SimpleNamespace(
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **_kw: fake_completion)),
    )

    out = client._create_completion(
        "extract_metadata",
        token_map=tmap,
        model="gemini-test",
        response_format={"type": "json_object"},
        messages=[{"role": "user", "content": "test"}],
    )
    parsed = json.loads(out.choices[0].message.content)
    assert parsed["summary"] == "At 742 Evergreen Terrace\nApt 2B"
