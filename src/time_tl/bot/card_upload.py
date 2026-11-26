"""Отправка PNG без временных файлов."""

from aiogram.types import BufferedInputFile, Message


async def answer_png(message: Message, png: bytes, *, filename: str, caption: str | None) -> None:
    await message.answer_photo(BufferedInputFile(png, filename=filename), caption=caption)
