"""文件存储：算哈希、落盘、删除、读回。

对应文档：specs/03-ingest.md 5.1

三条硬规则：
  ① 路径只由 `user_id` / `raw_input_id` 拼，**绝不拼用户可控的字符串**（防 ../ 穿越）
  ② 落盘按 `data/uploads/{user_id}/` 分目录——越权拿不到别人的截图
  ③ 删文件不抛异常：文件系统不支持回滚，删不掉只记 WARNING
"""

import hashlib
import logging
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

# 允许的图片与音频后缀。判断靠字节魔数嗅探，不盲信 content-type
ALLOWED_IMAGE_SUFFIX = {"jpg", "jpeg", "png", "webp"}
ALLOWED_AUDIO_SUFFIX = {"mp3", "wav", "m4a", "webm", "ogg", "flac", "mp4"}
ALLOWED_SUFFIX = ALLOWED_IMAGE_SUFFIX | ALLOWED_AUDIO_SUFFIX


def upload_root() -> Path:
    """上传根目录。测试里可以指到临时目录。"""
    return Path(settings.data_dir) / "uploads"


def compute_hash(content: bytes) -> str:
    """算内容的 sha256 十六进制串，用于去重。"""
    return hashlib.sha256(content).hexdigest()


# 图片头魔数 → 后缀。不信 content-type，只信字节。
_MAGIC = (
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
)


def sniff_image_suffix(content: bytes) -> str | None:
    """按魔数判断图片类型。识别不出返回 None。

    投喂接口和对话接口都要用，所以放在这里，两边共用一份规则。
    """
    for magic, suffix in _MAGIC:
        if content.startswith(magic):
            return suffix
    if len(content) > 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "webp"
    return None


def sniff_audio_suffix(content: bytes, filename: str | None = None) -> str | None:
    """按字节魔数识别音频格式（mp3 / wav / m4a / webm / ogg / flac / mp4）。识别不出返回 None。"""
    if len(content) < 4:
        return None
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WAVE":
        return "wav"
    if content[:4] == b"OggS":
        return "ogg"
    if content[:4] == b"fLaC":
        return "flac"
    if content[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if content[:3] == b"ID3" or (content[0] == 0xFF and (content[1] & 0xE0) == 0xE0):
        return "mp3"
    if len(content) >= 12 and content[4:8] == b"ftyp":
        ext = Path(filename or "").suffix.lower().lstrip(".")
        return "mp4" if ext == "mp4" else "m4a"
    return None


def save_upload(user_id: int, raw_input_id: int, content: bytes, suffix: str) -> str:
    """写文件并返回相对路径（存进 raw_inputs.file_path）。"""
    suffix = suffix.lower().lstrip(".")
    if suffix not in ALLOWED_SUFFIX:
        raise ValueError(f"unsupported suffix: {suffix}")

    folder = upload_root() / str(user_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{raw_input_id}.{suffix}"
    path.write_bytes(content)
    return str(path)


def read_file(file_path: str) -> bytes | None:
    """读回原图。只有「文件不存在」才返回 None（用户可能关了"保留原图"）。

    权限不足、路径是目录这类 OSError 往上抛：吞掉的话上层会当成"没有图"，
    模型对着空材料返回空结果，材料被静默标成 done 而不是 failed（2026-12-07，R1-48）。
    """
    try:
        return Path(file_path).read_bytes()
    except FileNotFoundError:
        return None


def delete_file(file_path: str | None, *, person_id: int | None = None) -> bool:
    """删磁盘文件。成功或本来就没有都返回 True，真失败返回 False。"""
    if not file_path:
        return True
    try:
        Path(file_path).unlink(missing_ok=True)
        return True
    except OSError as exc:
        # 隐私红线：日志里只出现 id，不出现路径（路径含 user_id 但更细）
        logger.warning("delete file failed person_id=%s error=%s", person_id, type(exc).__name__)
        return False
