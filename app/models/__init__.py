from app.models.ad_declaration import AdTaskDeclaration
from app.models.api_token import ApiToken
from app.models.app_settings import AppSettings
from app.models.browser_session import BrowserSession
from app.models.chat_bot import ChatBot
from app.models.collect_publish import CollectedItem, PublishRecord
from app.models.custom_mcp_server import CustomMcpServer
from app.models.email_account import EmailAccount
from app.models.event import Event
from app.models.event_activity import EventActivity
from app.models.main_3_4 import (
    Main34Candidate,
    Main34Item,
    Main34Writeback,
)
from app.models.material_center import (
    MaterialCenterCandidate,
    MaterialCenterItem,
)
from app.models.report_declaration import ReportRunDeclaration
from app.models.request_log import RequestLog
from app.models.schedule import Schedule
from app.models.schedule_state import ScheduleState
from app.models.screenshot import Screenshot
from app.models.store import Store
from app.models.store_category_props import StoreCategoryProps
from app.models.store_email_link import StoreEmailLink
from app.models.sync_state import SyncState
from app.models.task import Task
from app.models.task_attachment import TaskAttachment
from app.models.task_log import TaskLog
from app.models.task_message import TaskMessage
from app.models.task_step import TaskStep
from app.models.user import User
from app.models.ziniao_account import ZiniaoAccount

_all_models = [
    AppSettings,
    AdTaskDeclaration,
    ReportRunDeclaration,
    RequestLog,
    ApiToken,
    User,
    Store,
    BrowserSession,
    Schedule,
    ScheduleState,
    Task,
    TaskStep,
    Screenshot,
    TaskLog,
    TaskAttachment,
    TaskMessage,
    ZiniaoAccount,
    Event,
    EventActivity,
    EmailAccount,
    StoreEmailLink,
    SyncState,
    ChatBot,
    Main34Item,
    Main34Candidate,
    Main34Writeback,
    MaterialCenterItem,
    MaterialCenterCandidate,
    CollectedItem,
    PublishRecord,
    CustomMcpServer,
    StoreCategoryProps,
]
