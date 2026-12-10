"""Einstellungen laden: im Home-Assistant-Add-on aus /data/options.json, sonst aus ./options.json bzw. Umgebungsvariablen."""
from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

DEFAULTS = {
    "alpaca_key_id": "", "alpaca_secret": "", "alpaca_mode": "paper", "trading_mode": "auto",
    "notify_service": "notify.mobile_app_iphone_von_kim", "push_trades": True, "push_phase_change": True,
    "budget_usd": 2000.0, "long_share_pct": 30.0, "rebalance_band_pct": 10.0,
    "swing_risk_pct": 2.0, "swing_max_alloc_pct": 100.0, "daily_loss_limit_usd": 75.0,
    "init_stop_atr": 2.5, "trail_atr": 3.0, "overheat_mayer": 2.0, "accum_drawdown_pct": 50.0,
    "fee_pct": 0.25, "api_token": "",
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
    def auto(self) -> bool:
        return self.raw.get("trading_mode") == "auto"

    def cycle_params(self) -> dict:
        return {"overheat_mayer": float(self.raw["overheat_mayer"]), "overheat_full_mayer": float(self.raw["overheat_mayer"]) + 0.5,
                "accum_drawdown": -float(self.raw["accum_drawdown_pct"]) / 100}

    def swing_params(self) -> dict:
        return {"risk_pct": float(self.raw["swing_risk_pct"]), "max_alloc": float(self.raw["swing_max_alloc_pct"]) / 100,
                "init_stop_atr": float(self.raw["init_stop_atr"]), "trail_atr": float(self.raw["trail_atr"])}

    @property
    def live(self) -> bool:
        return self.raw.get("alpaca_mode") == "live"


def load() -> Settings:
    addon_opts = Path("/data/options.json")
    in_addon = addon_opts.exists()
    path = addon_opts if in_addon else Path(os.environ.get("BTCBOT_OPTIONS", "options.json"))
    raw = dict(DEFAULTS)
    if path.exists():
        raw.update({k: v for k, v in json.loads(path.read_text()).items() if v is not None})
    data_dir = Path("/data") if in_addon else Path(os.environ.get("BTCBOT_DATA", "data"))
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
