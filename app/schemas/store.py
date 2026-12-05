from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.store_markets import default_markets


class StoreCreate(BaseModel):
    name: str
    browser_backend: str = 'chrome'
    browser_config: dict = {}
    ziniao_account_id: str | None = None
    browser_oauth: str | None = None
    platforms: list[str] = Field(default_factory=lambda: ['taobao'])
    countries: list[str] = Field(default_factory=list)
    platform_countries: dict[str, list[str]] = Field(default_factory=dict)

    @model_validator(mode='after')
    def fill_omitted_markets(self):
        supplied = self.model_fields_set.copy()
        if self.platform_countries and 'platforms' not in supplied:
            self.platforms = list(self.platform_countries)
        if 'platform_countries' not in supplied:
            self.platform_countries = default_markets(self.platforms)
            if len(self.platforms) == 1 and 'countries' in supplied:
                self.platform_countries[self.platforms[0]] = self.countries[:]
            elif 'countries' in supplied:
                # A flat list cannot assign sites to multiple marketplaces.
                self.platform_countries = {}
        if 'countries' not in supplied:
            markets = self.platform_countries or default_markets(self.platforms)
            self.countries = list(
                dict.fromkeys(
                    country for sites in markets.values() for country in sites
                )
            )
        return self


class StoreUpdate(BaseModel):
    name: str | None = None
    browser_config: dict | None = None
    platforms: list[str] | None = None
    countries: list[str] | None = None
    platform_countries: dict[str, list[str]] | None = None


class CategoryPropsUpdate(BaseModel):
    props: dict[str, str | list[str] | None] = {}
    merge: bool = False


class StoreResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    browser_backend: str
    browser_config: dict
    ziniao_account_id: str | None
    browser_oauth: str | None
    platforms: list[str]
    countries: list[str]
    platform_countries: dict[str, list[str]]
    external_cdp_port: int | None = None
    external_cdp_meta: dict[str, Any] | None = None
    created_at: str
    updated_at: str
