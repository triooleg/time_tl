"""Private-chat activity counters. Never record message bodies or names."""

import asyncio
import logging
import time
from typing import Any


def register_activity(router: Any, repository: Any) -> None:
    async def track(event: Any, blocked: bool | None) -> None:
        actor = getattr(event, "from_user", None)
        chat = getattr(event, "chat", None) or getattr(
            getattr(event, "message", None), "chat", None
        )
        if not actor or actor.is_bot or not chat or chat.type != "private" or chat.id != actor.id:
            return
        stamp = int(event.date.timestamp()) if blocked is not None else int(time.time())
        try:
            async with asyncio.timeout(1):
                await repository.record_interaction(actor.id, stamp, blocked)
        except Exception:
            logging.getLogger(__name__).warning("Interaction counter unavailable")

    async def interaction(handler: Any, event: Any, data: Any) -> Any:
        result = await handler(event, data)
        await track(event, None)
        return result

    async def membership(event: Any) -> None:
        if event.new_chat_member.status in {"kicked", "member"}:
            await track(event, event.new_chat_member.status == "kicked")

    router.message.outer_middleware(interaction)
    router.callback_query.outer_middleware(interaction)
    router.my_chat_member.register(membership)
