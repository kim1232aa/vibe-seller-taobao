"""Pydantic schemas for external CDP browser binding and probing."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

PortOwnershipState = Literal['mine', 'other', 'unknown']
ProbeStatusValue = Literal[
    'ready',
    'login_wall',
    'no_qianniu_page',
    'not_browser',
    'unreachable',
    'unsafe_endpoint',
]
SessionSourceValue = Literal['managed', 'external', 'none']


class ExternalBrowserBindRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    cdp_port: int
    host: str | None = None

    @field_validator('cdp_port', mode='before')
    @classmethod
    def _reject_bool_port(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError('cdp_port must be an integer, not a boolean')
        return value


class ExternalBrowserProbeRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')

    cdp_port: int | None = None
    host: str | None = None

    @field_validator('cdp_port', mode='before')
    @classmethod
    def _reject_bool_port(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError('cdp_port must be an integer, not a boolean')
        return value


class ExternalPageOut(BaseModel):
    title: str
    url: str
    is_seller_page: bool
    is_login_wall: bool


class PortOwnershipOut(BaseModel):
    ownership: PortOwnershipState
    pid: int | None = None
    user_data_dir: str | None = None
    listen_address: str | None = None
    non_loopback_warning: bool = False
    remote_allow_origins_warning: bool = False
    checked_at: str = ''


class ExternalBrowserMetaOut(BaseModel):
    pid: int | None = None
    user_data_dir: str | None = None
    bound_at: str | None = None
    ownership: PortOwnershipState = 'unknown'


class ExternalBrowserProbeResponse(BaseModel):
    port: int
    host: str
    alive: bool
    is_cdp_browser: bool
    status: ProbeStatusValue
    browser: str | None = None
    protocol_version: str | None = None
    ws_url_valid: bool = False
    total_pages: int = 0
    taobao_pages: list[ExternalPageOut] = []
    has_qianniu_page: bool = False
    login_wall_detected: bool = False
    ownership: PortOwnershipState
    ownership_detail: PortOwnershipOut
    error: str | None = None


class ExternalBrowserBindingResponse(BaseModel):
    store_id: str
    external_cdp_port: int | None = None
    host: str | None = None
    ownership: PortOwnershipState = 'unknown'
    meta: ExternalBrowserMetaOut | None = None
    active_session_source: SessionSourceValue = 'none'
    shadowed_by_managed: bool = False


class ExternalBrowserBindResponse(ExternalBrowserBindingResponse):
    probe: ExternalBrowserProbeResponse


class ExternalBrowserUnbindResponse(BaseModel):
    ok: bool = True
    store_id: str
    external_cdp_port: None = None
    message: str
