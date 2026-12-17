import os
import shutil
import subprocess
import sys
from io import BytesIO
from pathlib import Path
from threading import BoundedSemaphore

from PIL import Image, ImageOps

from app.core.config import settings
from app.domain.dto.drawing import DrawingRecognitionDTO
from app.domain.engine.drawing_ocr import read_drawing_annotations

_OCR_SLOTS = BoundedSemaphore(2)
_MAX_IMAGE_EDGE = 4096


class DrawingOcrError(Exception):
    pass


class DrawingOcrUnavailable(DrawingOcrError):
    pass


class DrawingOcrTimeout(DrawingOcrError):
    pass


def _tesseract_binary() -> str | None:
    if settings.drawing_ocr_bin:
        return shutil.which(settings.drawing_ocr_bin)
    if binary := shutil.which("tesseract"):
        return binary
    if sys.platform == "win32":
        program_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        installed = program_files / "Tesseract-OCR" / "tesseract.exe"
        if installed.is_file():
            return str(installed)
    return None


def _prepare_image(data: bytes) -> tuple[bytes, tuple[int, int]]:
    try:
        with Image.open(BytesIO(data), formats=["JPEG", "PNG"]) as image:
            ImageOps.exif_transpose(image, in_place=True)
            image.thumbnail((_MAX_IMAGE_EDGE, _MAX_IMAGE_EDGE))
            if "A" in image.getbands() or "transparency" in image.info:
                rgba = image.convert("RGBA")
                grayscale = Image.new("L", rgba.size, "white")
                grayscale.paste(rgba.convert("L"), mask=rgba.getchannel("A"))
            else:
                grayscale = image.convert("L")
            output = BytesIO()
            grayscale.save(output, format="PNG")
            return output.getvalue(), grayscale.size
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise DrawingOcrError(
            "Не удалось подготовить чертёж для распознавания."
        ) from exc


def recognize_drawing(data: bytes) -> DrawingRecognitionDTO:
    binary = _tesseract_binary()
    if binary is None:
        raise DrawingOcrUnavailable("Настройте локальный Tesseract на сервере.")
    if not _OCR_SLOTS.acquire(blocking=False):
        raise DrawingOcrUnavailable(
            "Распознавание занято. Повторите через несколько секунд."
        )
    try:
        png, (width, height) = _prepare_image(data)
        try:
            result = subprocess.run(
                [
                    binary,
                    "stdin",
                    "stdout",
                    "-l",
                    settings.drawing_ocr_languages,
                    "--psm",
                    "11",
                    "tsv",
                ],
                input=png,
                capture_output=True,
                timeout=settings.drawing_ocr_timeout_s,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as exc:
            raise DrawingOcrTimeout("Истекло время распознавания чертежа.") from exc
        except OSError as exc:
            raise DrawingOcrUnavailable("Не удалось запустить Tesseract.") from exc
        if result.returncode != 0:
            raise DrawingOcrUnavailable(
                "Проверьте настройку Tesseract и языковых пакетов."
            )
        return read_drawing_annotations(result.stdout.decode("utf-8"), width, height)
    finally:
        _OCR_SLOTS.release()
