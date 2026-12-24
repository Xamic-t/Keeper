"""表格与文本安全清洗工具：防 CSV/XLSX 公式注入与 ZIP 炸弹（v1.0.6）。"""

from __future__ import annotations

import io
import zipfile
from typing import Any

from app.core.errors import AppError, ErrorCode

# Excel/LibreOffice/Google Sheets 触发公式求值的前缀字符
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n")

# XLSX（本质为 ZIP）解压安全上限，防 ZIP 炸弹耗尽内存
MAX_XLSX_ENTRIES = 200
MAX_XLSX_UNCOMPRESSED_BYTES = 30 * 1024 * 1024  # 30 MB
MAX_XLSX_COMPRESSION_RATIO = 100.0


def neutralize_formula_cell(value: Any) -> str:
    """对导出到 CSV/XLSX 的单元格做公式注入中和（前缀单引号，含前导空白后公式符）。"""
    if value is None:
        return ""
    text = str(value)
    if text and (text[0] in _FORMULA_PREFIXES or text.lstrip()[0:1] in _FORMULA_PREFIXES):
        return "'" + text
    return text


def strip_formula_prefix(value: str) -> str:
    """对导入单元格剥离危险公式前导（防止后续再导出或误执行），保留正常负号数字除外。"""
    cleaned = value.strip()
    if not cleaned:
        return ""
    if cleaned[0] in ("=", "@", "\t", "\r"):
        return cleaned.lstrip("=@\t\r").strip()
    if cleaned[0] in ("+", "-") and len(cleaned) > 1 and not cleaned[1].isdigit():
        return cleaned.lstrip("+-").strip()
    return cleaned


def validate_xlsx_archive(content: bytes) -> None:
    """在交给 openpyxl 之前检查 ZIP 成员数、解压后总大小与压缩比，拦截 ZIP 炸弹。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Excel 文件格式无效，请确认是有效的 .xlsx 文件",
            status_code=400,
        ) from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_XLSX_ENTRIES:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Excel 文件内部结构异常（文件项过多），已拒绝解析",
                status_code=400,
            )
        total_uncompressed = 0
        for info in infos:
            total_uncompressed += info.file_size
            if total_uncompressed > MAX_XLSX_UNCOMPRESSED_BYTES:
                raise AppError(
                    ErrorCode.FILE_TOO_LARGE,
                    "Excel 文件解压后体积过大，已拒绝解析",
                    status_code=413,
                )
            if info.compress_size > 0:
                ratio = info.file_size / info.compress_size
                if ratio > MAX_XLSX_COMPRESSION_RATIO and info.file_size > 5 * 1024 * 1024:
                    raise AppError(
                        ErrorCode.VALIDATION_ERROR,
                        "Excel 文件压缩率异常，已拒绝解析",
                        status_code=400,
                    )
