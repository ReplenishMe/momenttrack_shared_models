from datetime import datetime, timedelta

from sqlalchemy.ext.mutable import MutableDict
from sqlalchemy.dialects.postgresql import JSONB, insert, ARRAY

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


class StallEvent(db.BaseModel, IdMixin, TimestampMixin, BelongsToOrgMixin):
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


class StallAlertScopeEnum(SerializableEnum):
    COMBINED = "combined"          # count stalls across all the rule's places together
    PER_LOCATION = "per_location"  # count and alert for each place separately


class StallAlertRule(db.BaseModel, IdMixin, TimestampMixin, BelongsToOrgMixin):
    """Turns stall events into emails.

    Fires when `min_stalls` or more stall events are detected within the
    last `window_seconds`, then stays quiet for `cooldown_seconds`.
    """

    COMBINED_KEY = "all"

    organization_id = db.Column(
        db.Integer, db.ForeignKey("organization.id"),
        nullable=False, index=True
    )
    created_by_id = db.Column(
        db.Integer, db.ForeignKey("user.id"), nullable=True
    )
    name = db.Column(db.String(127), nullable=False)
    is_active = db.Column(
        db.Boolean, nullable=False, default=True, server_default=db.true()
    )

    location_ids = db.Column(ARRAY(db.Integer), nullable=True)
    scope = db.Column(
        db.Enum(StallAlertScopeEnum, native_enum=True, length=31),
        nullable=False, default=StallAlertScopeEnum.COMBINED
    )

    min_stalls = db.Column(db.Integer, nullable=False, default=3)
    window_seconds = db.Column(db.Integer, nullable=False, default=4 * 3600)
    cooldown_seconds = db.Column(db.Integer, nullable=False, default=2 * 3600)
    recipients = db.Column(ARRAY(db.String(255)), nullable=False, default=list)

    last_fired = db.Column(
        MutableDict.as_mutable(JSONB), nullable=False,
        default=dict, server_default="{}"
    )

    __table_args__ = (
        db.CheckConstraint("min_stalls >= 1", name="ck_stall_alert_rule_min_stalls"),
        db.CheckConstraint("window_seconds > 0", name="ck_stall_alert_rule_window"),
        db.CheckConstraint("cooldown_seconds >= 0", name="ck_stall_alert_rule_cooldown"),
    )

    def covers(self, location_id):
        return not self.location_ids or location_id in self.location_ids

    def _last_fired_at(self, key):
        value = (self.last_fired or {}).get(str(key))
        return datetime.fromisoformat(value) if value else None

    def in_cooldown(self, key, now):
        last = self._last_fired_at(key)
        return last is not None and now < last + timedelta(seconds=self.cooldown_seconds)

    def window_start(self, key, now):
        """Earliest detected_at that still counts toward this rule.

        Stalls that were already reported in an earlier email are not counted
        again, so the same stalls cannot trigger a second email once the quiet
        period ends.
        """
        start = now - timedelta(seconds=self.window_seconds)
        last = self._last_fired_at(key)
        return max(start, last) if last else start

    def mark_fired(self, key, now):
        self.last_fired[str(key)] = now.isoformat()
