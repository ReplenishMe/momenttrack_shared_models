from datetime import datetime

from sqlalchemy.dialects.postgresql import JSONB, insert

from ..model_mixins import BelongsToOrgMixin, IdMixin, TimestampMixin
from ...extensions import db
from ...utils import SerializableEnum


class ActivityTypeEnum(SerializableEnum):
    """activity types"""

    SHOPPINGLIST_REORDER = "SHOPPINGLIST_REORDER"
    # BIN_RELOCATE = "BIN_RELOCATE"
    CHANGE_TRACK = "CHANGE_TRACK"
    COMMENT = "COMMENT"
    LICENSE_PLATE_MOVE = "LICENSE_PLATE_MOVE"
    LICENSE_PLATE_MADEIT = "LICENSE_PLATE_MADEIT"
    LICENSE_PLATE_DEDUCT = "LICENSE_PLATE_DEDUCT"
    CONTAINER_MOVE = "CONTAINER_MOVE"
    CONTAINER_CREATED = "CONTAINER_CREATED"


JSONField = db.JSON().with_variant(JSONB, "postgresql")


class Activity(db.BaseModel, IdMixin, BelongsToOrgMixin):
    """Activity details"""

    model_name = db.Column(db.String(31), comment="Model/table name")
    model_id = db.Column(db.Integer(), comment="model's primary key")
    user_id = db.Column(db.Integer(), db.ForeignKey("user.id"), nullable=False)
    loggedin_user_id = db.Column(
        db.Integer(), db.ForeignKey("user.id"), nullable=True
    )  # @TODO make if non-nullable
    organization_id = db.Column(
        db.Integer(), db.ForeignKey("organization.id"), nullable=False
    )
    message = db.Column(db.String(512), comment="user notes")
    activity_type = db.Column(
        db.Enum(ActivityTypeEnum, native_enum=True, length=31), nullable=True
    )
    meta_data = db.Column(JSONField, default={})
    # activity_type_id = db.Column(db.Integer(), db.ForeignKey("activity_type.id"))
    ip_address = db.Column(db.String(45))
    created_at = db.Column(db.DateTime(), nullable=False, default=datetime.utcnow)


class StallEventTypeEnum(SerializableEnum):
    OPEN = "open"
    CLOSED = "closed"


class StallEvent(db.Model, IdMixin, TimestampMixin, BelongsToOrgMixin):
    organization_id = db.Column(
        db.Integer,
        db.ForeignKey('organization.id'), nullable=False,
        index=True
    )
    location_id = db.Column(
        db.Integer,
        db.ForeignKey('location.id'), nullable=False,
        index=True
    )
    move_id = db.Column(
        db.Integer,
        db.ForeignKey('license_plate_move.id'), nullable=False,
        unique=True
    )
    license_plate_id = db.Column(
        db.Integer,
        db.ForeignKey('license_plate.id'), nullable=False,
        index=True
    )
    kind = db.Column(
        db.Enum(StallEventTypeEnum, native_enum=True, length=31),
        nullable=False
    )
    threshold_seconds = db.Column(db.Integer, nullable=False)
    dwell_seconds = db.Column(db.Float, nullable=False)
    detected_at = db.Column(db.DateTime, nullable=False, index=True)
    closed_at = db.Column(db.DateTime)

    @classmethod
    def upsert(cls, session, move, location, dwell_seconds, kind):
        """Record (or update) the stall for one stay at one location.

        Plain DB write in the caller's transaction. No Celery, no email.
        """
        now = datetime.utcnow()
        values = dict(
            organization_id=location.organization_id,
            location_id=location.id,
            license_plate_id=move.license_plate_id,
            move_id=move.id,
            kind=kind,
            dwell_seconds=dwell_seconds,
            threshold_seconds=int(round(location.stall_threshold)),
            detected_at=now,
            closed_at=move.left_at if kind == StallEventTypeEnum.CLOSED else None,
            created_at=now,
            updated_at=now,
        )
        stmt = insert(cls).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["move_id"],  # one row per stay
            set_={
                "kind": stmt.excluded.kind,
                "dwell_seconds": stmt.excluded.dwell_seconds,
                "closed_at": stmt.excluded.closed_at,
                "updated_at": now,
                # detected_at and threshold_seconds keep their original values
            },
        )
        session.execute(stmt)
