import io
import random
import string
from typing import AsyncGenerator, Optional, Sequence

import qrcode
import valkey.asyncio as valkey
from fastapi import Request

from .schema import RESERVED_KEYS
from .variable import emoji_list, get_db_pool, templates

redis_client = None
ascii_digits = string.ascii_letters + string.digits
digits = string.digits


async def get_redis():
    global redis_client
    if redis_client is None:
        redis_client = valkey.Valkey(connection_pool=get_db_pool())
    return redis_client


# noinspection PyPep8Naming
def HTTP_404(request: Request):
    return templates.TemplateResponse(
        request,
        "404.html",
        status_code=404,
        headers={"Cache-Control": "no-store"},
    )


async def _generate_unique_key(
    alphabet: Sequence[str], length: int, max_attempts: int
) -> AsyncGenerator[str, None]:
    db = await get_redis()
    current_length = length

    while True:
        candidates = [
            "".join(random.choices(alphabet, k=current_length))
            for _ in range(max_attempts)
        ]
        valid_candidates = [
            candidate
            for candidate in candidates
            if candidate.lower() not in RESERVED_KEYS
        ]

        if valid_candidates:
            pipe = db.pipeline()
            for candidate in valid_candidates:
                pipe.exists(candidate)
            results = await pipe.execute()

            for candidate, exists in zip(valid_candidates, results):
                if not exists:
                    yield candidate
                    return

        current_length += 1


async def generate_key(
    length: int = 4, max_attempts: int = 5
) -> AsyncGenerator[str, None]:
    async for key in _generate_unique_key(ascii_digits, length, max_attempts):
        yield key
        return


async def generate_number_key(
    length: int = 6, max_attempts: int = 5
) -> AsyncGenerator[str, None]:
    async for key in _generate_unique_key(digits, length, max_attempts):
        yield key
        return


async def generate_emoji_key(
    length: int = 1, max_attempts: int = 5
) -> AsyncGenerator[str, None]:
    async for key in _generate_unique_key(emoji_list, length, max_attempts):
        yield key
        return


# noinspection PyTypeChecker
def generate_qr_code_image(
    data: str,
    version: Optional[int] = 1,
    error_correction: Optional[int] = 0,
    box_size: Optional[int] = 10,
    border: Optional[int] = 4,
    mask_pattern: Optional[int] = 0,
):
    img = qrcode.make(
        data,
        version=1 if version is None else version,
        error_correction=0 if error_correction is None else error_correction,
        box_size=10 if box_size is None else box_size,
        border=4 if border is None else border,
        image_factory=None,
        mask_pattern=mask_pattern,
    )
    img_byte_array = io.BytesIO()
    img.save(img_byte_array)
    img_byte_array.seek(0)
    return img_byte_array
