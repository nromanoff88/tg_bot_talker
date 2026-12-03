import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from aiogram.types import Chat as TgChat, Poll as TgPoll, PollAnswer as TgPollAnswer, User as TgUser
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Group, GroupMember, GroupPoll, GroupPollVote, MemoryEpisode, Message
from app.redis_client import publish_group_event
from app.services.llm_service import create_embedding

logger = logging.getLogger(__name__)


def serialize_group_poll(poll: GroupPoll) -> dict[str, Any]:
    """Сериализует GroupPoll вместе с именами проголосовавших для API и промптов."""
    voters_by_option: dict[int, list[str]] = {}
    for vote in sorted(poll.__dict__.get("votes") or [], key=lambda v: v.updated_at or datetime.min.replace(tzinfo=timezone.utc)):
        label = (vote.voter_name or "").strip() or (f"@{vote.voter_username}" if vote.voter_username else f"user:{vote.telegram_user_id}")
        for opt_idx in vote.option_ids or []:
            voters_by_option.setdefault(int(opt_idx), []).append(label)

    options_out: list[dict[str, Any]] = []
    for raw_opt in poll.options or []:
        if not isinstance(raw_opt, dict):
            continue
        idx = int(raw_opt.get("index", len(options_out)))
        options_out.append(
            {
                "index": idx,
                "text": str(raw_opt.get("text") or ""),
                "voter_count": int(raw_opt.get("voter_count") or 0),
                "voters": voters_by_option.get(idx, []),
            }
        )

    return {
        "id": poll.id,
        "group_id": poll.group_id,
        "telegram_poll_id": poll.telegram_poll_id,
        "telegram_message_id": poll.telegram_message_id,
        "created_by_bot": poll.created_by_bot,
        "creator_name": poll.creator_name or ("Бот" if poll.created_by_bot else "Участник"),
        "question": poll.question,
        "poll_type": poll.poll_type or "regular",
        "is_anonymous": bool(poll.is_anonymous),
        "allows_multiple_answers": bool(poll.allows_multiple_answers),
        "is_closed": bool(poll.is_closed),
        "correct_option_id": poll.correct_option_id,
        "explanation": poll.explanation or "",
        "open_period": poll.open_period,
        "close_date": poll.close_date,
        "total_voter_count": int(poll.total_voter_count or 0),
        "options": options_out,
        "memory_synced_at": poll.memory_synced_at,
        "created_at": poll.created_at,
        "updated_at": poll.updated_at,
    }


def _sse_poll_payload(poll: GroupPoll) -> dict[str, Any]:
    data = serialize_group_poll(poll)
    return {
        **data,
        "id": str(data["id"]),
        "close_date": data["close_date"].isoformat() if data["close_date"] else None,
        "memory_synced_at": data["memory_synced_at"].isoformat() if data["memory_synced_at"] else None,
        "created_at": data["created_at"].isoformat() if data["created_at"] else None,
        "updated_at": data["updated_at"].isoformat() if data["updated_at"] else None,
    }


def build_poll_message_text(poll: GroupPoll) -> str:
    """Компактное текстовое зеркало опроса для Message.text_content."""
    tag = "ВИКТОРИНА" if poll.poll_type == "quiz" else "ОПРОС"
    status = "закрыт" if poll.is_closed else "открыт"
    opts_parts = []
    for opt in poll.options or []:
        if isinstance(opt, dict):
            opts_parts.append(f"{opt.get('text', '')} ({int(opt.get('voter_count') or 0)})")
    opts_str = ", ".join(opts_parts)
    return f"[{tag} ({status}): {poll.question} | Варианты: {opts_str} | Голосов: {int(poll.total_voter_count or 0)}]"


async def sync_poll_mirror_message(session: AsyncSession, poll: GroupPoll) -> None:
    if poll.telegram_message_id is None:
        return
    stmt = select(Message).where(
        Message.group_id == poll.group_id,
        Message.telegram_message_id == poll.telegram_message_id,
    )
    msg = (await session.execute(stmt)).scalars().first()
    if msg is not None:
        msg.text_content = build_poll_message_text(poll)


def _extract_poll_options(tg_poll: TgPoll) -> list[dict[str, Any]]:
    return [
        {
            "index": idx,
            "text": str(opt.text or ""),
            "voter_count": int(opt.voter_count or 0),
        }
        for idx, opt in enumerate(tg_poll.options or [])
    ]


def _resolve_close_date(tg_poll: TgPoll, now_utc: datetime) -> Optional[datetime]:
    raw_cd = getattr(tg_poll, "close_date", None)
    if isinstance(raw_cd, datetime):
        return raw_cd if raw_cd.tzinfo is not None else raw_cd.replace(tzinfo=timezone.utc)
    if isinstance(raw_cd, (int, float)) and raw_cd > 0:
        return datetime.fromtimestamp(float(raw_cd), tz=timezone.utc)
    open_period = getattr(tg_poll, "open_period", None)
    if isinstance(open_period, int) and open_period > 0:
        return now_utc + timedelta(seconds=open_period)
    return None


async def upsert_poll_from_telegram(
    session: AsyncSession,
    group_id: int,
    tg_poll: TgPoll,
    telegram_message_id: Optional[int] = None,
    created_by_bot: bool = False,
    creator_member_id: Optional[uuid.UUID] = None,
    creator_name: str = "",
    commit: bool = True,
) -> GroupPoll:
    """Создаёт или обновляет запись GroupPoll по данным aiogram Poll."""
    now_utc = datetime.now(timezone.utc)
    stmt = select(GroupPoll).options(selectinload(GroupPoll.votes)).where(GroupPoll.telegram_poll_id == tg_poll.id)
    poll = (await session.execute(stmt)).scalars().first()

    options_data = _extract_poll_options(tg_poll)
    close_dt = _resolve_close_date(tg_poll, now_utc)
    poll_type = str(getattr(tg_poll, "type", "regular") or "regular").lower()
    if poll_type not in ("regular", "quiz"):
        poll_type = "regular"

    if poll is None:
        poll = GroupPoll(
            group_id=group_id,
            telegram_poll_id=tg_poll.id,
            telegram_message_id=telegram_message_id,
            created_by_bot=created_by_bot,
            creator_member_id=creator_member_id,
            creator_name=(creator_name or ("Бот" if created_by_bot else "Участник"))[:255],
            question=str(tg_poll.question or "")[:512],
            poll_type=poll_type,
            is_anonymous=bool(tg_poll.is_anonymous),
            allows_multiple_answers=bool(tg_poll.allows_multiple_answers),
            is_closed=bool(tg_poll.is_closed),
            correct_option_id=getattr(tg_poll, "correct_option_id", None),
            explanation=str(getattr(tg_poll, "explanation", None) or ""),
            open_period=getattr(tg_poll, "open_period", None),
            close_date=close_dt,
            options=options_data,
            total_voter_count=int(tg_poll.total_voter_count or 0),
            created_at=now_utc,
            updated_at=now_utc,
            votes=[],
        )
        session.add(poll)
        await session.flush()
    else:
        if telegram_message_id is not None and poll.telegram_message_id is None:
            poll.telegram_message_id = telegram_message_id
        poll.is_closed = bool(tg_poll.is_closed)
        poll.options = options_data
        poll.total_voter_count = int(tg_poll.total_voter_count or 0)
        if getattr(tg_poll, "correct_option_id", None) is not None:
            poll.correct_option_id = tg_poll.correct_option_id
        if getattr(tg_poll, "explanation", None):
            poll.explanation = str(tg_poll.explanation)
        if close_dt is not None and poll.close_date is None:
            poll.close_date = close_dt
        poll.updated_at = now_utc

    await sync_poll_mirror_message(session, poll)
    if commit:
        await session.commit()
        await publish_group_event(group_id, "poll_updated", _sse_poll_payload(poll))
    return poll


async def apply_telegram_poll_update(session: AsyncSession, tg_poll: TgPoll) -> Optional[GroupPoll]:
    """Обновляет счётчики вариантов и статус закрытия опроса по событию Update.poll."""
    stmt = select(GroupPoll).options(selectinload(GroupPoll.votes)).where(GroupPoll.telegram_poll_id == tg_poll.id)
    poll = (await session.execute(stmt)).scalars().first()
    if poll is None:
        return None

    poll.options = _extract_poll_options(tg_poll)
    poll.total_voter_count = int(tg_poll.total_voter_count or 0)
    poll.is_closed = bool(tg_poll.is_closed)
    if getattr(tg_poll, "correct_option_id", None) is not None:
        poll.correct_option_id = tg_poll.correct_option_id
    if getattr(tg_poll, "explanation", None):
        poll.explanation = str(tg_poll.explanation)
    poll.updated_at = datetime.now(timezone.utc)

    await sync_poll_mirror_message(session, poll)
    await session.commit()
    await publish_group_event(poll.group_id, "poll_updated", _sse_poll_payload(poll))
    return poll


def _resolve_voter_identity(tg_answer: TgPollAnswer) -> tuple[Optional[int], str, Optional[str]]:
    user: Optional[TgUser] = getattr(tg_answer, "user", None)
    if user is not None:
        name = " ".join(p for p in (user.first_name, user.last_name) if p).strip() or user.username or f"user:{user.id}"
        return int(user.id), name[:255], user.username

    voter_chat: Optional[TgChat] = getattr(tg_answer, "voter_chat", None)
    if voter_chat is not None:
        name = (voter_chat.title or voter_chat.username or f"chat:{voter_chat.id}").strip()
        return int(voter_chat.id), name[:255], voter_chat.username

    return None, "Участник", None


async def apply_telegram_poll_answer(session: AsyncSession, tg_answer: TgPollAnswer) -> Optional[GroupPoll]:
    """Сохраняет/обновляет/отзывает голос конкретного участника по событию Update.poll_answer."""
    stmt = select(GroupPoll).options(selectinload(GroupPoll.votes)).where(GroupPoll.telegram_poll_id == tg_answer.poll_id)
    poll = (await session.execute(stmt)).scalars().first()
    if poll is None:
        return None

    tg_user_id, voter_name, voter_username = _resolve_voter_identity(tg_answer)
    if tg_user_id is None:
        return None

    member = (
        await session.execute(
            select(GroupMember).where(
                GroupMember.group_id == poll.group_id,
                GroupMember.telegram_user_id == tg_user_id,
            )
        )
    ).scalars().first()
    if member is not None:
        voter_name = member.display_name or voter_name
        voter_username = member.username or voter_username

    existing_vote = next((v for v in (poll.votes or []) if v.telegram_user_id == tg_user_id), None)
    option_ids = [int(x) for x in (tg_answer.option_ids or [])]
    now_utc = datetime.now(timezone.utc)

    if not option_ids:
        if existing_vote is not None:
            poll.votes.remove(existing_vote)
            await session.delete(existing_vote)
    elif existing_vote is not None:
        existing_vote.member_id = member.id if member else existing_vote.member_id
        existing_vote.voter_name = voter_name
        existing_vote.voter_username = voter_username
        existing_vote.option_ids = option_ids
        existing_vote.updated_at = now_utc
    else:
        new_vote = GroupPollVote(
            poll_id=poll.id,
            group_id=poll.group_id,
            telegram_user_id=tg_user_id,
            member_id=member.id if member else None,
            voter_name=voter_name,
            voter_username=voter_username,
            option_ids=option_ids,
            updated_at=now_utc,
        )
        session.add(new_vote)
        poll.votes.append(new_vote)

    if not poll.is_anonymous:
        counts_by_opt: dict[int, int] = {}
        for v in poll.votes:
            for idx in v.option_ids or []:
                counts_by_opt[int(idx)] = counts_by_opt.get(int(idx), 0) + 1
        updated_options = []
        for raw_opt in poll.options or []:
            if not isinstance(raw_opt, dict):
                continue
            opt_idx = int(raw_opt.get("index", len(updated_options)))
            updated_options.append(
                {
                    "index": opt_idx,
                    "text": str(raw_opt.get("text") or ""),
                    "voter_count": counts_by_opt.get(opt_idx, 0),
                }
            )
        poll.options = updated_options
        poll.total_voter_count = len(poll.votes)

    poll.updated_at = now_utc
    await sync_poll_mirror_message(session, poll)
    await session.commit()
    await publish_group_event(poll.group_id, "poll_updated", _sse_poll_payload(poll))
    return poll


def format_poll_for_prompt(poll: GroupPoll, tz_name: Optional[str] = None) -> str:
    """Форматирует свойства, счётчики и проголосовавших для подмешивания в промпт."""
    from app.services.memory_service import format_message_local_ts

    status = "ЗАКРЫТ" if poll.is_closed else "ОТКРЫТ"
    kind_label = "викторина" if poll.poll_type == "quiz" else "опрос"
    anon_label = "анонимный" if poll.is_anonymous else "открытый"
    multi_label = "мультивыбор: да" if poll.allows_multiple_answers else "один вариант"
    created_lbl = format_message_local_ts(poll.created_at, tz_name)
    author = poll.creator_name or ("Бот" if poll.created_by_bot else "Участник")
    total_votes = int(poll.total_voter_count or 0)

    serialized = serialize_group_poll(poll)
    header = (
        f"- [{status} | {kind_label} | {anon_label} | {multi_label} | {created_lbl} | автор: {author}] "
        f"«{poll.question}» (проголосовало: {total_votes}):"
    )
    lines = [header]
    for opt in serialized["options"]:
        opt_idx = opt["index"]
        cnt = opt["voter_count"]
        voters = opt["voters"]
        correct_mark = " ✅ [верный ответ]" if (poll.poll_type == "quiz" and poll.correct_option_id == opt_idx) else ""
        voters_part = f" ({', '.join(voters)})" if voters and not poll.is_anonymous else ""
        lines.append(f"  • {opt['text']}{correct_mark} — {cnt} гол.{voters_part}")
    if poll.poll_type == "quiz" and poll.explanation:
        lines.append(f"  Пояснение викторины: {poll.explanation}")
    return "\n".join(lines)


async def get_group_polls_prompt_data(
    session: AsyncSession,
    group_id: int,
    tz_name: Optional[str] = None,
    limit: int = 5,
) -> tuple[list[dict[str, Any]], str]:
    """Возвращает последние `limit` любых опросов группы (без сканирования таблицы messages)."""
    stmt = (
        select(GroupPoll)
        .options(selectinload(GroupPoll.votes))
        .where(GroupPoll.group_id == group_id)
        .order_by(GroupPoll.created_at.desc())
        .limit(limit)
    )
    polls = list((await session.execute(stmt)).scalars().all())
    if not polls:
        return [], ""

    serialized = [serialize_group_poll(p) for p in polls]
    block = "\n".join(format_poll_for_prompt(p, tz_name) for p in polls)
    return serialized, block


async def maintenance_sync_polls(session: AsyncSession) -> int:
    """
    Фоновая синхронизация опросов:
    1) Закрывает опросы, у которых наступил close_date.
    2) Архивирует завершённые опросы (>= 2 голосов) в MemoryEpisode (pgvector).
    """
    from app.services.memory_service import build_episode_embedding_text

    now_utc = datetime.now(timezone.utc)
    changed = 0

    # 1. Автозакрытие по close_date
    expired_stmt = (
        select(GroupPoll)
        .options(selectinload(GroupPoll.votes))
        .where(
            GroupPoll.is_closed.is_(False),
            GroupPoll.close_date.is_not(None),
            GroupPoll.close_date <= now_utc,
        )
    )
    expired_polls = list((await session.execute(expired_stmt)).scalars().all())
    for poll in expired_polls:
        poll.is_closed = True
        poll.updated_at = now_utc
        await sync_poll_mirror_message(session, poll)
        changed += 1

    # 2. Архивация итогов закрытых опросов в pgvector
    unsynced_stmt = (
        select(GroupPoll)
        .options(selectinload(GroupPoll.votes), selectinload(GroupPoll.group).selectinload(Group.settings))
        .where(
            GroupPoll.is_closed.is_(True),
            GroupPoll.memory_synced_at.is_(None),
            GroupPoll.total_voter_count >= 2,
        )
        .limit(10)
    )
    unsynced_polls = list((await session.execute(unsynced_stmt)).scalars().all())
    for poll in unsynced_polls:
        serialized = serialize_group_poll(poll)
        opts_sorted = sorted(serialized["options"], key=lambda o: o["voter_count"], reverse=True)
        top_summary = "; ".join(
            f"«{o['text']}» ({o['voter_count']} гол."
            + (f": {', '.join(o['voters'])}" if o["voters"] and not poll.is_anonymous else "")
            + ")"
            for o in opts_sorted
        )
        summary = (
            f"В чате прошёл опрос от {poll.creator_name or 'участника'}: «{poll.question}» "
            f"(проголосовало {poll.total_voter_count}). Итоги: {top_summary}."
        )
        participants = sorted(
            {
                v
                for opt in opts_sorted
                for v in opt["voters"]
                if not poll.is_anonymous
            }
        )
        tz_name = poll.group.settings.timezone if poll.group and poll.group.settings else "Europe/Moscow"
        happened_ts = poll.updated_at or poll.created_at or now_utc
        emb_text = build_episode_embedding_text(
            title=f"Опрос: {poll.question[:120]}",
            summary=summary,
            happened_at=happened_ts,
            tz_name=tz_name,
            participants=participants,
        )
        emb = await create_embedding(session, emb_text, emb_type="doc")
        session.add(
            MemoryEpisode(
                group_id=poll.group_id,
                title=f"Итоги опроса: {poll.question[:200]}",
                episode_summary=summary,
                embedding=emb,
                participant_names=participants,
                is_locked=False,
                happened_at=happened_ts,
            )
        )
        poll.memory_synced_at = now_utc
        changed += 1

    if changed > 0:
        await session.commit()
        for poll in expired_polls:
            await publish_group_event(poll.group_id, "poll_updated", _sse_poll_payload(poll))

    return changed
