"""Async handler tests for buyer and admin flows (requires pytest + python-telegram-bot)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from telegram.ext import ConversationHandler

from lottery_bot.admin_handlers import admin_callback_router, admin_command
from lottery_bot.buyer_handlers import (
    CHECKOUT_ACCOUNT,
    CHECKOUT_ADDRESS,
    CHECKOUT_NAME,
    CHECKOUT_PHONE,
    CHECKOUT_SCREENSHOT,
    buyer_callback_router,
    checkout_invalid_screenshot,
    checkout_receive_account,
    checkout_receive_address,
    checkout_receive_name,
    checkout_receive_phone,
    checkout_receive_screenshot,
    checkout_start,
    start_command,
)
from lottery_bot.config import Settings
from lottery_bot.db import LotteryDatabase
from lottery_bot.models import RequestStatus


def _make_context(db: LotteryDatabase, settings: Settings, user_data: dict | None = None) -> MagicMock:
    ctx = MagicMock()
    ctx.bot_data = {"db": db, "settings": settings}
    ctx.user_data = {} if user_data is None else user_data
    ctx.bot = MagicMock()
    ctx.bot.send_photo = AsyncMock()
    ctx.bot.send_message = AsyncMock()
    return ctx


@pytest.mark.asyncio
async def test_buyer_checkout_and_admin_approve_flow(tmp_path) -> None:
    db = LotteryDatabase(tmp_path / "bot.db", pending_lock_minutes=30)
    settings = Settings(bot_token="123:test", admin_user_id=999, database_path=tmp_path / "bot.db")

    lottery = db.create_lottery(
        title="Mega Raffle",
        banner_file_id=None,
        total_tickets=5,
        ticket_price=15.0,
        payment_account="ACCT 123",
        announcement="Good luck!",
        prize_tiers=[("1st", "$100")],
        open_immediately=True,
    )

    buyer_ctx = _make_context(db, settings)

    # /start registers user
    msg_start = MagicMock()
    msg_start.reply_text = AsyncMock()
    await start_command(
        SimpleNamespace(
            message=msg_start,
            effective_user=SimpleNamespace(id=50, username="buyer1", first_name="Sam"),
        ),
        buyer_ctx,
    )
    assert 50 in db.get_all_user_ids()

    # Toggle ticket #2 and #4
    for tid in (2, 4):
        q = MagicMock()
        q.data = f"buyer:toggle:{tid}:0"
        q.answer = AsyncMock()
        q.edit_message_text = AsyncMock()
        await buyer_callback_router(SimpleNamespace(callback_query=q), buyer_ctx)
    assert buyer_ctx.user_data["selected_tickets"] == {2, 4}

    # Start checkout
    q_chk = MagicMock()
    q_chk.data = "buyer:checkout"
    q_chk.answer = AsyncMock()
    q_chk.edit_message_text = AsyncMock()
    state = await checkout_start(SimpleNamespace(callback_query=q_chk), buyer_ctx)
    assert state == CHECKOUT_NAME

    # Invalid name retries same step
    bad_name_msg = MagicMock(text="1", reply_text=AsyncMock())
    assert (
        await checkout_receive_name(SimpleNamespace(message=bad_name_msg), buyer_ctx)
        == CHECKOUT_NAME
    )

    # Valid steps
    name_msg = MagicMock(text="Sam Buyer", reply_text=AsyncMock())
    assert (
        await checkout_receive_name(SimpleNamespace(message=name_msg), buyer_ctx)
        == CHECKOUT_ADDRESS
    )

    addr_msg = MagicMock(text="45 River Road", reply_text=AsyncMock())
    assert (
        await checkout_receive_address(SimpleNamespace(message=addr_msg), buyer_ctx)
        == CHECKOUT_PHONE
    )

    phone_msg = MagicMock(text="+15551234567", reply_text=AsyncMock())
    assert (
        await checkout_receive_phone(SimpleNamespace(message=phone_msg), buyer_ctx)
        == CHECKOUT_ACCOUNT
    )

    acct_msg = MagicMock(text="SENDER-99", reply_text=AsyncMock())
    assert (
        await checkout_receive_account(SimpleNamespace(message=acct_msg), buyer_ctx)
        == CHECKOUT_SCREENSHOT
    )

    # Text instead of photo stays on screenshot step
    non_photo_msg = MagicMock(reply_text=AsyncMock())
    assert (
        await checkout_invalid_screenshot(SimpleNamespace(message=non_photo_msg), buyer_ctx)
        == CHECKOUT_SCREENSHOT
    )

    # Photo upload locks tickets and notifies admin
    photo_msg = MagicMock(
        photo=[SimpleNamespace(file_id="shot_file_99")],
        reply_text=AsyncMock(),
    )
    end_state = await checkout_receive_screenshot(
        SimpleNamespace(
            message=photo_msg,
            effective_user=SimpleNamespace(id=50, username="buyer1"),
        ),
        buyer_ctx,
    )
    assert end_state == ConversationHandler.END
    buyer_ctx.bot.send_photo.assert_awaited_once()

    pending = db.get_pending_requests(lottery.lottery_id)
    assert len(pending) == 1
    req_id = pending[0].request_id

    # Non-admin blocked from /admin
    non_admin_msg = MagicMock(reply_text=AsyncMock())
    await admin_command(
        SimpleNamespace(
            message=non_admin_msg,
            callback_query=None,
            effective_user=SimpleNamespace(id=50),
        ),
        buyer_ctx,
    )
    assert "Unauthorized" in non_admin_msg.reply_text.call_args[0][0]

    # Admin approves request
    admin_ctx = _make_context(db, settings)
    q_app = MagicMock()
    q_app.data = f"admin:approve:{req_id}"
    q_app.answer = AsyncMock()
    q_app.message = MagicMock(photo=[SimpleNamespace(file_id="shot_file_99")])
    q_app.edit_message_caption = AsyncMock()

    await admin_callback_router(
        SimpleNamespace(callback_query=q_app, effective_user=SimpleNamespace(id=999)),
        admin_ctx,
    )
    assert db.get_request(req_id).status == RequestStatus.APPROVED
    admin_ctx.bot.send_message.assert_awaited_once()
