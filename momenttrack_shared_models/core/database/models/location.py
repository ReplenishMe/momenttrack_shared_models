from ..model_mixins import BelongsToOrgMixin, IdMixin, TimestampMixin
from ...extensions import db
from ...utils import generate_token, working_seconds
from ...utils import SerializableEnum


from sqlalchemy.orm import validates
from sqlalchemy_json import mutable_json_type
from sqlalchemy.dialects.postgresql import JSONB

# from sqlalchemy.ext.hybrid import hybrid_property


class UnitTypeEnum(SerializableEnum):
    """unit field types"""

    FEET = "FEET"
    METER = "METER"
    INCHES = "INCHES"

    @classmethod
    def matchValue(cls, value):
        try:
            enum_member = cls[value] or cls[value.upper()]
            return True
        except KeyError:
            # return data validation error
            return False


class Location(db.BaseModel, IdMixin, TimestampMixin, BelongsToOrgMixin):
    """location table"""

    # __table_args__ = (
    #     db.UniqueConstraint('organization_id', 'name'),
    # )

    beacon_id = db.Column(
        db.String(11), default=lambda: generate_token(length=11, upper_case_only=True)
    )
    name = db.Column(db.String(63), nullable=False)
    parent_location_id = db.Column(db.Integer, db.ForeignKey("location.id"))
    location_type = db.Column(db.String(63))
    organization_id = db.Column(
        db.Integer(), db.ForeignKey("organization.id"), nullable=False
    )
    public_access = db.Column(db.Boolean(), nullable=False, default=False)
    active = db.Column(db.Boolean(), nullable=False, default=True)
    lp_qty = db.Column(db.Integer(), nullable=False, default=0)
    logo_url = db.Column(db.String())
    width = db.Column(db.Float())
    height = db.Column(db.Float())
    lp_qty = db.Column(db.Integer(), nullable=False, default=0)
    depth = db.Column(db.Float())
    unit = db.Column("unit", db.Enum(UnitTypeEnum), comment="unit column data type")
    trigger = db.Column(mutable_json_type(dbtype=JSONB, nested=True))
    avg_arrival_interval = db.Column(db.Float)
    average_duration = db.Column(db.Float)
    stall_threshold = db.Column(db.Float)
    dwell_count = db.Column(db.Integer)
    dwell_total_seconds = db.Column(db.Float)
    arrival_count = db.Column(db.Integer)
    first_arrival_at = db.Column(db.DateTime)
    last_arrival_at = db.Column(db.DateTime)
    arrival_gap_total_seconds = db.Column(db.Float)

    license_plates = db.relationship("LicensePlate", backref="location", lazy="dynamic")
    containers = db.relationship("Container", back_populates="location")

    @validates("beacon_id")
    def convert_upper(self, key, value):
        return value.upper()

    @classmethod
    def get_by_beacon_id_and_org(cls, beacon_id, org):
        beacon_id = beacon_id.upper()
        return cls.get_by_org(org).filter(cls.beacon_id == beacon_id).first()

    @classmethod
    def get_by_id_and_org(cls, loc_id, org, session=None):
        return cls.get_by_org(org, session=session).filter(cls.id == loc_id).first()

    @classmethod
    def get_by_name_and_org(cls, name, org):
        return cls.get_by_org(org).filter(cls.name == name).first()

    @property
    def is_active(self):
        return self.active

    @property
    def is_inactive(self):
        return not self.is_active

    @classmethod
    def get_system_location(cls, org_id, session=None):
        if session:
            loc = (
                cls.get_by_org(org_id, session=session)
                .filter(cls.name == "SYSTEM_LOCATION")
                .first()
            )
        else:
            loc = cls.get_by_org(org_id).filter(cls.name == "SYSTEM_LOCATION").first()
        if not loc:
            db.writer_session.add(
                cls(
                    name="SYSTEM_LOCATION",
                    organization_id=org_id,
                    location_type="system",
                )
            )
            # print(vars(db.writer_session.bind))
            db.writer_session.commit()
            loc = cls.get_by_org(org_id).filter(cls.name == "SYSTEM_LOCATION").first()
        return loc

    def record_arrival(self, arrived_at, schedule):
        if self.last_arrival_at is not None:
            gap = working_seconds(self.last_arrival_at, arrived_at, schedule)
            self.arrival_gap_total_seconds = (self.arrival_gap_total_seconds or 0) + gap
        if self.first_arrival_at is None:
            self.first_arrival_at = arrived_at
        self.last_arrival_at = arrived_at
        self.arrival_count = (self.arrival_count or 0) + 1
        if self.arrival_count >= 2:
            self.avg_arrival_interval = self.arrival_gap_total_seconds / (
                self.arrival_count - 1
            )

    def record_stay(self, dwell_seconds):
        self.dwell_count = (self.dwell_count or 0) + 1
        self.dwell_total_seconds = (self.dwell_total_seconds or 0) + dwell_seconds
        self.average_duration = self.dwell_total_seconds / self.dwell_count

    @classmethod
    def on_move(cls, session, new_move, prev_move):
        from .activity import StallEvent, StallEventTypeEnum
        from .organization import Organization

        schedule = session.get(
            Organization,
            new_move.organization_id
        ).work_schedule()

        # Lock the affected location rows in id order, so two opposite
        # moves can't deadlock and the seed command can't overlap a move.
        closed_stay = prev_move is not None and prev_move.left_at is not None
        ids = {new_move.dest_location_id}
        if closed_stay:
            ids.add(prev_move.dest_location_id)
        locked = {
            loc_id: session.get(
                cls, loc_id, with_for_update=True, populate_existing=True
            )
            for loc_id in sorted(ids)
        }

        dest = locked[new_move.dest_location_id]
        if dest.stats_seeded_at is not None:
            dest.record_arrival(new_move.created_at, schedule)

        if closed_stay:
            src = locked[prev_move.dest_location_id]
            dwell = prev_move.dwell_seconds(schedule)
            if src.stats_seeded_at is not None:
                src.record_stay(dwell)
            if prev_move.is_stalled(src.stall_threshold, schedule):
                StallEvent.upsert(
                    session, prev_move, src, dwell, StallEventTypeEnum.CLOSED
                )
