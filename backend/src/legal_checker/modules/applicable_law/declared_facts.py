"""Use what the uploader declared (C01) where the contract says nothing, for scope only.

The contract profile (C02) holds evidenced values only, and stays that way: the declaration is
read by scope resolution alone and recorded on each scope row. A value the contract states, or
states in conflicting ways, is never replaced. Catalog clauses that require a fact with source
evidence still do not accept a declaration; their rows stay exactly as without one, so the
report keeps saying that the contract lacks the fact.
"""

from legal_checker.modules.applicable_law.scope_resolver import ScopeResolver
from legal_checker.modules.legal_knowledge.models import KnowledgeSnapshot
from legal_checker.shared.contracts.assessment import DeclaredFacts
from legal_checker.shared.contracts.common import Context
from legal_checker.shared.contracts.document_intelligence import ContractProfile
from legal_checker.shared.contracts.scope import ScopeResolution


def usable_declarations(profile: ContractProfile, declared: DeclaredFacts) -> dict[str, object]:
    conflicting = {f.ten_truong for f in profile.facts if f.trang_thai == "CONFLICT"}
    return {
        name: value
        for name, value in declared.model_dump(exclude_none=True).items()
        if getattr(profile.profile, name) is None and f"profile.{name}" not in conflicting
    }


class DeclaredFactsScopeResolver:
    """Wraps the catalog resolver; without usable declarations its output is unchanged."""

    def __init__(self, inner: ScopeResolver, declared: DeclaredFacts):
        self.inner = inner
        self.declared = declared

    def resolve(
        self, context: Context, profile: ContractProfile, knowledge: KnowledgeSnapshot
    ) -> list[ScopeResolution]:
        rows = self.inner.resolve(context, profile, knowledge)
        used = usable_declarations(profile, self.declared)
        if not used:
            return rows
        assumed = profile.model_copy(
            update={"profile": profile.profile.model_copy(update=used)}, deep=True
        )
        provenance = {
            "profile": profile.profile.model_dump(mode="json"),
            "declared_facts": {"source": "C01_DECLARED", "values": used},
        }
        settled = {
            row.requirement_id: row.model_copy(
                update={"profile_snapshot_json": {**row.profile_snapshot_json, **provenance}}
            )
            for row in self.inner.resolve(context, assumed, knowledge)
            if row.scope_status != "UNKNOWN"
        }
        return [
            settled.get(row.requirement_id, row) if row.scope_status == "UNKNOWN" else row
            for row in rows
        ]
