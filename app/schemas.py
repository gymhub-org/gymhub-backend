import json
import re
from datetime import date as _date, datetime
from enum import Enum
from typing import Annotated, Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, EmailStr, Field, computed_field, field_validator, model_validator, field_serializer

from . import i18n
from .set_model import FIELDS
from .set_values import expand_set_value
from .workout_kind import WorkoutKind, classify_workout

# Limits of the cards stored with an assistant chat message (spec: chat-generative-ui 3.4).
CHAT_CARDS_MAX_PER_MESSAGE = 4
CHAT_CARD_MAX_BYTES = 16 * 1024

# Muscle Schemas
class MuscleBase(BaseModel):
    name: str = Field(..., description="Name of the muscle group (e.g., 'pecho', 'hombro')")

class MuscleCreate(MuscleBase):
    """Schema for creating a new muscle group."""
    pass

class MuscleUpdate(BaseModel):
    """Schema for renaming a muscle group."""
    name: str = Field(..., description="New name for the muscle group")

class Muscle(MuscleBase):
    """Schema for returning muscle group details."""
    id: str = Field(..., description="Unique identifier of the muscle group")

    model_config = ConfigDict(from_attributes=True)

class MuscleEntry(Muscle):
    """A muscle as listed by ``GET /muscles``: the old fields plus its catalog identity."""
    slug: Optional[str] = Field(None, description="Stable English identifier (e.g. 'chest')")
    display_name: Optional[str] = Field(None, description="Name in the request locale")

# Exercise Schemas
class ExerciseBase(BaseModel):
    name: str = Field(..., description="Name of the exercise (e.g., 'Press Banca')")
    muscle_id: str = Field(..., description="ID of the muscle group this exercise targets")

class ExerciseCreate(ExerciseBase):
    """Schema for creating a new exercise."""
    pass

class ExerciseUpdate(BaseModel):
    """Schema for renaming an exercise or reassigning its muscle group."""
    name: str = Field(..., description="New name for the exercise")
    muscle_id: Optional[str] = Field(None, description="New muscle group ID")

class Exercise(ExerciseBase):
    """Schema for returning exercise details."""
    id: str = Field(..., description="Unique identifier of the exercise")
    muscle: Optional[Muscle] = Field(None, description="Details of the associated muscle group")
    tracking_type: Optional[str] = Field(
        None,
        description="What a set of this exercise records: 'weight_reps', 'reps', 'duration', "
        "'weight_duration' or 'cardio'. Clients pick the set inputs from it.",
    )

    model_config = ConfigDict(from_attributes=True)

class MuscleNamed(Muscle):
    """A muscle inside a workout: ``name`` stays the stored name, ``display_name`` is in the request locale."""
    display_name: Optional[str] = Field(None, description="Name in the request locale")


class ExerciseNamed(Exercise):
    """An exercise inside a workout, with names in the request locale next to the stored ones."""
    display_name: Optional[str] = Field(None, description="Name in the request locale")
    muscle: Optional[MuscleNamed] = Field(None, description="Details of the associated muscle group")


class ExerciseEntry(Exercise):
    """An exercise as listed by ``GET /exercises``: the old fields plus its catalog identity."""
    slug: Optional[str] = Field(None, description="Stable identifier, never shown")
    display_name: Optional[str] = Field(None, description="Name in the request locale")

class ExerciseSearchHit(ExerciseEntry):
    """One result of ``GET /exercises/search``."""
    status: Optional[str] = Field(None, description="'active' or 'pending' (pending is visible to root only)")
    equipment: Optional[str] = Field(None, description="Library equipment code, if any")
    matched_name: Optional[str] = Field(None, description="The name or alias that matched, when it is not display_name")

class ExerciseSearchPage(BaseModel):
    items: List[ExerciseSearchHit]
    total: int = Field(..., description="All matches, not only this page")
    limit: int
    offset: int

class PendingExercise(BaseModel):
    """An unknown exercise name met by a Calendar sync, waiting for root to approve or merge it."""
    id: str
    name: str = Field(..., description="The raw text as written in the Calendar")
    muscle_id: str
    muscle_name: Optional[str] = None
    sets: int = Field(..., description="Sets attached to it, of every user")
    users: int = Field(..., description="Distinct users who logged it")

class ExerciseResolution(BaseModel):
    """Answer of ``GET /exercises/resolve``: one match, the candidates of an ambiguous text, or neither."""
    status: Literal["matched", "ambiguous", "unknown"]
    exercise: Optional[ExerciseEntry] = Field(None, description="Set when the status is 'matched'")
    candidates: Optional[List[ExerciseEntry]] = Field(None, description="Set when the status is 'ambiguous'")

class ExerciseMuscleRole(BaseModel):
    slug: Optional[str] = Field(None, description="Stable English identifier (e.g. 'chest')")
    display_name: str = Field(..., description="Name in the request locale")
    role: Literal["primary", "secondary"]

class ExerciseInfo(BaseModel):
    """Library info as short codes; the frontend translates them. All null for legacy and custom exercises."""
    level: Optional[str] = None
    equipment: Optional[str] = None
    mechanic: Optional[str] = None
    force: Optional[str] = None
    category: Optional[str] = None

class ExerciseDetail(BaseModel):
    """Answer of ``GET /exercises/{id}``: muscles with roles, info codes and the instruction steps."""
    id: str
    slug: Optional[str] = None
    name: str
    display_name: str
    tracking_type: str
    muscles: List[ExerciseMuscleRole]
    info: ExerciseInfo
    instructions: List[str] = Field(..., description="One step per item; empty when there are none")
    instructions_locale: Optional[str] = Field(None, description="Locale of the steps (request locale, else 'en'); null when empty")

class ExerciseMedia(BaseModel):
    """Cached media URLs for an exercise (YouTube videos + Google image)."""
    video_url_1: Optional[str] = None
    video_url_2: Optional[str] = None
    image_url: Optional[str] = None

# ExerciseSet Schemas
class ExerciseSetBase(BaseModel):
    exercise_id: str = Field(..., description="ID of the exercise performed in this set")
    is_completed: bool = Field(False, description="Whether the exercise set was completed")

class ExerciseSetCreate(ExerciseSetBase):
    """A set to store. Send **either** the set-model fields (which of them depends on the
    exercise's tracking type) **or** the legacy ``value`` + ``measurement`` pair, never both."""
    reps: Optional[int] = Field(None, ge=0, le=1000, description="Repetitions")
    weight_kg: Optional[float] = Field(None, ge=0, le=1000, allow_inf_nan=False, description="Load in kg")
    duration_s: Optional[float] = Field(None, ge=0, le=86400, allow_inf_nan=False, description="Time in seconds")
    distance_m: Optional[float] = Field(None, ge=0, le=1_000_000, allow_inf_nan=False, description="Distance in metres")
    value: Optional[str] = Field(None, description="Legacy: recorded value (e.g. '45-40', '10')")
    measurement: Optional[str] = Field(None, description="Legacy: unit of the value (e.g. 'kg', 'reps', 's')")

    @model_validator(mode="after")
    def _one_shape(self) -> "ExerciseSetCreate":
        has_new = any(getattr(self, name) is not None for name in FIELDS)
        has_legacy = self.value is not None or self.measurement is not None
        if has_new and has_legacy:
            raise ValueError("send either the set fields or value + measurement, not both")
        if has_legacy:
            if self.value is None or self.measurement is None:
                raise ValueError("value and measurement go together")
            expand_set_value(self.value)  # raises ValueError -> 422
        elif not has_new:
            raise ValueError("a set needs its fields (reps, weight_kg, duration_s, distance_m) or value + measurement")
        return self

class ExerciseSet(ExerciseSetBase):
    """Schema for returning exercise set details: the set-model fields and the legacy pair."""
    id: str = Field(..., description="Unique identifier of the exercise set")
    value: str = Field(..., description="Legacy: recorded value")
    measurement: str = Field(..., description="Legacy: unit of the value")
    set_number: Optional[int] = Field(None, description="Order of the set inside that exercise in the workout")
    reps: Optional[int] = None
    weight_kg: Optional[float] = None
    duration_s: Optional[float] = None
    distance_m: Optional[float] = None
    exercise: Optional[ExerciseNamed] = Field(None, description="Details of the associated exercise")

    model_config = ConfigDict(from_attributes=True)

# HealthData Schemas (backed by the legacy ``fitbit_data`` table)
class HealthDataBase(BaseModel):
    calories: Optional[int] = Field(0, description="Total calories burned")
    heart_rate_avg: Optional[int] = Field(0, description="Average heart rate during activity")
    duration_ms: Optional[int] = Field(0, description="Duration of the activity in milliseconds")
    distance_km: Optional[float] = Field(0.0, description="Distance covered in kilometers")
    elevation_gain_m: Optional[float] = Field(0.0, description="Elevation gain in meters")
    activity_name: Optional[str] = Field("Unknown", description="Name of the provider activity")
    azm_fat_burn: Optional[int] = Field(0, description="Active Zone Minutes in Fat Burn zone")
    azm_cardio: Optional[int] = Field(0, description="Active Zone Minutes in Cardio zone")
    azm_peak: Optional[int] = Field(0, description="Active Zone Minutes in Peak zone")
    has_gps: bool = Field(False, description="Whether this activity has a GPS route available")

class HealthData(HealthDataBase):
    """Schema for returning health provider activity details."""
    id: str = Field(..., description="Unique identifier of the health data record")
    workout_id: str = Field(..., description="ID of the associated workout")
    health_log_id: Optional[str] = Field(
        None,
        validation_alias=AliasChoices("health_log_id", "provider_log_id"),
        description="Provider's internal activity ID",
    )

    model_config = ConfigDict(from_attributes=True)


class ServerSyncStage(str, Enum):
    GOOGLE_CALENDAR = "google_calendar"
    HEALTH_AUTH = "health_auth"
    HEALTH_API = "health_api"
    PROCESSING = "processing"
    DATABASE_PERSISTENCE = "database_persistence"


class SyncOutcome(str, Enum):
    SUCCESS = "success"
    PARTIAL = "partial"
    NO_DATA = "no_data"
    SKIPPED = "skipped"


class SyncIssue(BaseModel):
    stage: ServerSyncStage
    code: str
    retryable: bool
    count: Optional[int] = None


class SyncErrorDetail(BaseModel):
    stage: ServerSyncStage
    code: str
    message: str
    correlation_id: str
    retryable: bool


class SyncErrorResponse(BaseModel):
    detail: SyncErrorDetail


class HealthBulkSyncResponse(BaseModel):
    synced: int = 0
    not_found: int = 0
    total: int = 0
    failed: int = 0
    skipped: Optional[str] = None
    outcome: SyncOutcome
    correlation_id: str
    issues: List[SyncIssue] = Field(default_factory=list)
    message: str = ""
    code: Optional[str] = None
    calendar_updated: int = 0
    repaired: int = 0
    remaining: int = 0


class CreatedHealthActivity(BaseModel):
    activity_name: str
    date: str


class HealthCreateMissingRequest(BaseModel):
    """Which pending activities to create: ``log_id`` values of ``GET /workouts/health-pending``."""

    model_config = ConfigDict(extra="forbid")  # a misspelled field must not mean "create everything"

    external_ids: Optional[List[Annotated[str, Field(min_length=1, max_length=200)]]] = Field(
        None, max_length=200, description="Omit to create every pending activity; an empty list creates none"
    )


class HealthCreateMissingResponse(BaseModel):
    created: int = 0
    created_activities: List[CreatedHealthActivity] = Field(default_factory=list)
    failed: int = 0
    outcome: SyncOutcome
    correlation_id: str
    issues: List[SyncIssue] = Field(default_factory=list)
    message: str = ""
    code: Optional[str] = None
    skipped_ids: List[str] = Field(
        default_factory=list, description="Requested ids that are unknown or no longer pending"
    )

# SleepLog Schemas
class SleepLog(BaseModel):
    """Schema for returning a health provider sleep session."""
    id: str
    user_id: str
    health_log_id: Optional[str] = Field(
        None, validation_alias=AliasChoices("health_log_id", "fitbit_log_id")
    )
    date: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    duration_ms: int = 0
    efficiency: int = 0
    minutes_asleep: int = 0
    minutes_awake: int = 0
    minutes_to_fall_asleep: int = 0
    time_in_bed: int = 0
    minutes_deep: int = 0
    minutes_light: int = 0
    minutes_rem: int = 0
    minutes_wake: int = 0
    is_main_sleep: bool = True
    log_type: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


# DailyHealth Schemas
class DailyHealth(BaseModel):
    """Schema for returning a health provider daily activity summary."""
    id: str
    user_id: str
    date: str
    steps: int = 0
    floors: int = 0
    resting_heart_rate: int = 0
    calories_out: int = 0
    minutes_sedentary: int = 0
    minutes_lightly_active: int = 0
    minutes_fairly_active: int = 0
    minutes_very_active: int = 0
    distance_km: float = 0.0

    model_config = ConfigDict(from_attributes=True)


# Workout Schemas
class WorkoutBase(BaseModel):
    start_time: datetime = Field(..., description="Start time of the workout in ISO 8601 format")
    end_time: datetime = Field(..., description="End time of the workout in ISO 8601 format")
    title: str = Field(..., description="Title or name of the workout")
    notes: Optional[str] = Field(
        None, max_length=2000,
        description="Free notes of the session. An update without this field keeps them; null or blank clears them",
    )

    @field_validator("notes")
    @classmethod
    def _blank_notes_are_none(cls, value: Optional[str]) -> Optional[str]:
        return value if value and value.strip() else None

def _require_end_not_before_start(start_time: datetime, end_time: datetime) -> None:
    if (start_time.tzinfo is None) != (end_time.tzinfo is None):
        raise ValueError("start_time and end_time must both include a UTC offset or both omit it")
    if end_time < start_time:
        raise ValueError("end_time must not be earlier than start_time")


class WorkoutCreate(WorkoutBase):
    """Schema for creating a new workout."""
    exercise_sets: List[ExerciseSetCreate] = Field([], description="List of exercise sets included in the workout")

    @model_validator(mode="after")
    def _check_time_range(self):
        _require_end_not_before_start(self.start_time, self.end_time)
        return self

class WorkoutUpdate(WorkoutBase):
    """Schema for updating an existing workout."""
    exercise_sets: List[ExerciseSetCreate] = Field([], description="Updated list of exercise sets for the workout")

    @model_validator(mode="after")
    def _check_time_range(self):
        _require_end_not_before_start(self.start_time, self.end_time)
        return self

class WorkoutTimeUpdate(BaseModel):
    """Schema for moving a workout in time, keeping its title and sets."""
    start_time: datetime = Field(..., description="Start time of the workout in ISO 8601 format")
    end_time: datetime = Field(..., description="End time of the workout in ISO 8601 format")

    @model_validator(mode="after")
    def _check_time_range(self):
        _require_end_not_before_start(self.start_time, self.end_time)
        return self

class Workout(WorkoutBase):
    """Schema for returning workout details."""
    id: str = Field(..., description="Unique identifier of the workout")
    user_id: str = Field(..., description="ID of the user who owns this workout")
    google_event_id: Optional[str] = Field(None, description="Google Calendar event ID if synced")
    exercise_sets: List[ExerciseSet] = Field([], description="List of exercise sets in the workout")
    health_data: Optional[HealthData] = Field(
        None,
        description="Health provider activity data associated with the workout",
    )

    calendar_sync: Optional[Literal["written", "skipped", "failed"]] = Field(
        None,
        description="Set by create, update and reschedule only. 'failed': the workout is saved but its "
        "Calendar event was not written; saving it again retries",
    )

    model_config = ConfigDict(from_attributes=True)

    @computed_field(description="How to render the workout: 'planned', 'strength' or 'cardio'")
    @property
    def kind(self) -> WorkoutKind:
        return classify_workout(
            self.start_time,
            (s.exercise.tracking_type if s.exercise else None for s in self.exercise_sets),
            self.health_data.activity_name if self.health_data else None,
        )

# User Schemas
class UserBase(BaseModel):
    email: EmailStr = Field(..., description="User's email address")
    name: str = Field(..., description="User's full name")
    picture_url: Optional[str] = Field(None, description="URL to the user's profile picture")

class UserUpdate(BaseModel):
    """Schema for updating optional user profile fields."""
    height_cm: Optional[float] = Field(None, description="User's height in centimetres", ge=50, le=300)

class User(UserBase):
    """Schema for returning user details."""
    id: str = Field(..., description="Unique identifier of the user")
    is_root: int = Field(0, description="User's root status (0: regular, 1: root)")
    has_calendar: bool = Field(False, description="Indicates if user has connected a Google Calendar")
    health_connected: bool = Field(False, description="Indicates if user has connected Google Health")
    health_reconnect_required: bool = Field(False, description="True for legacy Fitbit users who must reconnect through Google Health")
    height_cm: Optional[float] = Field(None, description="User's height in centimetres")
    locale: Optional[str] = Field(None, description="Chosen language (code of a supported locale, see GET /locales); null = not chosen yet")

    calendar_health_metrics: bool = Field(False, description="Whether health values are written into Calendar events")

    model_config = ConfigDict(from_attributes=True)

class LocaleInfo(BaseModel):
    """A supported language, as listed by ``GET /locales``."""
    code: str = Field(..., description="Locale code, e.g. 'es'")
    native_name: str = Field(..., description="Name of the language in itself, e.g. 'Español'")
    tag: str = Field(..., description="BCP-47 tag, e.g. 'es-ES'")

class UserLocaleUpdate(BaseModel):
    """Body of ``PUT /users/me/locale``."""
    locale: str = Field(..., description="Code of a supported locale (see GET /locales)")

    @field_validator("locale")
    @classmethod
    def _supported(cls, value: str) -> str:
        code = value.strip().lower()
        supported = i18n.supported_locales()
        if code not in supported:
            raise ValueError(f"locale must be one of {', '.join(supported)}")
        return code

class UserLocale(BaseModel):
    locale: Optional[str] = None

class ConsentState(BaseModel):
    """One purpose in ``GET /users/me/consents``; times are UTC."""
    purpose: str
    current_version: str
    granted: bool = Field(..., description="True only for the current version of the text")
    granted_version: Optional[str]
    granted_at: Optional[datetime]
    withdrawn_at: Optional[datetime]

    @field_serializer("granted_at", "withdrawn_at")
    def _utc(self, value: Optional[datetime]) -> Optional[str]:
        return value.isoformat() + "Z" if value else None

class ConsentList(BaseModel):
    consents: list[ConsentState]

class ConsentGrant(BaseModel):
    """Body of ``PUT /users/me/consents/{purpose}``."""
    version: str = Field(..., max_length=32, description="Version of the text the user accepted")

# Auth Schemas
class Token(BaseModel):
    """Schema for JWT token response."""
    access_token: str
    token_type: str = "bearer"
    user: Optional[User] = Field(None, description="Authenticated user details")

class TokenData(BaseModel):
    """Schema for data contained in the JWT token."""
    email: Optional[str] = None

class GoogleAuthRequest(BaseModel):
    """Schema for Google OAuth code exchange request."""
    code: str = Field(..., description="Authorization code from Google OAuth")

# Analytics Schemas
class WeightProgressPoint(BaseModel):
    """Schema for a single data point in weight progress analytics."""
    date: datetime = Field(..., description="Date of the weight recording")
    value: float = Field(..., description="Maximum value recorded for that day/period")
    metric: str = Field("weight_kg", description="Set field the value comes from (weight_kg, reps, duration_s)")
    unit: str = Field("kg", description="Unit of the value: kg, reps or s")

class ExerciseFrequency(BaseModel):
    """Schema for exercise frequency analytics."""
    exercise_name: str = Field(..., description="Name of the exercise")
    count: int = Field(..., description="Number of times the exercise was performed")
    muscle_name: str = Field(..., description="Name of the muscle group targeted")
    exercise_display_name: Optional[str] = Field(None, description="Exercise name in the request locale")
    muscle_display_name: Optional[str] = Field(None, description="Muscle name in the request locale")

class MaxLift(BaseModel):
    """Schema for maximum lift records."""
    exercise_id: str
    exercise_name: str
    muscle_name: str
    exercise_display_name: Optional[str] = Field(None, description="Exercise name in the request locale")
    muscle_display_name: Optional[str] = Field(None, description="Muscle name in the request locale")
    max_value: float
    measurement: str
    metric: str = "weight_kg"
    date: datetime

# Weight Log Schemas
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class WeightLogCreate(BaseModel):
    date: str = Field(..., description="Date of the entry (YYYY-MM-DD)")

    @field_validator("date")
    @classmethod
    def _check_date(cls, value: str) -> str:
        """Only real calendar days in YYYY-MM-DD, the format every client sends."""
        if not _ISO_DAY.match(value):
            raise ValueError("date must be YYYY-MM-DD")
        _date.fromisoformat(value)  # rejects 2026-02-30
        return value

    weight_kg: float = Field(..., description="Body weight in kilograms", gt=0, le=500)
    body_fat_pct: Optional[float] = Field(None, description="Body fat percentage", ge=1, le=70)

class WeightLogResponse(BaseModel):
    id: str
    date: str
    weight_kg: float
    body_fat_pct: Optional[float]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

# Feedback Schemas
FEEDBACK_MAX_LENGTH = 2000


class FeedbackCreate(BaseModel):
    message: str = Field(..., min_length=5, max_length=FEEDBACK_MAX_LENGTH, description="Feedback message from the user")
    rating: Optional[int] = Field(None, description="Optional 1–5 rating", ge=1, le=5)

class FeedbackResponse(BaseModel):
    id: str
    message: str
    rating: Optional[int]
    created_at: datetime
    user_name: str
    user_email: str

    model_config = ConfigDict(from_attributes=True)


class AnalyticsSummary(BaseModel):
    """KPI summary with current and previous period for trend comparison."""
    workout_count: int
    prev_workout_count: int
    total_volume_kg: float
    prev_total_volume_kg: float
    avg_duration_min: Optional[float]
    prev_avg_duration_min: Optional[float]
    pr_count: int
    prev_pr_count: int
    total_sets: int = 0
    prev_total_sets: int = 0
    total_time_s: float = 0.0
    prev_total_time_s: float = 0.0
    total_reps: int = 0
    prev_total_reps: int = 0


class WorkoutFrequencyPoint(BaseModel):
    """Workout count per ISO week."""
    week: str
    count: int


class VolumeTrendPoint(BaseModel):
    """Total exercise volume (kg) per session date."""
    date: datetime
    volume: float
    volume_kind: str = "legacy"


class MuscleBalancePoint(BaseModel):
    """Volume (kg) for a muscle group in a given ISO week."""
    week: str
    muscle: str
    muscle_display_name: Optional[str] = Field(None, description="Muscle name in the request locale")
    volume: float
    sets: int = 0


class SessionDuration(BaseModel):
    """Duration (minutes) of a single workout session."""
    date: datetime
    duration_min: float


# Cardio sync schemas
class SyncCardioRequest(BaseModel):
    """List of workout IDs to push to Google Calendar as cardio events."""
    workout_ids: List[str]


# Exercise Request Schemas
class ExerciseRequestUserInfo(BaseModel):
    """Minimal user info embedded in exercise request responses."""
    id: str
    name: str
    email: str
    picture_url: Optional[str] = None

    model_config = ConfigDict(from_attributes=True)


class ExerciseRequestCreate(BaseModel):
    """Schema for submitting a new exercise or muscle request."""
    type: str
    exercise_name: str
    muscle_id: Optional[str] = None
    muscle_name: Optional[str] = None

    @field_validator("exercise_name")
    @classmethod
    def _check_exercise_name(cls, value: str) -> str:
        return _strip_required_name(value)


class ExerciseRequestReview(BaseModel):
    """Schema for rejecting a request with an optional reason."""
    rejection_reason: Optional[str] = None


def _strip_required_name(value: str) -> str:
    """Trim a name and refuse it when nothing is left."""
    value = value.strip()
    if not value:
        raise ValueError("name must not be blank")
    return value


class ExerciseRequestUpdate(BaseModel):
    """Schema for editing an exercise request's fields."""
    exercise_name: Optional[str] = None

    @field_validator("exercise_name")
    @classmethod
    def _check_exercise_name(cls, value: Optional[str]) -> Optional[str]:
        return None if value is None else _strip_required_name(value)
    muscle_id: Optional[str] = None
    muscle_name: Optional[str] = None


class ExerciseRequestResponse(BaseModel):
    """Schema for returning exercise request details."""
    id: str
    type: str
    exercise_name: str
    muscle_id: Optional[str] = None
    muscle_name: Optional[str] = None
    status: str
    rejection_reason: Optional[str] = None
    exercise_id: Optional[str] = None
    created_at: datetime
    reviewed_at: Optional[datetime] = None
    requested_by: ExerciseRequestUserInfo
    muscle: Optional[Muscle] = None

    model_config = ConfigDict(from_attributes=True)


# ---------------------------------------------------------------------------
# AI assistant (GymChat) schemas
# ---------------------------------------------------------------------------

class ChatMessageItem(BaseModel):
    """A single chat message exchanged with the assistant."""
    role: str = Field(..., description="Message role: 'user' or 'assistant'")
    content: str = Field(..., description="Message text content")
    cards: Optional[List[Dict[str, Any]]] = Field(None, description="Cards shown with an assistant message")


class ChatMessageCreate(BaseModel):
    """Payload to record a chat message. Only user/assistant turns may be stored: a stored
    ``system`` message would be replayed to the model as trusted instructions."""
    role: Literal["user", "assistant"] = Field(..., description="Message role: 'user' or 'assistant'")
    content: str = Field(..., min_length=1, max_length=4000, description="Message text content")
    cards: Optional[List[Dict[str, Any]]] = Field(
        None,
        max_length=CHAT_CARDS_MAX_PER_MESSAGE,
        description="Cards of an assistant message; stored as opaque data (the AI server owns the card schema)",
    )

    @model_validator(mode="after")
    def _cards_only_on_assistant_messages_within_size(self):
        if not self.cards:
            return self
        if self.role != "assistant":
            raise ValueError("Only assistant messages can carry cards")
        for card in self.cards:
            if len(json.dumps(card, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > CHAT_CARD_MAX_BYTES:
                raise ValueError(f"A card exceeds {CHAT_CARD_MAX_BYTES} bytes")
        return self


class ChatMemoryCreate(BaseModel):
    """Payload to upsert a memory fact (by key) for the current user."""
    key: str = Field(..., min_length=1, max_length=100, description="Short label, e.g. 'objetivo'")
    value: str = Field(..., max_length=500, description="Fact to remember")


class ChatMemoryItem(BaseModel):
    """A stored memory fact returned to the assistant."""
    id: str
    key: str
    value: str
    created_at: Optional[str] = None


class ChatUsageInfo(BaseModel):
    """Rate-limit usage for the current user within the active time window."""
    used: int = Field(..., description="Messages sent in the current window")
    limit: Optional[int] = Field(None, description="Allowed messages per window (None = unlimited)")
    reset_at: Optional[str] = Field(None, description="ISO timestamp when the window resets")
    is_root: bool = Field(False, description="Root users are exempt from the limit")


# --- Response bodies of routes that used to return bare dicts (refactor pass 2) ---


class MessageOut(BaseModel):
    message: str
    code: Optional[str] = None
    params: Optional[Dict[str, Any]] = None


class Disconnected(MessageOut):
    revoked_at_google: bool = Field(..., description="False: the access still shows in the Google account")


class DeletedHealthData(BaseModel):
    sleep_logs: int
    daily_health: int
    workout_health_data: int


class HealthDisconnected(Disconnected):
    deleted: DeletedHealthData = Field(..., description="Rows removed; all zero when the data was kept")


class AccountDeletion(BaseModel):
    confirm: Literal["DELETE"] = Field(..., description="Has to be exactly DELETE")
    delete_calendar_events: bool = Field(False, description="Also delete the Calendar events GymHub created")


class DeletedCalendarEvents(BaseModel):
    deleted: int
    not_deleted: int = Field(..., description="Asked for but not done; they stay in the calendar")


class AccountDeleted(MessageOut):
    calendar_events: DeletedCalendarEvents


class CalendarHealthSetting(BaseModel):
    calendar_health_metrics: bool


class CalendarHealthCleanupRequest(BaseModel):
    dry_run: bool = True
    limit: int = Field(50, ge=1, le=100, description="Events checked in this call")
    after: Optional[str] = Field(None, description="next_cursor of the previous call")


class CalendarHealthCleanup(BaseModel):
    dry_run: bool
    checked: int
    found: int = Field(..., description="Events with a health block")
    cleaned: int
    failed: int
    next_cursor: Optional[str] = None


class CalendarCreated(BaseModel):
    id: str
    summary: str


class CalendarOption(BaseModel):
    """A Google Calendar the user can choose to sync to."""
    id: str
    summary: str
    primary: bool = False
    selected: bool = False


class CalendarSelected(BaseModel):
    message: str
    code: Optional[str] = None
    selected_calendar_id: Optional[str] = None


class ReformatAllResult(BaseModel):
    updated: int
    failed: int
    total: int


class ReformatLastResult(BaseModel):
    updated: int
    failed: int
    updated_workouts: List[str]
    failed_workouts: List[str]


class UnreadLine(BaseModel):
    """A Calendar line that looks like a set and was not imported."""
    title: Optional[str] = None
    date: str
    line: str


class CalendarSyncResult(BaseModel):
    """``message`` is the summary in the request locale; the counts let a client build its own."""
    message: str
    correlation_id: str
    code: Optional[str] = None
    sync_type: Optional[str] = None
    processed: int = 0
    deleted: int = 0
    kept_unchanged: int = 0
    unread_lines: List[UnreadLine] = []


class CardioPendingWorkout(BaseModel):
    """A health-provider cardio workout not yet pushed to Google Calendar."""
    id: str
    title: Optional[str] = None
    start_time: str
    end_time: str
    activity_name: Optional[str] = None
    duration_ms: Optional[int] = None
    calories: Optional[int] = None
    heart_rate_avg: Optional[int] = None
    distance_km: Optional[float] = None


class CardioCalendarSyncResult(BaseModel):
    synced: int
    failed: int
    already_synced: int


class GpsFlagsResult(BaseModel):
    updated: int
    checked: int


class HealthMetricsSyncResult(BaseModel):
    sleep_synced: int
    days_synced: int
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    error: Optional[str] = None
    # Set only when the sync was skipped because the last one was recent: nothing was fetched, and the
    # fields below say what is stored (the same as GET /health/sync-status) and when it was last synced.
    skipped: Optional[bool] = None
    last_synced_at: Optional[str] = None
    last_sleep_date: Optional[str] = None
    last_daily_date: Optional[str] = None
    has_data: Optional[bool] = None


class HealthSyncStatus(BaseModel):
    last_sleep_date: Optional[str] = None
    last_daily_date: Optional[str] = None
    has_data: bool


class PlanCreate(BaseModel):
    """A proposed plan to turn into planned workouts; ``card_id`` makes repeating the request safe."""

    card_id: UUID
    workouts: List[WorkoutCreate] = Field(..., min_length=1, max_length=14)


class PlanCalendar(BaseModel):
    synced: int
    failed: int
    connected: bool


class PlanResult(BaseModel):
    card_id: str
    replayed: bool
    workouts: List[Workout]
    calendar: PlanCalendar
