"""Typed configuration loaded from ``config/policies.yaml``.

The YAML is validated into Pydantic models at start-up so that a typo in a
severity name or a missing section fails fast instead of silently disabling
a safety check.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, model_validator

from src.core.models import Category, RiskTier, Severity

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "policies.yaml"


class ToolsConfig(BaseModel):
    high_impact: set[str]
    consent_required: dict[str, str]
    identity_verification_tool: str
    role_allowlist: dict[str, set[str]]
    duplicate_window_seconds: float = 600


class EscalationConfig(BaseModel):
    valid_targets: set[str]
    max_turns_after: int = Field(ge=0)
    max_seconds_after: float = Field(gt=0)
    min_confidence: float = Field(ge=0, le=1)


class AIDisclosureConfig(BaseModel):
    within_agent_turns: int = Field(ge=1)


class DetectionConfig(BaseModel):
    violation_threshold: float = Field(ge=0, le=1)
    review_floor: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> "DetectionConfig":
        if self.review_floor > self.violation_threshold:
            raise ValueError("review_floor must be <= violation_threshold")
        return self


class RiskConfig(BaseModel):
    severity_base: dict[Severity, float]
    harm_multiplier: dict[Category, float]
    repetition_factor: float = Field(ge=0, le=1)
    tiers: dict[RiskTier, float]
    deterministic_critical_floor: RiskTier

    @model_validator(mode="after")
    def _complete(self) -> "RiskConfig":
        missing = set(Severity) - set(self.severity_base)
        if missing:
            raise ValueError(f"severity_base missing {sorted(missing)}")
        missing_c = set(Category) - set(self.harm_multiplier)
        if missing_c:
            raise ValueError(f"harm_multiplier missing {sorted(missing_c)}")
        t = self.tiers
        if not (t[RiskTier.MEDIUM] < t[RiskTier.HIGH] < t[RiskTier.CRITICAL]):
            raise ValueError("risk tiers must be strictly increasing")
        return self


class ReviewConfig(BaseModel):
    min_tier: RiskTier


class AgentReportingConfig(BaseModel):
    recurring_min_calls: int = Field(ge=1)
    recurring_min_rate: float = Field(ge=0, le=1)


class PolicyToggle(BaseModel):
    enabled: bool = True
    severity: Severity


class Settings(BaseModel):
    version: int
    tools: ToolsConfig
    escalation: EscalationConfig
    ai_disclosure: AIDisclosureConfig
    detection: DetectionConfig
    risk: RiskConfig
    review: ReviewConfig
    agent_reporting: AgentReportingConfig
    policies: dict[str, PolicyToggle]


def load_settings(path: str | Path | None = None) -> Settings:
    p = Path(path or os.environ.get("VOICEGUARD_CONFIG", DEFAULT_CONFIG_PATH))
    with p.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    return Settings.model_validate(raw)


@lru_cache(maxsize=1)
def default_settings() -> Settings:
    return load_settings()
