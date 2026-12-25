"""Edge cases where the newest features meet the ones they were added to.

Cancelling is a race against a drain, a zoned window is read by routing, by a
batch and by a queue, and an opt-out can arrive after a send was queued. Each
feature has a suite of its own; what is collected here is what happens between
them.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone

import pytest
from conftest import (
    ADA,
    BODY,
    CONTEXT,
    NIGHT,
    NOW,
    ORDER_CONFIRMED,
    OVERNIGHT,
    Recorder,
)

from notify_dispatch import (
    Channel,
    DedupStore,
    DeliveryError,
    DuplicateSendError,
    EmailAdapter,
    MissingVariableError,
    Outbox,
    PushAdapter,
    QuietHours,
    QuietHoursError,
    Recipient,
    SmsAdapter,
    SuppressedError,
    Template,
    TicketState,
    Urgency,
    Variable,
    Worker,
)

TIMEOUT = 5.0

BEN = Recipient(phone="+492")
CLEO = Recipient(phone="+493")

TOKYO = timezone(timedelta(hours=9))
KOLKATA = timezone(timedelta(hours=5, minutes=30))
NEW_YORK = timezone(timedelta(hours=-5))

NIGHT_IN_TOKYO = QuietHours(start=time(22, 0), end=time(7, 0), tz=TOKYO)
NIGHT_IN_UTC = QuietHours(start=time(22, 0), end=time(7, 0), tz=timezone.utc)

NEEDS_CUSTOMER = Template(
    "order_confirmed_subject",
    "Order for {customer}",
    (Variable("customer", str),),
)


def utc(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, 1, hour, minute, tzinfo=timezone.utc)


def test_a_ticket_in_the_hands_of_a_provider_is_past_cancelling(make_dispatcher):
    answers: list[bool] = []

    def provider(phone: str, body: str) -> str:
        answers.append(outbox.cancel(ticket))
        return "sms-1"

    outbox = Outbox(make_dispatcher(SmsAdapter(provider)))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    outbox.drain()

    assert answers == [False]
    assert ticket.state is TicketState.SENT
    assert ticket.result().reference == "sms-1"


def test_a_ticket_cancelled_during_a_drain_is_not_reached_by_it(make_dispatcher):
    handed: list[str] = []

    def provider(phone: str, body: str) -> str:
        handed.append(phone)
        outbox.cancel(second)
        return "sms-1"

    outbox = Outbox(make_dispatcher(SmsAdapter(provider)))
    first = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)
    second = outbox.enqueue(BEN, ORDER_CONFIRMED, CONTEXT)

    assert outbox.drain() == (first,)

    assert handed == ["+491"]
    assert first.is_sent
    assert second.is_cancelled


def test_cancelling_a_failed_ticket_keeps_the_error_it_failed_with(make_dispatcher):
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder(failures=99))))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)
    outbox.drain()
    error = ticket.error

    assert outbox.cancel(ticket) is False

    assert ticket.state is TicketState.FAILED
    assert isinstance(error, DeliveryError)
    assert ticket.error is error


def test_a_cancelled_ticket_does_not_count_towards_a_drain_limit(make_dispatcher):
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    first = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)
    second = outbox.enqueue(BEN, ORDER_CONFIRMED, CONTEXT)
    third = outbox.enqueue(CLEO, ORDER_CONFIRMED, CONTEXT)
    outbox.cancel(first)

    assert outbox.drain(limit=1) == (second,)
    assert outbox.pending == (third,)


def test_two_identical_sends_are_two_tickets_to_cancel(make_dispatcher):
    sms = Recorder()
    outbox = Outbox(make_dispatcher(SmsAdapter(sms)))
    first = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)
    second = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    assert outbox.cancel(second) is True

    assert first.is_pending
    assert outbox.drain() == (first,)
    assert len(sms.calls) == 1


def test_a_cancelled_ticket_never_claims_its_dedup_key(make_dispatcher):
    sms = Recorder()
    dispatcher = make_dispatcher(SmsAdapter(sms))
    outbox = Outbox(dispatcher)
    cancelled = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT, dedup_key="evt-1")
    outbox.cancel(cancelled)
    outbox.drain()

    assert len(dispatcher.dedup) == 0

    again = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT, dedup_key="evt-1")
    outbox.drain()

    assert not again.result().duplicate
    assert len(sms.calls) == 1


def test_cancelling_releases_a_thread_waiting_on_the_ticket(make_dispatcher):
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    with ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(ticket.wait, TIMEOUT)
        assert outbox.cancel(ticket) is True
        assert waiting.result(TIMEOUT) is True

    assert ticket.is_cancelled


def test_only_one_of_two_cancelling_threads_is_told_it_won(make_dispatcher):
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(pool.map(outbox.cancel, [ticket, ticket]))

    assert sorted(answers) == [False, True]
    assert ticket.is_cancelled


def test_an_outbox_emptied_by_cancelling_has_nothing_to_wait_for(make_dispatcher):
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    outbox.cancel(ticket)

    assert not outbox.wait(timeout=0)
    assert outbox.pending == ()


def test_a_worker_sends_only_what_was_not_cancelled(make_dispatcher):
    sms = Recorder()
    outbox = Outbox(make_dispatcher(SmsAdapter(sms)))
    cancelled = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)
    kept = outbox.enqueue(BEN, ORDER_CONFIRMED, CONTEXT)
    outbox.cancel(cancelled)

    with Worker(outbox, interval=0.01):
        assert kept.wait(TIMEOUT)

    assert cancelled.is_cancelled
    assert kept.is_sent
    assert sms.calls == [("+492", BODY)]


def test_a_cancelled_ticket_says_so(make_dispatcher):
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder())))
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    outbox.cancel(ticket)

    assert "cancelled" in repr(ticket)
    assert ticket.id in str(ticket.error)


@pytest.mark.parametrize(
    ("moment", "quiet"),
    [
        (utc(12, 59), False),
        (utc(13, 0), True),
        (utc(21, 59), True),
        (utc(22, 0), False),
    ],
)
def test_the_edges_of_a_zoned_window_are_those_of_its_own_clock(moment, quiet):
    # 22:00 to 07:00 in Tokyo is 13:00 to 22:00 in UTC
    assert NIGHT_IN_TOKYO.covers(moment) is quiet


def test_a_zone_off_by_half_an_hour_is_converted_to_the_minute():
    window = QuietHours(start=time(22, 0), end=time(7, 0), tz=KOLKATA)

    assert not window.covers(utc(16, 29))
    assert window.covers(utc(16, 30))


def test_one_instant_reads_the_same_from_every_zone():
    instant = utc(13, 0)

    assert NIGHT_IN_TOKYO.covers(instant.astimezone(TOKYO))
    assert NIGHT_IN_TOKYO.covers(instant.astimezone(NEW_YORK))


def test_a_zoned_window_on_one_channel_routes_to_the_next(make_dispatcher):
    push, sms = Recorder(), Recorder()
    dispatcher = make_dispatcher(PushAdapter(push), SmsAdapter(sms))
    recipient = Recipient(
        device_token="tok",
        phone="+81",
        quiet_hours=QuietHours(
            start=time(22, 0), end=time(7, 0), channels=(Channel.PUSH,), tz=TOKYO
        ),
    )

    at_night = dispatcher.send(recipient, ORDER_CONFIRMED, CONTEXT, now=utc(15))
    by_day = dispatcher.send(recipient, ORDER_CONFIRMED, CONTEXT, now=utc(23))

    assert at_night.channel is Channel.SMS
    assert by_day.channel is Channel.PUSH


def test_an_urgent_send_never_reads_the_window_at_all(make_dispatcher):
    sms = Recorder()
    dispatcher = make_dispatcher(SmsAdapter(sms))
    recipient = Recipient(phone="+81", quiet_hours=NIGHT_IN_TOKYO)

    # a naive moment would be refused if the zoned window were consulted
    receipt = dispatcher.send(
        recipient, ORDER_CONFIRMED, CONTEXT, now=NIGHT, urgency=Urgency.URGENT
    )

    assert receipt.message.urgency is Urgency.URGENT
    assert len(sms.calls) == 1


def test_a_refused_naive_moment_leaves_the_dedup_key_free(make_dispatcher):
    sms = Recorder()
    dispatcher = make_dispatcher(SmsAdapter(sms))
    recipient = Recipient(phone="+81", quiet_hours=NIGHT_IN_TOKYO)

    with pytest.raises(ValueError):
        dispatcher.send(recipient, ORDER_CONFIRMED, CONTEXT, dedup_key="evt-1")

    assert len(dispatcher.dedup) == 0
    assert not sms.calls


def test_a_refused_naive_moment_does_not_end_a_drain(make_dispatcher):
    sms = Recorder()
    outbox = Outbox(make_dispatcher(SmsAdapter(sms)))
    zoned = outbox.enqueue(
        Recipient(phone="+81", quiet_hours=NIGHT_IN_TOKYO), ORDER_CONFIRMED, CONTEXT
    )
    plain = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    assert outbox.drain() == (zoned, plain)

    assert zoned.is_failed
    assert isinstance(zoned.error, ValueError)
    assert plain.is_sent
    assert sms.calls == [("+491", BODY)]


def test_a_batch_reads_one_moment_on_each_recipients_clock(make_dispatcher):
    sms = Recorder()
    dispatcher = make_dispatcher(SmsAdapter(sms))
    in_tokyo = Recipient(phone="+81", quiet_hours=NIGHT_IN_TOKYO)
    in_utc = Recipient(phone="+44", quiet_hours=NIGHT_IN_UTC)

    batch = dispatcher.send_many(
        [in_utc, in_tokyo], ORDER_CONFIRMED, CONTEXT, now=utc(23)
    )

    assert [result.is_sent for result in batch] == [False, True]
    assert batch.failures[0].recipient is in_utc
    error = batch.failures[0].error
    assert isinstance(error, QuietHoursError)
    assert error.until == time(7, 0, tzinfo=timezone.utc)
    assert sms.calls == [("+81", BODY)]


def test_quiet_hours_are_read_when_a_ticket_is_drained(make_dispatcher, clock):
    clock.now = NIGHT
    outbox = Outbox(make_dispatcher(SmsAdapter(Recorder())), clock=clock)
    ticket = outbox.enqueue(
        Recipient(phone="+491", quiet_hours=OVERNIGHT), ORDER_CONFIRMED, CONTEXT
    )

    clock.advance(timedelta(hours=10))
    outbox.drain()

    assert ticket.enqueued_at == NIGHT
    assert ticket.is_sent


def test_a_moment_pinned_on_a_ticket_outlives_the_night(make_dispatcher, clock):
    sms = Recorder()
    outbox = Outbox(make_dispatcher(SmsAdapter(sms)), clock=clock)
    ticket = outbox.enqueue(
        Recipient(phone="+491", quiet_hours=OVERNIGHT),
        ORDER_CONFIRMED,
        CONTEXT,
        now=NIGHT,
    )

    outbox.drain()

    assert isinstance(ticket.error, QuietHoursError)
    assert not sms.calls


def test_an_opt_out_after_enqueueing_still_stops_the_send(make_dispatcher):
    sms = Recorder()
    dispatcher = make_dispatcher(SmsAdapter(sms))
    outbox = Outbox(dispatcher)
    ticket = outbox.enqueue(ADA, ORDER_CONFIRMED, CONTEXT)

    dispatcher.suppressions.suppress("+491", reason="unsubscribed")
    outbox.drain()

    assert ticket.is_failed
    assert isinstance(ticket.error, SuppressedError)
    assert not sms.calls


def test_a_key_in_flight_settles_only_its_own_recipient(make_dispatcher):
    store = DedupStore()
    store.claim("evt-1:+491", at=NOW)
    sms = Recorder()
    dispatcher = make_dispatcher(SmsAdapter(sms), dedup=store)

    batch = dispatcher.send_many(
        [ADA, BEN],
        ORDER_CONFIRMED,
        CONTEXT,
        dedup_key=lambda recipient: f"evt-1:{recipient.phone}",
    )

    assert [result.is_sent for result in batch] == [False, True]
    assert isinstance(batch.failures[0].error, DuplicateSendError)
    assert sms.calls == [("+492", BODY)]

    in_flight = store.get("evt-1:+491", at=NOW)
    assert in_flight is not None
    assert in_flight.is_pending


def test_a_repeat_does_not_render_its_subject(make_dispatcher):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email))
    recipient = Recipient(email="a@example.com")
    dispatcher.send(
        recipient, ORDER_CONFIRMED, CONTEXT, subject="Your order", dedup_key="evt-1"
    )

    repeat = dispatcher.send(
        recipient,
        ORDER_CONFIRMED,
        CONTEXT,
        subject=NEEDS_CUSTOMER,
        dedup_key="evt-1",
    )

    assert repeat.duplicate
    assert repeat.message.subject == "Your order"
    assert len(email.calls) == 1


def test_a_subject_that_cannot_be_rendered_frees_the_key(make_dispatcher):
    email = Recorder()
    dispatcher = make_dispatcher(EmailAdapter(email))
    recipient = Recipient(email="a@example.com")

    with pytest.raises(MissingVariableError):
        dispatcher.send(
            recipient,
            ORDER_CONFIRMED,
            CONTEXT,
            subject=NEEDS_CUSTOMER,
            dedup_key="evt-1",
        )

    assert len(dispatcher.dedup) == 0
    assert len(dispatcher.dead_letters) == 0
    assert not email.calls
