"""Audit event service recording sanitized operational and security events."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sentinel.infrastructure.database import AuditEventModel, DatabaseManager
from sentinel.infrastructure.logging import redact_value


@dataclass(frozen=True, slots=True)
class AuditEventView:
    id: str
    created_at: datetime
    event_type: str
    actor_type: str
    actor_id: str | None
    request_id: str | None
    outcome: str
    resource_type: str | None
    resource_id: str | None
    metadata: dict[str, Any]


class AuditService:
    """Persist and query immutable, redacted security and operational audit events."""

    def __init__(self, db: DatabaseManager) -> None:
        self._db = db

    def record(
        self,
        *,
        event_type: str,
        actor_type: str,
        outcome: str,
        actor_id: str | None = None,
        request_id: str | None = None,
        resource_type: str | None = None,
        resource_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        session: Session | None = None,
    ) -> str:
        sanitized_meta = redact_value(metadata or {}, redact_prompts=True)
        model = AuditEventModel(
            event_type=event_type,
            actor_type=actor_type,
            actor_id=actor_id,
            request_id=request_id,
            outcome=outcome,
            resource_type=resource_type,
            resource_id=resource_id,
            metadata_json=json.dumps(sanitized_meta, sort_keys=True, default=str),
        )
        if session is not None:
            session.add(model)
            session.flush()
            return model.id

        with self._db.immediate_transaction() as own_session:
            own_session.add(model)
            own_session.flush()
            return model.id

    def list_events(
        self,
        *,
        event_type: str | None = None,
        request_id: str | None = None,
        limit: int = 100,
    ) -> list[AuditEventView]:
        bounded_limit = max(1, min(limit, 500))
        with self._db.session() as session:
            stmt = select(AuditEventModel).order_by(AuditEventModel.created_at.desc())
            if event_type:
                stmt = stmt.where(AuditEventModel.event_type == event_type)
            if request_id:
                stmt = stmt.where(AuditEventModel.request_id == request_id)
            stmt = stmt.limit(bounded_limit)
            rows = session.scalars(stmt).all()
            return [
                AuditEventView(
                    id=row.id,
                    created_at=row.created_at,
                    event_type=row.event_type,
                    actor_type=row.actor_type,
                    actor_id=row.actor_id,
                    request_id=row.request_id,
                    outcome=row.outcome,
                    resource_type=row.resource_type,
                    resource_id=row.resource_id,
                    metadata=json.loads(row.metadata_json),
                )
                for row in rows
            ]
