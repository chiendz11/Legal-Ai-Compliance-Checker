"""Narrow, source-backed bindings for draft clauses, not human approval or receipts."""

import re
from datetime import date
from decimal import Decimal, localcontext

from legal_checker.modules.compliance.decision_rules import load_decision_rule
from legal_checker.modules.compliance.numeric_rules import (
    PERCENT_OF_PRICE,
    NumericInputError,
    number,
)
from legal_checker.modules.compliance.review_scope import PERFORMANCE_WORDING, WORDED_BREACHES
from legal_checker.modules.retrieval.fact_evidence import fold

_SEPARATE_MAINT_RE = re.compile(
    r"\b(?:ngoai\s+gia\s+ban|khong\s+bao\s+gom\s+trong\s+gia\s+ban|"
    r"tach\s+rieng\s+(?:voi|khoi)\s+gia\s+ban|chua\s+bao\s+gom\s+kinh\s+phi\s+bao\s+tri)\b"
)
_INCLUDED_MAINT_RE = re.compile(
    r"\b(?:tinh\s+vao\s+tien\s+ban|da\s+bao\s+gom\s+kinh\s+phi\s+bao\s+tri|"
    r"gom\s+kinh\s+phi\s+bao\s+tri\s+trong\s+gia\s+ban)\b"
)
_VAT_INCLUDED_RE = re.compile(
    r"(?<!chua\s)(?<!khong\s)\b(?:da\s+bao\s+gom|bao\s+gom|gom)\s+"
    r"(?:thue\s+(?:gtgt|gia\s+tri\s+gia\s+tang)|vat)\b"
)
_VAT_EXCLUDED_RE = re.compile(
    r"\b(?:chua\s+bao\s+gom|khong\s+bao\s+gom|khong\s+gom|chua\s+gom)\s+"
    r"(?:thue\s+(?:gtgt|gia\s+tri\s+gia\s+tang)|vat)\b"
)


def bind_maintenance_ratio(record, criterion, sources, knowledge):
    """Schema-driven maintenance ratio binding for both 2014 and 2024 Housing Law rules."""
    if record.facts.get("assessment_mode") != "DRAFT_REVIEW":
        return
    _, conditions, issues = load_decision_rule(criterion["tieu_chi_id"], "SATISFIED", knowledge)
    numeric = conditions.get("numeric_rule") or {}
    if issues or "maintenance_ratio" not in numeric:
        return
    is_legacy_2014 = numeric.get("denominator") == "apartment_value"
    is_new_2024 = numeric.get("separate_from_sale_price") is True
    if not (is_legacy_2014 or is_new_2024):
        return
    if is_new_2024 and "maintenance_stated_percent" in sources:
        # The law fixes one share. A contract that states another breaks it whatever the base
        # and however it is billed; the right share still needs the checks below.
        stated = number(sources["maintenance_stated_percent"][0], "stated maintenance percent")
        if stated != number(numeric["maintenance_ratio"], "maintenance ratio") * 100:
            record.facts.update(
                numeric_scope=numeric["scope"],
                maintenance_base="100",
                maintenance_base_unit=PERCENT_OF_PRICE,
                maintenance_base_kind="APARTMENT_OR_SOLD_AREA_VALUE",
                maintenance_amount=str(stated),
                maintenance_amount_unit=PERCENT_OF_PRICE,
                numeric_fact_source="maintenance_stated_percent",
                numeric_binding_authority="BACKEND_SOURCE_CHECK_DRAFT_ONLY",
            )
            return
    required = {
        "gia_ban",
        "maintenance_amount",
        "maintenance_percent",
        "maintenance_base_reference",
    }
    if (
        not required <= sources.keys()
        or sources["maintenance_base_reference"][0] != "STATED_SALE_PRICE"
    ):
        record.facts["numeric_binding_issue"] = (
            "Explicit same-basis maintenance denominator not established"
        )
        return
    price = sources["gia_ban"][0]
    if not isinstance(price, dict) or price.get("don_vi") not in {"VND", "USD", "EUR"}:
        return
    price_quotes = fold(" ".join(e.trich_dan for e in sources["gia_ban"][1]))
    if _VAT_INCLUDED_RE.search(price_quotes) and not _VAT_EXCLUDED_RE.search(price_quotes):
        # Art. 108 Housing Law 2014 & Art. 152 Housing Law 2023 compute 2% maintenance on
        # the VAT-exclusive sale price; never rubber-stamp SATISFIED on a VAT-inclusive base.
        record.facts["numeric_binding_issue"] = (
            "Stated sale price includes VAT; VAT-exclusive maintenance denominator not established"
        )
        return
    unit = price["don_vi"]
    amount_quotes = " ".join(e.trich_dan for e in sources["maintenance_amount"][1])
    if not re.search(rf"\b{unit}\b", amount_quotes, re.I):
        return
    try:
        base = number(price.get("so_tien"), "declared apartment value", positive=True)
        amount = number(sources["maintenance_amount"][0], "maintenance amount")
        percent = number(sources["maintenance_percent"][0], "stated maintenance percent")
    except NumericInputError:
        record.facts["numeric_binding_issue"] = "Invalid source-backed maintenance numbers"
        return
    with localcontext() as arithmetic:
        arithmetic.prec = 400
        conflicting = amount * 100 != base * percent
    if conflicting:
        record.gates.evidence_conflict = True
        record.facts["numeric_binding_issue"] = "Stated maintenance percentage and amount conflict"
        return
    reference = "BACKEND_STATED_CONTRACT_RATIO_V1:" + record.facts["contract_source_sha256"]
    if is_legacy_2014:
        record.facts.update(
            numeric_scope=numeric["scope"],
            numeric_target="MAINTENANCE_RATIO",
            numeric_target_reviewed=True,
            numeric_target_review_reference=reference,
            denominator_definition_reviewed=True,
            denominator_definition_review_reference=reference,
            denominator_definition_scope="STATED_CONTRACT_VALUE_ONLY",
            apartment_value=str(base),
            apartment_value_unit=unit,
            maintenance_amount=str(amount),
            maintenance_amount_unit=unit,
            numeric_binding_authority="BACKEND_SOURCE_CHECK_DRAFT_ONLY",
        )
        return
    # 2024 Housing Law schema: require explicit source-backed separate_from_sale_price evidence.
    all_maint_quotes = fold(
        " ".join(
            e.trich_dan
            for key in ("maintenance_amount", "maintenance_percent", "maintenance_base_reference")
            for e in sources.get(key, (None, ()))[1]
        )
    )
    has_sep = bool(_SEPARATE_MAINT_RE.search(all_maint_quotes))
    has_inc = bool(_INCLUDED_MAINT_RE.search(all_maint_quotes))
    if has_sep == has_inc:
        record.facts["numeric_binding_issue"] = (
            "Explicit separate_from_sale_price disposition not established"
        )
        return
    record.facts.update(
        numeric_scope=numeric["scope"],
        maintenance_base=str(base),
        maintenance_base_unit=unit,
        maintenance_base_kind="APARTMENT_OR_SOLD_AREA_VALUE",
        maintenance_amount=str(amount),
        maintenance_amount_unit=unit,
        separate_from_sale_price=has_sep,
        numeric_binding_authority="BACKEND_SOURCE_CHECK_DRAFT_ONLY",
    )


# The contract price may add the 2% upkeep fee to the price the instalments share out, so a
# share this close above a limit could still be within it.
_PRICE_BASE_MARGIN = Decimal("1.02")
_PAYMENT_LIMITS = {
    "first_payment_including_deposit_lte_ratio": (
        "payment_first_percent",
        "first_payment_excluding_deposit",
        None,
    ),
    "prehandover_cumulative_lte_ratio": (
        "payment_before_handover_percent",
        "cumulative_payment",
        "before_handover",
    ),
    "before_certificate_cumulative_lte_ratio": (
        "payment_before_certificate_percent",
        "cumulative_payment",
        "before_certificate",
    ),
}


def bind_payment_limits(record, criterion, sources, profile, knowledge):
    """Keep a payment limit of Điều 25 in review only when the agreed schedule is over it.

    Shares of one price need no currency. The lower limit for a foreign-owned seller applies
    only when the contract states that ownership. Within the limit nothing is concluded: what
    is really collected is not in a draft.
    """
    if record.facts.get("performance_wording_reviewed") is not True:
        return
    _, conditions, issues = load_decision_rule(criterion["tieu_chi_id"], "VIOLATED", knowledge)
    numeric = conditions.get("numeric_rule") or {}
    kind = next((k for k in _PAYMENT_LIMITS if k in numeric), None)
    if kind is None:
        return
    p = profile.profile
    source, amount_name, moment = _PAYMENT_LIMITS[kind]
    foreign = p.ben_ban_co_von_nuoc_ngoai
    limit = number(numeric[kind], kind) * 100
    if moment == "before_handover" and foreign is True:
        limit = number(numeric["foreign_seller_art10_4_lte_ratio"], "foreign limit") * 100
    share = number(sources[source][0], source)
    deposit = None
    if moment is None and "payment_deposit_extra_percent" in sources:
        deposit = number(sources["payment_deposit_extra_percent"][0], "deposit percent")
    total = share + (deposit or 0)
    if (
        issues
        or numeric.get("scope") != "FUTURE_COMMERCIAL"
        or p.tinh_trang_tai_san != "HINH_THANH_TRONG_TUONG_LAI"
        or p.la_nha_o_xa_hoi is True
        or total <= limit
    ):
        del record.facts["performance_wording_reviewed"]
        return
    if total <= limit * _PRICE_BASE_MARGIN:
        record.facts["numeric_binding_issue"] = "Share too close to the limit to fix its base"
        return
    record.facts.update(
        {
            "numeric_scope": numeric["scope"],
            "contract_price": "100",
            "contract_price_unit": PERCENT_OF_PRICE,
            amount_name: str(share),
            f"{amount_name}_unit": PERCENT_OF_PRICE,
            "numeric_fact_source": source,
            "numeric_binding_authority": "BACKEND_SOURCE_CHECK_DRAFT_ONLY",
        }
    )
    if moment:
        record.facts[moment] = True
    if deposit is not None:
        record.facts.update(deposit=str(deposit), deposit_unit=PERCENT_OF_PRICE)
    if foreign is not None:
        record.facts["foreign_seller_art10_4"] = foreign


def bind_worded_breach(record, criterion, sources):
    """Name the fact that states a breach in full, for the backend to conclude on."""
    key = criterion["tieu_chi_id"]
    if key in WORDED_BREACHES and record.facts.get("performance_wording_reviewed") is True:
        (fact,) = PERFORMANCE_WORDING[key]
        if sources[fact][0] is True:
            record.facts["numeric_fact_source"] = fact


def bind_filing_deadline(record, criterion, sources, knowledge):
    """Keep the 50-day filing rule in review only when the contract agrees to a longer time.

    A deadline within the limit concludes nothing: whether the seller files in time is not in
    a draft.
    """
    if (
        record.facts.get("performance_wording_reviewed") is not True
        or "certificate_filing_days" not in sources
    ):
        return
    _, conditions, issues = load_decision_rule(criterion["tieu_chi_id"], "VIOLATED", knowledge)
    numeric = conditions.get("numeric_rule") or {}
    if "application_submission_max_days" not in numeric:
        return
    days = number(sources["certificate_filing_days"][0], "certificate_filing_days")
    if issues or days <= number(numeric["application_submission_max_days"], "filing limit"):
        del record.facts["performance_wording_reviewed"]
        return
    record.facts.update(
        submission_elapsed_days=str(days),
        submission_unit="DAY",
        submission_start="HANDOVER",
        submission_event="APPLICATION_SUBMISSION",
        submission_deadline_agreed=True,
        buyer_voluntarily_self_files=False,
        numeric_fact_source="certificate_filing_days",
        numeric_binding_authority="BACKEND_SOURCE_CHECK_DRAFT_ONLY",
    )


def bind_deposit_price(record, criterion, sources, knowledge):
    """Schema-driven DEPOSIT_PRICE binding for CONTRACT_TEXT deposit criteria."""
    if (
        record.facts.get("assessment_mode") != "DRAFT_REVIEW"
        or criterion.get("pham_vi_kiem_tra") != "CONTRACT_TEXT"
    ):
        return
    _, conditions, issues = load_decision_rule(criterion["tieu_chi_id"], "SATISFIED", knowledge)
    numeric = conditions.get("numeric_rule") or {}
    if issues or "deposit_lte_ratio" not in numeric:
        return
    price_entry = sources.get("gia_ban")
    if not price_entry:
        return
    price = price_entry[0]
    if not isinstance(price, dict) or price.get("don_vi") not in {"VND", "USD", "EUR"}:
        return
    try:
        number(price.get("so_tien"), "sale price", positive=True)
    except NumericInputError:
        return
    reference = "BACKEND_STATED_CONTRACT_PRICE_V1:" + record.facts["contract_source_sha256"]
    record.facts.update(
        numeric_target="DEPOSIT_PRICE",
        numeric_target_reviewed=True,
        numeric_target_review_reference=reference,
        sale_price_stated_in_agreement=True,
        numeric_binding_authority="BACKEND_SOURCE_CHECK_DRAFT_ONLY",
    )


def penalty_special_law_binding(record, criterion, requirement, profile, knowledge, exceptions):
    """Resolve the registered Article 418 effect for a consumer apartment draft.

    The related 2014 real-estate law expressly keeps agreed penalties/compensation
    in Article 16(2). This does not apply a commercial-law 8% cap or attest payment.
    Other regimes keep the exception unresolved instead of borrowing this branch.
    """
    if (
        record.facts.get("assessment_mode") != "DRAFT_REVIEW"
        or criterion["tieu_chi_id"] != "TC_PV_DS418_02"
        or len(exceptions) != 1
    ):
        return False
    item = exceptions[0]
    if (
        item.get("ngoai_le_id") != "EX_DS418_SPECIAL"
        or item.get("tac_dong") != "RESOLVE_SPECIAL_LAW"
    ):
        return False
    p = profile.profile
    if not (
        p.ben_ban_la_chu_dau_tu is True
        and p.ben_mua_la_ca_nhan is True
        and p.muc_dich_giao_dich == "TIEU_DUNG_KHONG_THUONG_MAI"
        and p.doi_tuong == "NHA_O"
        and requirement.confirmed
    ):
        return False
    article = knowledge.articles.get("ART_VBPL010_16", {})
    law = knowledge.documents.get(article.get("van_ban_id"), {})
    day = requirement.moc_ap_dung
    if not (
        law.get("so_hieu") == "66/2014/QH13"
        and article.get("trang_thai_xac_minh") in {"HUMAN_VERIFIED", "VERIFIED", "SOURCE_CHECKED"}
        and law.get("hieu_luc_tu")
        and day
        and date.fromisoformat(str(law["hieu_luc_tu"])[:10]) <= day
        and (not law.get("hieu_luc_den") or day < date.fromisoformat(str(law["hieu_luc_den"])[:10]))
    ):
        return False
    text = fold(article.get("noi_dung_nguon") or article.get("noi_dung") or "")
    if not all(word in text for word in ("phat", "boi thuong", "cac ben thoa thuan")):
        return False
    record.facts.update(
        {
            "legal.article_418_applies": True,
            "legal.related_law_has_penalty_rule": True,
            "legal.related_law_source_ids": "ART_VBPL010_16",
            "exception_effect": "RESOLVE_SPECIAL_LAW_AGREED_PENALTY",
            "exception_binding_reference": "CC418_RE2014_16_CONSUMER_DRAFT_V1:" + knowledge.sha256,
        }
    )
    return True
