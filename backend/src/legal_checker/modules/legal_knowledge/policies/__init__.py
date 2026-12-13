"""Data-driven versioned legal policy loaders with KnowledgeSnapshot overrides."""

import json
from datetime import date
from functools import lru_cache
from importlib.resources import files
from typing import Any

from pydantic import ConfigDict, Field

from legal_checker.modules.legal_knowledge.models import KnowledgeSnapshot
from legal_checker.shared.contracts.common import Model, RequirementStatus

_POLICY_FILES = files("legal_checker.modules.legal_knowledge.policies")


class ScopePolicy(Model):
    model_config = ConfigDict(extra="allow")

    policy_id: str = Field(min_length=1)
    version: str = Field(default="1.0.0")
    law_2024_cutoff: date
    social_housing_maintenance_exception: str
    post_2024_social_housing_excluded_groups: list[str] = Field(default_factory=list)
    post_2024_social_housing_excluded_families: list[str] = Field(default_factory=list)
    commercial_only_requirements: list[str] = Field(default_factory=list)
    party_capacity_checks: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)


class LocalConditionSpec(Model):
    question: str = Field(min_length=1)
    applies_when_present: bool
    review_note: str | None = None


class LocalConditionPolicy(Model):
    model_config = ConfigDict(extra="allow")

    policy_id: str = Field(min_length=1)
    version: str = Field(default="1.0.0")
    conditions: dict[str, LocalConditionSpec] = Field(default_factory=dict)
    interpretation_notes: dict[str, str] = Field(default_factory=dict)


class AggregationRuleMap(Model):
    on_blocker: RequirementStatus = "INSUFFICIENT"
    on_violated: RequirementStatus = "NON_COMPLIANT"
    on_unknown: RequirementStatus = "INSUFFICIENT"
    on_all_missing: RequirementStatus = "NON_COMPLIANT"
    on_mixed_satisfied_missing: RequirementStatus = "PARTIAL"
    on_all_satisfied: RequirementStatus = "COMPLIANT"


class AggregationPolicySpec(Model):
    model_config = ConfigDict(extra="allow")

    policy_id: str = Field(min_length=1)
    trang_thai: str = "ENGINE_POLICY"
    priority: list[str]
    conditions: dict[str, str]
    rules: AggregationRuleMap = Field(default_factory=AggregationRuleMap)


def _read_json_resource(filename: str) -> dict[str, Any]:
    return json.loads(_POLICY_FILES.joinpath(filename).read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _default_scope_policy() -> ScopePolicy:
    return ScopePolicy.model_validate(_read_json_resource("scope_policy_v1.json"))


@lru_cache(maxsize=1)
def _default_conditional_policy() -> LocalConditionPolicy:
    return LocalConditionPolicy.model_validate(
        _read_json_resource("draft_local_conditions_v1.json")
    )


@lru_cache(maxsize=1)
def _default_aggregation_policies() -> dict[str, AggregationPolicySpec]:
    raw = _read_json_resource("aggregation_policies.json").get("policies", {})
    return {pid: AggregationPolicySpec.model_validate(spec) for pid, spec in raw.items()}


def load_scope_policy(knowledge: KnowledgeSnapshot | None = None) -> ScopePolicy:
    tables = getattr(knowledge, "tables", None) or {}
    rows = tables.get("scope_policies") or []
    if rows:
        active = next((r for r in rows if r.get("active", True)), rows[0])
        return ScopePolicy.model_validate(active)
    return _default_scope_policy()


def load_conditional_review_policy(
    knowledge: KnowledgeSnapshot | None = None,
) -> LocalConditionPolicy:
    tables = getattr(knowledge, "tables", None) or {}
    rows = tables.get("local_condition_policies") or []
    if rows:
        active = next((r for r in rows if r.get("active", True)), rows[0])
        return LocalConditionPolicy.model_validate(active)
    return _default_conditional_policy()


def load_aggregation_policy(
    policy_id: str | None,
    knowledge: KnowledgeSnapshot | None = None,
) -> AggregationPolicySpec | None:
    if not policy_id:
        return None
    tables = getattr(knowledge, "tables", None) or {}
    for row in tables.get("aggregation_policy_specs") or []:
        if row.get("policy_id") == policy_id or row.get("quy_tac_tong_hop_id") == policy_id:
            return AggregationPolicySpec.model_validate(row)
    return _default_aggregation_policies().get(policy_id)
