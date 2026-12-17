import asyncio
import hashlib
from io import BytesIO
from pathlib import PureWindowsPath
from uuid import UUID, uuid4

from PIL import Image

from app.core.config import settings
from app.db.models import DrawingDocument, User
from app.db.models.base import utcnow
from app.domain.dto.drawing import (
    DrawingMediaType,
    DrawingReadDTO,
    DrawingRequirementsDTO,
    DrawingRequirementsUpdateDTO,
)
from app.repositories.uow import UnitOfWork


class DrawingValidationError(Exception):
    pass


class DrawingNotFound(LookupError):
    def __init__(self) -> None:
        super().__init__("Чертёж не найден.")


class DrawingRequirementsChanged(Exception):
    def __init__(self) -> None:
        super().__init__("Требования чертежа обновились. Проверьте новую версию.")


def _decode_drawing(data: bytes) -> tuple[DrawingMediaType, int, int]:
    try:
        formats = ["JPEG", "PNG"]
        with Image.open(BytesIO(data), formats=formats) as image:
            width, height = image.size
            if width * height > settings.drawing_max_pixels:
                raise DrawingValidationError(
                    f"Изображение превышает {settings.drawing_max_pixels:,} пикселей."
                )
            if getattr(image, "is_animated", False):
                raise DrawingValidationError("Загрузите изображение с одним кадром.")
            media_type: DrawingMediaType = (
                "image/jpeg" if image.format == "JPEG" else "image/png"
            )
            image.verify()
        with Image.open(BytesIO(data), formats=formats) as image:
            image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise DrawingValidationError(
            "Не удалось прочитать чертёж в формате JPG или PNG."
        ) from exc
    return media_type, width, height


class DrawingService:
    def __init__(self, uow: UnitOfWork) -> None:
        self._uow = uow

    async def upload(self, user: User, filename: str, data: bytes) -> DrawingReadDTO:
        media_type, width, height = await asyncio.to_thread(_decode_drawing, data)
        name = PureWindowsPath(filename).name
        name = "".join(char for char in name if char.isprintable()).strip()[:255]
        fallback = "чертёж.jpg" if media_type == "image/jpeg" else "чертёж.png"
        drawing = DrawingDocument(
            author_id=user.id,
            filename=name or fallback,
            media_type=media_type,
            size_bytes=len(data),
            width=width,
            height=height,
            sha256=hashlib.sha256(data).hexdigest(),
            content=data,
        )
        self._uow.drawings.add(drawing)
        await self._uow.commit()
        return DrawingReadDTO.model_validate(drawing)

    async def confirm_requirements(
        self,
        drawing_id: UUID,
        user: User,
        update: DrawingRequirementsUpdateDTO,
    ) -> DrawingReadDTO:
        drawing = await self._uow.drawings.get_visible(
            drawing_id, user, for_update=True
        )
        if drawing is None:
            raise DrawingNotFound
        current = DrawingReadDTO.model_validate(drawing).confirmed_requirements
        if (current.version if current else None) != update.expected_version:
            raise DrawingRequirementsChanged
        confirmed = DrawingRequirementsDTO(
            version=uuid4(),
            zones=update.zones,
            confirmed_at=utcnow(),
            confirmed_by=user.email,
        )
        drawing.confirmed_requirements = confirmed.model_dump(mode="json")
        await self._uow.commit()
        return DrawingReadDTO.model_validate(drawing)
