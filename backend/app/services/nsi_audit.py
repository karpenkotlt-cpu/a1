"""Запись журнала изменений НСИ (audit trail, Этап 4).

Хелпер вызывается из мутаций сервисов НСИ перед commit_nsi():
строка «кто/когда/что» уезжает в той же транзакции, что и изменение.
Пользователь — из ContextVar (выставляет get_current_user в API).
"""

import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit_context import current_user_email, current_user_id
from app.db.models import NsiAuditLog


def _jsonable(value: Any) -> Any:
    """Decimal/даты → JSON-сериализуемые значения (ставки — строками,
    как NUMERIC в DTO: без потери точности)."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def log_nsi_change(
    session: AsyncSession,
    entity: str,
    entity_id: int | None,
    changes: dict[str, Any],
) -> None:
    if not changes:
        return
    session.add(
        NsiAuditLog(
            user_id=current_user_id.get(),
            user_email=current_user_email.get(),
            entity=entity,
            entity_id=entity_id,
            changes=_jsonable(changes),
        )
    )
