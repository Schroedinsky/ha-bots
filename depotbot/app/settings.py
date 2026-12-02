"""Einstellungen laden: im Home-Assistant-Add-on aus /data/options.json, sonst aus ./options.json bzw. Umgebungsvariablen."""
from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

DEFAULTS = {
    "alpaca_key_id": "", "alpaca_secret": "", "alpaca_mode": "paper",
    "approval_mode": "approve", "notify_service": "notify.mobile_app_iphone_von_kim",
    "budget_usd": 2000.0, "max_per_position_usd": 300.0, "max_positions": 6, "max_new_per_day": 3,
    "daily_loss_limit_usd": 100.0, "stop_loss_pct": 8.0, "take_profit_pct": 20.0,
    "trailing_start_pct": 10.0, "trailing_pct": 7.0, "max_hold_days": 10,
    "entry_score": 45, "min_signal_types": 2, "max_run_up_pct": 20.0, "min_price_usd": 5.0,
    "reddit_client_id": "", "reddit_client_secret": "", "reddit_username": "",
    "sec_contact_email": "", "anthropic_api_key": "", "anthropic_model": "claude-sonnet-5-5",
    "max_ai_checks_per_day": 15, "api_token": "",
    "market_filter": True, "market_selloff_pct": 2.0, "earnings_block_days": 2,
    "watchlist": "NVDA,IONQ,AMD,AVGO,TSM,MU,ARM,RGTI,QBTS,QUBT", "watchlist_bonus": 5.0, "sector_bonus": 5.0,
    "trump_enabled": True, "trump_push": True, "trump_sell_on_negative": True, "trump_sector_bonus": 10.0,
    "trump_ai_checks_per_day": 40,
    "momentum_max_position_usd": 600.0, "momentum_score": 65, "momentum_min_rvol": 2.0, "momentum_min_ai_confidence": 4,
}


@dataclass
class Settings:
    raw: dict
    data_dir: Path
    ha_url: str
    ha_ws_url: str
    ha_token: str
    in_addon: bool
    extra: dict = field(default_factory=dict)

    def __getattr__(self, name):  # bequemer Zugriff: settings.budget_usd
        raw = self.__dict__.get("raw", {})
        if name in raw:
            return raw[name]
        raise AttributeError(name)

    @property
    def alpaca_ready(self) -> bool:
        return bool(self.raw.get("alpaca_key_id") and self.raw.get("alpaca_secret"))

    @property
    def reddit_ready(self) -> bool:
        return bool(self.raw.get("reddit_client_id") and self.raw.get("reddit_client_secret"))

    @property
    def ai_ready(self) -> bool:
        return bool(self.raw.get("anthropic_api_key"))

    @property
    def live(self) -> bool:
        return self.raw.get("alpaca_mode") == "live"


def load() -> Settings:
    addon_opts = Path("/data/options.json")
    in_addon = addon_opts.exists()
    path = addon_opts if in_addon else Path(os.environ.get("DEPOTBOT_OPTIONS", "options.json"))
    raw = dict(DEFAULTS)
    if path.exists():
        raw.update({k: v for k, v in json.loads(path.read_text()).items() if v is not None})
    data_dir = Path("/data") if in_addon else Path(os.environ.get("DEPOTBOT_DATA", "data"))
    data_dir.mkdir(parents=True, exist_ok=True)

    # Zugangsschlüssel für den Abruf aus dem Heimnetz: einmal erzeugen und merken
    token_file = data_dir / "api_token"
    if not raw.get("api_token"):
        if not token_file.exists():
            token_file.write_text(secrets.token_urlsafe(24))
        raw["api_token"] = token_file.read_text().strip()

    sup = os.environ.get("SUPERVISOR_TOKEN")
    if sup:
        ha_url, ha_ws, ha_token = "http://supervisor/core", "ws://supervisor/core/websocket", sup
    else:
        ha_url = os.environ.get("HA_URL", "").rstrip("/")
        ha_ws = ha_url.replace("http", "ws", 1) + "/api/websocket" if ha_url else ""
        ha_token = os.environ.get("HA_TOKEN", "")
    return Settings(raw=raw, data_dir=data_dir, ha_url=ha_url, ha_ws_url=ha_ws, ha_token=ha_token, in_addon=in_addon)
