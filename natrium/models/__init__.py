"""Все модели импортируются здесь, чтобы Alembic видел полную метаданную."""

from natrium.models.access import AccessPeriod, ContactSettings
from natrium.models.admin import AdminAiCall, AdminAuditEvent, AdminLoginLimit, AdminSession, AdminUser
from natrium.models.catalog import ContentItem, ContentProgress, DeletedContentItem, Direction, Level, LevelChallenge
from natrium.models.demo import DemoState
from natrium.models.diary import (
    DiaryAnalysisOperation, DiaryAnalysisUsage, DiaryDraft, DiaryEntry, DiaryEntryItem, DiaryGoals,
    NutritionDraft, NutritionDraftOperation, NutritionDraftReceipt, SavedDish,
)
from natrium.models.food_journal import FoodJournalEntry
from natrium.models.nutrition import ActivityEntry, NutritionGoalVersion, NutritionProfile
from natrium.models.program import (
    Assignment,
    BotOutbox,
    ChallengeCompletion,
    Checklist,
    ChecklistLine,
    DirectionWeek,
    HabitCheck,
    ProgramWeek,
    ProgressOffer,
    UserEvent,
)
from natrium.models.report_delivery import NutritionReportSettings
from natrium.models.rewards import (
    ContentDelivery,
    PointsLedger,
    PraisePhrase,
    StreakDay,
    Survey,
    SurveyAnswer,
    SurveyOption,
    SurveyQuestion,
    SurveySettings,
    UserAchievement,
    UserRewards,
)
from natrium.models.service import ServiceOutage, ServiceState
from natrium.models.texts import BotText
from natrium.models.trainers import Trainer, TrainerNotification
from natrium.models.users import TelegramUser, UserProfile

__all__ = [
    "AccessPeriod",
    "AdminAiCall",
    "AdminAuditEvent",
    "AdminLoginLimit",
    "AdminSession",
    "AdminUser",
    "Assignment",
    "BotOutbox",
    "BotText",
    "ChallengeCompletion",
    "Checklist",
    "ChecklistLine",
    "ContactSettings",
    "ContentDelivery",
    "ContentItem",
    "DeletedContentItem",
    "ContentProgress",
    "Direction",
    "DemoState",
    "DiaryAnalysisOperation",
    "DiaryAnalysisUsage",
    "DiaryDraft",
    "DiaryEntry",
    "FoodJournalEntry",
    "DiaryEntryItem",
    "DiaryGoals",
    "NutritionDraft",
    "NutritionDraftOperation",
    "NutritionDraftReceipt",
    "SavedDish",
    "ServiceOutage",
    "ServiceState",
    "ActivityEntry",
    "NutritionGoalVersion",
    "NutritionProfile",
    "NutritionReportSettings",
    "DirectionWeek",
    "HabitCheck",
    "Level",
    "LevelChallenge",
    "PointsLedger",
    "PraisePhrase",
    "ProgramWeek",
    "ProgressOffer",
    "StreakDay",
    "Survey",
    "SurveyAnswer",
    "SurveyOption",
    "SurveyQuestion",
    "SurveySettings",
    "TelegramUser",
    "Trainer",
    "TrainerNotification",
    "UserAchievement",
    "UserEvent",
    "UserProfile",
    "UserRewards",
]
