import os
import enum
import random
import uuid


from flask import (
    jsonify, make_response
)
from opensearchpy import OpenSearch, RequestsHttpConnection
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


class DataValidationError(Exception):
    def __init__(self, message, errors, data=None):
        super(DataValidationError, self).__init__(message, errors, data)
        self.message = message
        self.errors = errors
        self.data = data

    def __reduce__(self):
        return (DataValidationError, (self.message, self.errors, self.data))


class SerializableEnum(str, enum.Enum):
    """JSON Serializable enums for easy response generation.
    Note: sub-classing str makes it serializable.
     see: https://stackoverflow.com/a/51976841/2528464
    """

    pass


def generate_token(length, special_chars=False, upper_case_only=True):
    chars = "abcdefghijkmnpqrstuvwxyzABCDEFGHIJKLMNPQRSTUVWXYZ0123456789"

    if special_chars:
        chars += "~!@#$%^&*()?+_-[]{};><"

    token = "".join(random.choice(chars) for x in range(length))

    if upper_case_only:
        token = token.upper()

    return token


class AppResponse:
    SUCCESS = "success"
    PENDING = "pending"
    FAIL = "fail"
    ERROR = "error"

    @staticmethod
    def success(
        data=None, code=200, message=None,
        headers=None, status=None, pagination=None
    ):
        output = {
            "success": True,
            "data": data,
            "message": message,
            "errors": None,
            "status": status or AppResponse.SUCCESS,
            "pagination": pagination,
        }
        return make_response(jsonify(output), code, headers)

    @staticmethod
    def error(message, code, headers=None, errors=None):
        if type(message) is list:
            message = message[0]

        output = {
            "success": True,
            "data": None,
            "message": message,
            "errors": errors,
            "status": AppResponse.ERROR,
        }
        return make_response(jsonify(output), code, headers)


def generate_uuid():
    return uuid.uuid4().hex


def setup_opensearch():
    user = os.getenv('OPENSEARCH_USER')
    passphrase = os.getenv('OPENSEARCH_PASS')
    if not user or not passphrase:
        return
    auth_h = (
        os.getenv("OPENSEARCH_USER"),
        os.getenv("OPENSEARCH_PASS")
    )
    client = OpenSearch(
        hosts=[{"host": os.getenv("OPENSEARCH_HOST"), "port": 443}],
        use_ssl=True,
        verify_certs=True,
        connection_class=RequestsHttpConnection,
        http_auth=auth_h,
        timeout=300,
    )
    return client


@dataclass(frozen=True)
class WorkSchedule:
    tz: str              # e.g. "America/Denver"
    start_hour: int      # e.g. 7
    end_hour: int        # e.g. 17; may be < start_hour for a shift ending after midnight
    work_days: tuple     # Monday=0 … Sunday=6


def working_seconds(start, end, schedule):
    """Seconds between start and end that fall inside working hours.

    start/end are naive UTC datetimes (how the DB stores them).
    With no schedule, returns plain elapsed seconds.
    """
    if start is None or end is None or end <= start:
        return 0.0
    if schedule is None:
        return (end - start).total_seconds()

    tz = ZoneInfo(schedule.tz)
    s = start.replace(tzinfo=timezone.utc).astimezone(tz)
    e = end.replace(tzinfo=timezone.utc).astimezone(tz)

    total = 0.0
    # Start one day early so a shift that began the previous evening is included.
    day = s.date() - timedelta(days=1)
    while day <= e.date():
        if day.weekday() in schedule.work_days:
            win_start = datetime.combine(day, time(schedule.start_hour), tz)
            end_day = day if schedule.end_hour > schedule.start_hour else day + timedelta(days=1)
            win_end = datetime.combine(end_day, time(schedule.end_hour), tz)
            overlap = (min(e, win_end) - max(s, win_start)).total_seconds()
            if overlap > 0:
                total += overlap
        day += timedelta(days=1)
    return total
