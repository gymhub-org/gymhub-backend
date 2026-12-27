"""The tables of the application, one module per feature.

Import them from here (``models.Workout``): importing the package registers every table on ``Base``.
The catalog's name and instruction tables live with their feature, in ``app/catalog/models.py``.
"""
from .. import clock
from ..database import Base
from .assistant import ChatMemory, ChatMessage, ChatUsage
from .exercises import Exercise, ExerciseRequest, Muscle
from .health import DailyHealth, HealthData, SleepLog, WeightLog
from .ids import generate_uuid
from .users import User, UserConsent, UserFeedback, UserTokens
from .workouts import ExerciseSet, PlanApplication, Workout

__all__ = [
    "Base",
    "ChatMemory",
    "ChatMessage",
    "ChatUsage",
    "DailyHealth",
    "Exercise",
    "ExerciseRequest",
    "ExerciseSet",
    "HealthData",
    "Muscle",
    "PlanApplication",
    "SleepLog",
    "User",
    "UserConsent",
    "UserFeedback",
    "UserTokens",
    "WeightLog",
    "Workout",
    "clock",
    "generate_uuid",
]
