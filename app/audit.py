"""Writes to the audit log. Every important change goes through here."""

from sqlalchemy.orm import Session

from .models import AuditLog, User


def log(db: Session, actor: User | None, action: str, entity: str,
        entity_id: int | None = None, **details) -> None:
    db.add(AuditLog(actor_id=actor.id if actor else None, action=action,
                    entity=entity, entity_id=entity_id, details=details))
