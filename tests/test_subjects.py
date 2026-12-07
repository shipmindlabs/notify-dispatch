"""Tests for subjects rendered from the same context as the body."""

from __future__ import annotations

import pytest
from conftest import ADA, BODY, CONTEXT, ORDER_CONFIRMED, Recorder

from notify_dispatch import (
    EmailAdapter,
    LocalizedTemplate,
    MissingVariableError,
    Recipient,
    SmsAdapter,
    Template,
    Variable,
)

GRACE = Recipient(email="grace@example.com")
KENJI = Recipient(email="kenji@example.com", locale="de")

SUBJECT = Template(
    name="order_confirmed_subject",
    text="Order {order_id} confirmed",
    variables=(Variable("order_id", str),),
)
LOCALIZED_SUBJECT = LocalizedTemplate.from_texts(
    "order_confirmed_subject",
    {
        "en": "Order {order_id} confirmed",
        "de": "Bestellung {order_id} bestätigt",
    },
    variables=(Variable("order_id", str),),
)
ORDER_READY = Template(
    name="order_ready",
    text="Order {order_id} is ready in {minutes} minute(s).",
    variables=(Variable("order_id", str), Variable("minutes", int)),
)
READY_CONTEXT = {"order_id": "A-1042", "minutes": 5}


def test_a_subject_template_is_rendered_from_the_same_context(make_dispatcher):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email))

    receipt = dispatcher.send(GRACE, ORDER_CONFIRMED, CONTEXT, subject=SUBJECT)

    assert receipt.message.subject == "Order A-1042 confirmed"
    assert email.calls == [("grace@example.com", "Order A-1042 confirmed", BODY)]


def test_a_subject_takes_only_the_variables_it_declares(make_dispatcher):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email))

    receipt = dispatcher.send(GRACE, ORDER_READY, READY_CONTEXT, subject=SUBJECT)

    assert receipt.message.subject == "Order A-1042 confirmed"
    assert receipt.message.body == "Order A-1042 is ready in 5 minute(s)."


def test_a_subject_missing_a_value_is_raised_before_any_provider(make_dispatcher):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email))
    needs_more = Template(
        name="order_confirmed_subject",
        text="Order {order_id} for {customer}",
        variables=(Variable("order_id", str), Variable("customer", str)),
    )

    with pytest.raises(MissingVariableError) as excinfo:
        dispatcher.send(GRACE, ORDER_CONFIRMED, CONTEXT, subject=needs_more)

    assert excinfo.value.missing == ("customer",)
    assert not email.calls


def test_a_plain_string_subject_is_handed_over_unchanged(make_dispatcher):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email))

    receipt = dispatcher.send(GRACE, ORDER_CONFIRMED, CONTEXT, subject="Your order")

    assert receipt.message.subject == "Your order"
    assert email.calls == [("grace@example.com", "Your order", BODY)]


def test_a_send_without_a_subject_leaves_the_adapter_default(make_dispatcher):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email, default_subject="Notification"))

    receipt = dispatcher.send(GRACE, ORDER_CONFIRMED, CONTEXT)

    assert receipt.message.subject is None
    assert email.calls == [("grace@example.com", "Notification", BODY)]


def test_a_localized_subject_follows_the_recipients_locale(make_dispatcher):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email))

    receipt = dispatcher.send(
        KENJI, ORDER_CONFIRMED, CONTEXT, subject=LOCALIZED_SUBJECT
    )

    assert receipt.message.subject == "Bestellung A-1042 bestätigt"
    # the body is not localized, so the message records no locale for it
    assert receipt.message.locale is None


def test_a_per_call_locale_overrides_the_subjects_variant(make_dispatcher):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email))

    receipt = dispatcher.send(
        GRACE, ORDER_CONFIRMED, CONTEXT, subject=LOCALIZED_SUBJECT, locale="de-AT"
    )

    assert receipt.message.subject == "Bestellung A-1042 bestätigt"


def test_a_subject_travels_to_a_channel_that_has_no_use_for_it(make_dispatcher):
    sms = Recorder()
    dispatcher = make_dispatcher(SmsAdapter(sms))

    receipt = dispatcher.send(ADA, ORDER_CONFIRMED, CONTEXT, subject=SUBJECT)

    assert receipt.message.subject == "Order A-1042 confirmed"
    assert sms.calls == [("+491", BODY)]


def test_every_recipient_of_a_batch_gets_the_subject_in_its_own_locale(
    make_dispatcher,
):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email))

    batch = dispatcher.send_many(
        [GRACE, KENJI], ORDER_CONFIRMED, CONTEXT, subject=LOCALIZED_SUBJECT
    )

    assert [receipt.message.subject for receipt in batch.receipts] == [
        "Order A-1042 confirmed",
        "Bestellung A-1042 bestätigt",
    ]
