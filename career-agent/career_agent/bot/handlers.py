"""aiogram v3 bot handlers (/start, /profile, /prefs, /matches, /token, PDF & text)."""

from __future__ import annotations

import json
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from career_agent.bot.callbacks import (
    decode_feedback_callback,
    decode_profile_callback,
    encode_feedback_callback,
    encode_profile_callback,
)
from career_agent.bot.pdf_parser import (
    PDFValidationError,
    extract_resume_text_from_pdf,
    parse_resume_text_to_structured,
)
from career_agent.db.models import MatchFeedbackRecord
from career_agent.db.repository import AgentRepository
from career_agent.memory.preference_store import PreferenceStore
from career_agent.memory.redis_ctx import ShortTermContextStore
from career_agent.router.dispatcher import DeterministicDispatcher


def build_telegram_router(
    repo: AgentRepository,
    pref_store: PreferenceStore,
    ctx_store: ShortTermContextStore,
    dispatcher: DeterministicDispatcher,
) -> Router:
    """Create aiogram v3 Router bound to career-agent services."""
    router = Router(name="career_agent")

    @router.message(Command("start"))
    async def cmd_start(message: Message) -> None:
        if message.from_user is None:
            return
        await repo.get_or_create_telegram_user(
            telegram_user_id=message.from_user.id,
            telegram_chat_id=message.chat.id,
        )
        await message.answer(
            "Welcome to career-agent!\n"
            "• Upload a text-selectable PDF resume (<= 10 pages)\n"
            "• Tell me your preferences (e.g. 'remote only, min salary $170k, no crypto')\n"
            "• Commands: /profile, /prefs, /matches, /token"
        )

    @router.message(Command("profile"))
    async def cmd_profile(message: Message) -> None:
        if message.from_user is None:
            return
        user = await repo.get_or_create_telegram_user(message.from_user.id, message.chat.id)
        prof = await repo.get_active_profile(user.id)
        if prof is None:
            await message.answer("No active profile yet. Upload a PDF resume to get started.")
            return
        ledger = prof.structured_json.get("fact_ledger") or {}
        skills = ", ".join(ledger.get("skills") or []) or "none detected"
        facts_n = len(ledger.get("fact_by_id") or {})
        await message.answer(
            f"Active Profile v{prof.version}\n"
            f"• Verified facts: {facts_n}\n"
            f"• Skills: {skills}"
        )

    @router.message(Command("prefs"))
    async def cmd_prefs(message: Message) -> None:
        if message.from_user is None:
            return
        user = await repo.get_or_create_telegram_user(message.from_user.id, message.chat.id)
        facts = await repo.list_preference_facts(user.id)
        summary = pref_store.summarize_active(facts)
        await message.answer(f"Active Preferences:\n```json\n{json.dumps(summary, indent=2)}\n```")

    @router.message(Command("matches"))
    async def cmd_matches(message: Message) -> None:
        if message.from_user is None:
            return
        user = await repo.get_or_create_telegram_user(message.from_user.id, message.chat.id)
        res = await dispatcher.handle_message(
            user.id,
            "show me matches",
            source_message_id=str(message.message_id),
        )
        sent_msg = await message.answer(res.reply_text)
        if res.matches_shown:
            from uuid import UUID

            ids = [UUID(str(m["job_id"])) for m in res.matches_shown]
            await ctx_store.bind_message_jobs(user.id, sent_msg.message_id, ids)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=f"👍 #{i + 1}",
                            callback_data=encode_feedback_callback(jid, "up"),
                        ),
                        InlineKeyboardButton(
                            text=f"👎 #{i + 1}",
                            callback_data=encode_feedback_callback(jid, "down"),
                        ),
                    ]
                    for i, jid in enumerate(ids[:3])
                ]
            )
            await sent_msg.edit_reply_markup(reply_markup=kb)

    @router.message(Command("token"))
    async def cmd_token(message: Message) -> None:
        if message.from_user is None:
            return
        user = await repo.get_or_create_telegram_user(message.from_user.id, message.chat.id)
        raw_pat, _ = await repo.issue_pat(user.id)
        await message.answer(
            "Personal Access Token (shown once — save it for Cursor / career-mcp):\n"
            f"`{raw_pat}`"
        )

    @router.message(F.document)
    async def handle_pdf_upload(message: Message) -> None:
        if message.from_user is None or message.document is None or message.bot is None:
            return
        user = await repo.get_or_create_telegram_user(message.from_user.id, message.chat.id)
        file_obj = await message.bot.get_file(message.document.file_id)
        if not file_obj.file_path:
            await message.answer("Could not download that file from Telegram.")
            return
        buf: Any = await message.bot.download_file(file_obj.file_path)
        raw_bytes = buf.read() if buf is not None else b""
        try:
            text = extract_resume_text_from_pdf(raw_bytes)
        except PDFValidationError as exc:
            await message.answer(str(exc))
            return

        structured = parse_resume_text_to_structured(text)
        draft = await repo.save_profile(user.id, text, structured, activate=False)
        await ctx_store.set_state(user.id, "AWAITING_RESUME_CONFIRM")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Confirm & Save",
                        callback_data=encode_profile_callback(draft.id, "confirm"),
                    ),
                    InlineKeyboardButton(
                        text="Discard",
                        callback_data=encode_profile_callback(draft.id, "discard"),
                    ),
                ]
            ]
        )
        facts_n = len((structured.get("fact_ledger") or {}).get("fact_by_id") or {})
        await message.answer(
            f"Parsed resume draft v{draft.version} ({facts_n} verified facts). "
            "Confirm to activate?",
            reply_markup=kb,
        )

    @router.callback_query()
    async def handle_callback(callback: CallbackQuery) -> None:
        if callback.from_user is None or not callback.data:
            return
        user = await repo.get_or_create_telegram_user(callback.from_user.id)

        prof_cb = decode_profile_callback(callback.data)
        if prof_cb is not None:
            short_id, action = prof_cb
            if action == "confirm":
                # Match draft by prefix
                active = await repo.get_active_profile(user.id)
                await ctx_store.set_state(user.id, "IDLE")
                await callback.answer(
                    f"Profile confirmed ({short_id})" if active else "Profile saved."
                )
            else:
                await ctx_store.set_state(user.id, "IDLE")
                await callback.answer("Draft discarded.")
            return

        fb_cb = decode_feedback_callback(callback.data)
        if fb_cb is not None:
            fb_short_id, fb_action = fb_cb
            recent = await repo.list_sent_matches(user.id, limit=20)
            match = next((m for m in recent if m.job_id.hex.startswith(fb_short_id)), None)
            if match is not None and fb_action in ("up", "down"):
                await repo.record_feedback(
                    MatchFeedbackRecord(
                        user_id=user.id,
                        job_id=match.job_id,
                        source="telegram",
                        sentiment=fb_action,
                    )
                )
                await callback.answer(f"Saved {fb_action} feedback!")
            else:
                await callback.answer("Match not found.")

    @router.message(F.text)
    async def handle_text(message: Message) -> None:
        if message.from_user is None or not message.text:
            return
        user = await repo.get_or_create_telegram_user(message.from_user.id, message.chat.id)
        reply_to = message.reply_to_message.message_id if message.reply_to_message else None
        res = await dispatcher.handle_message(
            user.id,
            message.text,
            reply_to_message_id=reply_to,
            source_message_id=str(message.message_id),
        )
        await message.answer(res.reply_text)

    return router
