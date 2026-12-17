"""Tests for calling off a queued ticket before a drain takes it."""

from __future__ import annotations

import pytest
from conftest import ADA, BODY, CONTEXT, ORDER_CONFIRMED, Recorder

from notify_dispatch import (
    DispatchError,
    Outbox,
    Recipient,
    SmsAdapter,
    TicketCancelledError,
    TicketState,
)

BEN = Recipient(phone="+492")


def test_a_cancelled_ticket_never_reaches_a_provider(make_dispatcher):
    sms = Recorder()
    outbox = Outbox(make_dispatcher(SmsAdapter(sms)))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    assert outbox.cancel(ticket) is True

    assert ticket.state is TicketState.CANCELLED
    assert ticket.is_cancelled
    assert not ticket.is_pending
    assert not ticket.is_failed
    assert len(outbox) == 0
    assert outbox.drain() == ()
    assert not sms.calls


def test_a_cancelled_ticket_raises_instead_of_a_receipt(make_dispatcher):
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    outbox.cancel(ticket)

    with pytest.raises(TicketCancelledError) as excinfo:
        ticket.result()
    assert excinfo.value.ticket_id == ticket.id
    assert isinstance(excinfo.value, DispatchError)
    assert ticket.receipt is None


def test_waiting_on_a_cancelled_ticket_returns_at_once(make_dispatcher):
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    outbox.cancel(ticket)

    assert ticket.wait(0) is True


def test_a_drained_ticket_is_past_cancelling(make_dispatcher):
    sms = Recorder()
    outbox = Outbox(make_dispatcher(SmsAdapter(sms)))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)
    outbox.drain()

    assert outbox.cancel(ticket) is False

    assert ticket.state is TicketState.SENT
    assert ticket.result().message.body == BODY
    assert sms.calls == [("+491", BODY)]


def test_cancelling_twice_only_settles_the_ticket_once(make_dispatcher):
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    assert outbox.cancel(ticket) is True
    first_error = ticket.error

    assert outbox.cancel(ticket) is False
    assert ticket.state is TicketState.CANCELLED
    assert ticket.error is first_error


def test_a_ticket_another_outbox_holds_is_left_alone(make_dispatcher):
    first = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    second = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    ticket = first.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    assert second.cancel(ticket) is False

    assert ticket.is_pending
    assert first.pending == (ticket,)


def test_the_tickets_queued_around_a_cancelled_one_still_go(make_dispatcher):
    sms = Recorder()
    outbox = Outbox(make_dispatcher(SmsAdapter(sms)))
    first = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)
    second = outbox.enqueue(BEN, ORDER_CONFIRMED, CONTEXT)

    assert outbox.cancel(first) is True
    handled = outbox.drain()

    assert handled == (second,)
    assert second.state is TicketState.SENT
    assert [call[0] for call in sms.calls] == ["+492"]
