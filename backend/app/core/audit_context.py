"""Контекст аудита НСИ: пользователь текущего запроса для журнала.

ContextVar выставляется зависимостью get_current_user (API-слой);
сервисы читают его при записи NsiAuditLog, не таская user через все
сигнатуры. Вне запроса (скрипты/сид) — пусто: строки аудита пишутся
без пользователя.
"""

from contextvars import ContextVar

current_user_email: ContextVar[str] = ContextVar("current_user_email", default="")
current_user_id: ContextVar[int | None] = ContextVar("current_user_id", default=None)
