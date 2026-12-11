"""语音转文字（ASR）：OpenAI 兼容 `/v1/audio/transcriptions`（默认硅基流动 SenseVoiceSmall）。

对应文档：`ARCHITECTURE` §23.14、`docs/53` 批次 5

硬规矩：
  ① 不 import fastapi，可脱离 HTTP 单独测试；
  ② 未配置 Key 时显式抛 `AI_UPSTREAM_ERROR`，绝不编造转写文本；
  ③ 日志只记状态码与异常类名，绝不打印转写原文或密钥（§14.3 隐私红线）。
"""

import logging
from pathlib import Path
from typing import Any

import httpx

from app.config import settings
from app.core.errors import AppError, ErrorCode

logger = logging.getLogger(__name__)

_CONTENT_TYPES: dict[str, str] = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "webm": "audio/webm",
    "ogg": "audio/ogg",
    "flac": "audio/flac",
}


def _resolve_api_key() -> str | None:
    if settings.asr_api_key is not None:
        return settings.asr_api_key.get_secret_value()
    # 同属一个 OpenAI 兼容服务商（如硅基流动）时自动复用 EMBEDDING_API_KEY，减少重复配置
    if (
        settings.embedding_api_key is not None
        and settings.asr_base_url.rstrip("/") == settings.embedding_base_url.rstrip("/")
    ):
        return settings.embedding_api_key.get_secret_value()
    return None


def available() -> bool:
    """是否已具备可用的语音转写 Key。"""
    return _resolve_api_key() is not None


def _endpoint() -> str:
    return f"{settings.asr_base_url.rstrip('/')}/audio/transcriptions"


def content_type_for(filename: str) -> str:
    suffix = Path(filename).suffix.lower().lstrip(".")
    return _CONTENT_TYPES.get(suffix, "application/octet-stream")


async def transcribe(
    content: bytes,
    *,
    filename: str = "audio.wav",
    content_type: str | None = None,
) -> str:
    """把一段音频字节转成中文/多语纯文本。失败抛明确 `AppError`。"""
    api_key = _resolve_api_key()
    if not api_key:
        raise AppError(
            ErrorCode.AI_UPSTREAM_ERROR,
            "语音识别模型未配置（请填 ASR_API_KEY 或硅基流动 EMBEDDING_API_KEY）",
            status_code=502,
        )
    if not content:
        raise AppError(ErrorCode.VALIDATION_ERROR, "音频内容不能为空", status_code=400)

    mime = content_type or content_type_for(filename)
    try:
        async with httpx.AsyncClient(timeout=settings.asr_timeout_s) as client:
            response = await client.post(
                _endpoint(),
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": (filename, content, mime)},
                data={"model": settings.asr_model},
            )
            response.raise_for_status()
            payload: dict[str, Any] = response.json()
    except httpx.TimeoutException as exc:
        logger.warning("asr timeout error=%s", type(exc).__name__)
        raise AppError(ErrorCode.AI_TIMEOUT, "语音转写超时，请稍后重试", status_code=504) from exc
    except httpx.HTTPStatusError as exc:
        logger.warning("asr failed status=%s", exc.response.status_code)
        raise AppError(
            ErrorCode.AI_UPSTREAM_ERROR,
            "语音转写服务暂不可用，请稍后重试",
            status_code=502,
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("asr failed error=%s", type(exc).__name__)
        raise AppError(
            ErrorCode.AI_UPSTREAM_ERROR,
            "语音转写服务请求失败",
            status_code=502,
        ) from exc

    text_out = str(payload.get("text") or "").strip()
    if not text_out:
        raise AppError(ErrorCode.AI_INVALID_OUTPUT, "未识别出有效语音内容", status_code=422)
    return text_out
