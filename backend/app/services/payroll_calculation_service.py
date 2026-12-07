"""
app/services/payroll_calculation_service.py

Read-Only Payroll & Settlement Calculation Service (Phase 1 & Phase 2).
Provides preview calculations for arbitrary, inclusive date ranges
without mutating database state, wallet balances, or treasury ledgers.
Automatically excludes items locked by approved/paid settlements and
safely surfaces carried balances from unabsorbed prior settlements.

Includes Hassan Ragab Barber Compensation Calculation Layer:
- Fixed Daily Wage per distinct closed operational attendance date
- Tiered Daily Production Commission (0% < 1200, 5% 1200..<1700, 10% >= 1700)
- Non-cumulative Monthly Production Bonus (0 < 50k, 1000 50k..<60k, 1500 60k..<70k, 2000 >= 70k)
- Deterministic, auditable discount allocation on net service revenue
- Open BusinessDay exclusion from finalizable earnings
- Missing attendance warning on PAID-invoice days
- Cash-paid OVERTIME double-counting prevention
"""

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import calendar
import re
from typing import Dict, List, Optional, Any, Set, Tuple
from sqlalchemy import or_, and_, func

from app.extensions import db
from app.models.employee import Employee, EmployeeType
from app.models.invoice import Invoice, InvoiceItem, InvoiceStatus
from app.models.employee_financial_action import EmployeeFinancialAction, EmployeeActionType
from app.models.employee_overtime import EmployeeOvertime
from app.models.attendance import Attendance, AttendanceStatus
from app.models.business_day import BusinessDay, BusinessDayStatus
from app.models.promo_code import PromoRedemption
from app.services.financial_service import cairo_day_window
from app.utils.date_utils import CAIRO_TZ, to_iso_string


TWOPLACES = Decimal("0.01")
ZERO = Decimal("0.00")
HUNDRED = Decimal("100.00")

# Hassan Ragab Daily Production Commission Thresholds
DAILY_TIER_1_THRESHOLD = Decimal("1200.00")
DAILY_TIER_2_THRESHOLD = Decimal("1700.00")
DAILY_TIER_1_RATE = Decimal("5.00")    # 5% of FULL daily production
DAILY_TIER_2_RATE = Decimal("10.00")   # 10% of FULL daily production

# Hassan Ragab Monthly Production Bonus Thresholds (Non-cumulative)
MONTHLY_BONUS_TIERS: List[Tuple[Decimal, Decimal, str]] = [
    (Decimal("70000.00"), Decimal("2000.00"), "TIER_3_70K"),
    (Decimal("60000.00"), Decimal("1500.00"), "TIER_2_60K"),
    (Decimal("50000.00"), Decimal("1000.00"), "TIER_1_50K"),
]


def _d(value: Any) -> Decimal:
    """Safely convert any numeric input to a 2-decimal-place Decimal using ROUND_HALF_UP."""
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value.quantize(TWOPLACES, rounding=ROUND_HALF_UP)
    return Decimal(str(value)).quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def _raw_d(value: Any) -> Decimal:
    """Safely convert any numeric input to Decimal without premature rounding."""
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _f(value: Decimal) -> float:
    """Convert quantized Decimal to float for JSON contract compatibility."""
    return float(_d(value))


def _date_to_source_id(d: date) -> int:
    """Encode a calendar date as a deterministic integer YYYYMMDD for SettlementAllocatedItem.source_item_id."""
    return d.year * 10000 + d.month * 100 + d.day


def _month_to_source_id(year: int, month: int) -> int:
    """Encode a calendar month as a deterministic integer YYYYMM for SettlementAllocatedItem.source_item_id."""
    return year * 100 + month


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _resolve_invoice_operational_date(invoice: Invoice) -> Tuple[date, bool]:
    """
    Determines the operational BusinessDay date in Cairo for an invoice,
    and whether its bound BusinessDay is currently OPEN.
    """
    if invoice.business_day_id and invoice.business_day:
        bday = invoice.business_day
        is_open = (bday.status == BusinessDayStatus.OPEN)
        if bday.opened_at:
            op_date = _ensure_utc(bday.opened_at).astimezone(CAIRO_TZ).date()
            return op_date, is_open
    if invoice.paid_at:
        return _ensure_utc(invoice.paid_at).astimezone(CAIRO_TZ).date(), False
    if invoice.invoice_date:
        return invoice.invoice_date, False
    if invoice.created_at:
        return _ensure_utc(invoice.created_at).astimezone(CAIRO_TZ).date(), False
    return date.today(), False


def _resolve_attendance_operational_date(att: Attendance) -> Tuple[date, bool]:
    """
    Determines the operational BusinessDay date in Cairo for an attendance row,
    and whether its bound BusinessDay is currently OPEN.
    """
    if att.business_day_id and att.business_day:
        bday = att.business_day
        is_open = (bday.status == BusinessDayStatus.OPEN)
        if bday.opened_at:
            op_date = _ensure_utc(bday.opened_at).astimezone(CAIRO_TZ).date()
            return op_date, is_open
        return att.date, is_open
    return att.date, False


def allocate_invoice_net_item_revenues(
    invoice: Invoice,
    promo_redemption: Optional[PromoRedemption] = None
) -> Dict[int, Dict[str, Decimal]]:
    """
    Deterministically and auditably allocates actual invoice discount across
    eligible invoice items without modifying stored invoices or payment data.

    Rules:
    - Each item's gross_line_total = Decimal(str(item.service_price)) * Decimal(int(item.quantity or 1)).
    - If invoice.is_fully_discounted or net invoice revenue <= 0: all items get 0.00 net revenue.
    - If discount_amount <= 0: each item's net_line_total == gross_line_total.
    - If a PromoRedemption snapshot exists with item-level eligibility, the discount is allocated
      proportionally across eligible items only (or all positive items if snapshot has no matches).
    - Otherwise (manual discount), the discount is allocated proportionally across all positive-gross items
      on the invoice.
    - Penny remainder from rounding is absorbed by the last eligible item (ordered by item.id asc)
      so sum(allocated_discount) == actual_discount and sum(net_line_total) == invoice_net_total.
    - Booking deposits do NOT reduce eligible production (deposit is a payment method, not a discount).
    """
    items = sorted(invoice.invoice_items or [], key=lambda x: (x.id is None, x.id or 0))
    if not items:
        return {}

    item_gross: Dict[int, Decimal] = {}
    total_gross = ZERO
    for it in items:
        qty = int(it.quantity or 1)
        g = _d(_raw_d(it.service_price) * Decimal(qty))
        item_gross[it.id] = g
        total_gross += g

    discount = _d(invoice.discount_amount or 0)
    if discount > total_gross:
        discount = total_gross

    if invoice.is_fully_discounted or total_gross <= ZERO or (total_gross - discount) <= ZERO:
        return {
            it.id: {
                "gross_amount": item_gross[it.id],
                "discount_allocated": item_gross[it.id],
                "net_amount": ZERO,
            }
            for it in items
        }

    if discount <= ZERO:
        return {
            it.id: {
                "gross_amount": item_gross[it.id],
                "discount_allocated": ZERO,
                "net_amount": item_gross[it.id],
            }
            for it in items
        }

    # Determine which items are eligible to bear the discount
    eligible_item_ids: Set[int] = set()
    if promo_redemption and isinstance(promo_redemption.eligibility_snapshot, dict):
        snap_items = promo_redemption.eligibility_snapshot.get("items") or []
        for si in snap_items:
            if si.get("is_eligible") and si.get("invoice_item_id") in item_gross:
                if item_gross[si["invoice_item_id"]] > ZERO:
                    eligible_item_ids.add(int(si["invoice_item_id"]))

    if not eligible_item_ids:
        eligible_item_ids = {it.id for it in items if item_gross[it.id] > ZERO}

    eligible_Pool = sum((item_gross[iid] for iid in eligible_item_ids), ZERO)
    if eligible_Pool <= ZERO:
        return {
            it.id: {
                "gross_amount": item_gross[it.id],
                "discount_allocated": ZERO,
                "net_amount": item_gross[it.id],
            }
            for it in items
        }

    effective_discount = min(discount, eligible_Pool)
    ordered_eligible = [it.id for it in items if it.id in eligible_item_ids]

    allocated_discounts: Dict[int, Decimal] = {}
    running_discount = ZERO
    for idx, iid in enumerate(ordered_eligible):
        if idx == len(ordered_eligible) - 1:
            alloc = effective_discount - running_discount
        else:
            raw_share = (effective_discount * item_gross[iid]) / eligible_Pool
            alloc = _d(raw_share)
            if running_discount + alloc > effective_discount:
                alloc = effective_discount - running_discount
        allocated_discounts[iid] = alloc
        running_discount += alloc

    result: Dict[int, Dict[str, Decimal]] = {}
    for it in items:
        g = item_gross[it.id]
        d_alloc = allocated_discounts.get(it.id, ZERO)
        net = max(ZERO, g - d_alloc)
        result[it.id] = {
            "gross_amount": g,
            "discount_allocated": d_alloc,
            "net_amount": net,
        }
    return result


def calculate_daily_production_commission(daily_production: Decimal) -> Tuple[Decimal, Decimal, str]:
    """
    Calculates Hassan Ragab daily production commission from full eligible daily production:
    - Below 1,200 EGP -> 0%
    - 1,200 to below 1,700 EGP -> 5% of FULL daily production
    - 1,700 EGP or more -> 10% of FULL daily production

    Returns: (commission_amount, commission_rate_percent, tier_label)
    """
    prod = _d(daily_production)
    if prod < DAILY_TIER_1_THRESHOLD:
        return ZERO, ZERO, "BELOW_1200_0PCT"
    if prod < DAILY_TIER_2_THRESHOLD:
        comm = _d((prod * DAILY_TIER_1_RATE) / HUNDRED)
        return comm, DAILY_TIER_1_RATE, "TIER_1200_5PCT"
    comm = _d((prod * DAILY_TIER_2_RATE) / HUNDRED)
    return comm, DAILY_TIER_2_RATE, "TIER_1700_10PCT"


def evaluate_monthly_production_bonus(monthly_production: Decimal) -> Dict[str, Any]:
    """
    Evaluates Hassan Ragab non-cumulative monthly production bonus:
    - Below 50,000 -> 0 EGP
    - 50,000 to below 60,000 -> 1,000 EGP
    - 60,000 to below 70,000 -> 1,500 EGP
    - 70,000 or above -> 2,000 EGP
    """
    prod = _d(monthly_production)
    if prod >= Decimal("70000.00"):
        return {
            "bonus_amount": Decimal("2000.00"),
            "current_tier": "TIER_3_70K",
            "current_tier_min": Decimal("70000.00"),
            "next_tier": None,
            "next_tier_threshold": None,
            "remaining_to_next_tier": ZERO,
        }
    if prod >= Decimal("60000.00"):
        return {
            "bonus_amount": Decimal("1500.00"),
            "current_tier": "TIER_2_60K",
            "current_tier_min": Decimal("60000.00"),
            "next_tier": "TIER_3_70K",
            "next_tier_threshold": Decimal("70000.00"),
            "remaining_to_next_tier": _d(Decimal("70000.00") - prod),
        }
    if prod >= Decimal("50000.00"):
        return {
            "bonus_amount": Decimal("1000.00"),
            "current_tier": "TIER_1_50K",
            "current_tier_min": Decimal("50000.00"),
            "next_tier": "TIER_2_60K",
            "next_tier_threshold": Decimal("60000.00"),
            "remaining_to_next_tier": _d(Decimal("60000.00") - prod),
        }
    return {
        "bonus_amount": ZERO,
        "current_tier": "BELOW_50K",
        "current_tier_min": ZERO,
        "next_tier": "TIER_1_50K",
        "next_tier_threshold": Decimal("50000.00"),
        "remaining_to_next_tier": _d(Decimal("50000.00") - prod),
    }


def _query_barber_invoices_for_operational_window(
    barber_id: int,
    op_date_from: date,
    op_date_to: date,
) -> List[Invoice]:
    """
    Queries all PAID, non-fully-discounted invoices containing at least one SERVICE_ITEM
    for `barber_id` whose operational BusinessDay date in Cairo falls within
    [op_date_from, op_date_to].
    Uses a padded UTC query window (+-3 days) around [op_date_from, op_date_to] to capture
    business days that stay open across midnight, then filters accurately in Python by
    resolved operational date.
    """
    padded_start, padded_end = cairo_day_window(
        op_date_from - timedelta(days=3),
        op_date_to + timedelta(days=3),
    )

    candidate_invoice_ids = (
        db.session.query(Invoice.id)
        .join(InvoiceItem, InvoiceItem.invoice_id == Invoice.id)
        .outerjoin(BusinessDay, BusinessDay.id == Invoice.business_day_id)
        .filter(
            Invoice.status == InvoiceStatus.PAID,
            Invoice.is_fully_discounted.is_(False),
            InvoiceItem.item_type == "SERVICE_ITEM",
            InvoiceItem.barber_id == barber_id,
            or_(
                and_(
                    func.coalesce(Invoice.paid_at, Invoice.created_at) >= padded_start,
                    func.coalesce(Invoice.paid_at, Invoice.created_at) <= padded_end,
                ),
                and_(
                    BusinessDay.opened_at.isnot(None),
                    BusinessDay.opened_at >= padded_start,
                    BusinessDay.opened_at <= padded_end,
                ),
            ),
        )
        .distinct()
        .all()
    )
    inv_ids = [row[0] for row in candidate_invoice_ids]
    if not inv_ids:
        return []

    invoices = (
        Invoice.query
        .filter(Invoice.id.in_(inv_ids))
        .order_by(Invoice.created_at.asc(), Invoice.id.asc())
        .all()
    )

    matching: List[Invoice] = []
    for inv in invoices:
        op_date, _ = _resolve_invoice_operational_date(inv)
        if op_date_from <= op_date <= op_date_to:
            matching.append(inv)
    return matching


# Mini writes the two representations in one transaction. Allow for a
# timestamp crossing midnight without treating a whole day as the same event.
OVERTIME_PAIR_INTERVAL = timedelta(minutes=2)


def _reconcile_overtime(
    employee_id: int, date_from: date, date_to: date, locked_keys: Set[Tuple[str, int]]
) -> Tuple[List[Dict[str, Any]], List[str], int]:
    # Reconcile across the employee's overtime history before applying either
    # date window or source locks, so both representations are still visible.
    actions = (
        EmployeeFinancialAction.query.filter_by(employee_id=employee_id, action_type=EmployeeActionType.OVERTIME)
        .order_by(EmployeeFinancialAction.created_at, EmployeeFinancialAction.id)
        .all()
    )
    records = EmployeeOvertime.query.filter_by(employee_id=employee_id).order_by(
        EmployeeOvertime.date, EmployeeOvertime.id
    ).all()
    action_dates = {
        action.id: _ensure_utc(action.created_at).astimezone(CAIRO_TZ).date() for action in actions
    }
    action_details = {}
    for action in actions:
        notes = (action.notes or "").strip()
        mini_prefix = re.match(r"^\[[^\]]+\](?:\s*-\s*|$)", notes)
        description = notes[mini_prefix.end():] if mini_prefix else notes
        action_details[action.id] = (" ".join(description.split()).casefold(), bool(mini_prefix))

    strong_by_record = defaultdict(list)
    strong_by_action = defaultdict(list)
    possible_pairs = []
    for record in records:
        reason = " ".join((record.reason or "").split()).casefold()
        record_time = _ensure_utc(record.created_at)
        record_creation_date = record_time.astimezone(CAIRO_TZ).date()
        record_amount = _d(record.amount)
        for action in actions:
            description, has_mini_prefix = action_details[action.id]
            close = abs(record_time - _ensure_utc(action.created_at)) <= OVERTIME_PAIR_INTERVAL
            same_amount = record_amount == _d(action.amount)
            # Mini stores the cashier's remark verbatim in the overtime row
            # and prefixes it with the employee name in the financial action.
            same_remark = bool(description and description != "أوفر تايم" and description == reason)
            mini_default = (
                action.is_cash_event and has_mini_prefix and description in ("", "أوفر تايم") and reason == "أوفر تايم"
            )
            if close and same_amount and (same_remark or mini_default):
                strong_by_record[record.id].append(action.id)
                strong_by_action[action.id].append(record.id)
                possible_pairs.append((record, action))
                continue

            action_date = action_dates[action.id]
            nearby_date = (
                abs((record.date - action_date).days) <= 1
                or abs((record_creation_date - action_date).days) <= 1
            )
            distinct_remarks = description and reason and description != reason and reason != "أوفر تايم"
            if (close and (same_amount or same_remark or mini_default)) or (
                nearby_date and (same_remark or (same_amount and not distinct_remarks))
            ):
                possible_pairs.append((record, action))

    paired_actions = {
        record_id: ids[0] for record_id, ids in strong_by_record.items()
        if len(ids) == 1 and len(strong_by_action[ids[0]]) == 1
    }
    paired_records = {action_id: record_id for record_id, action_id in paired_actions.items()}
    records_by_id = {record.id: record for record in records}

    held_records, held_actions = set(), set()
    issues = []
    for record, action in possible_pairs:
        if record.id in paired_actions or action.id in paired_records:
            continue
        held_records.add(record.id)
        held_actions.add(action.id)
        if date_from <= record.date <= date_to or date_from <= action_dates[action.id] <= date_to:
            issues.append(f"EMPLOYEE_OVERTIME:{record.id} / FINANCIAL_ACTION:{action.id}")

    items = []
    already_settled = 0
    for action in actions:
        paired = records_by_id.get(paired_records.get(action.id))
        in_period = date_from <= action_dates[action.id] <= date_to or (
            paired is not None and date_from <= paired.date <= date_to
        )
        if not in_period or action.id in held_actions or action.is_cash_event:
            continue
        if ("OVERTIME", action.id) in locked_keys or (
            paired is not None and ("EMPLOYEE_OVERTIME", paired.id) in locked_keys
        ):
            already_settled += 1
            continue
        items.append({
            "source_id": f"FINANCIAL_ACTION:{action.id}:OVERTIME",
            "amount": _f(_d(action.amount)),
            "reason": action.notes or "أوفر تايم غير منصرف",
            "date": to_iso_string(action.created_at),
            "origin": "FINANCIAL_ACTION",
        })

    for record in records:
        if not date_from <= record.date <= date_to or record.id in paired_actions or record.id in held_records:
            continue
        if ("EMPLOYEE_OVERTIME", record.id) in locked_keys:
            already_settled += 1
            continue
        items.append({
            "source_id": f"EMPLOYEE_OVERTIME:{record.id}",
            "amount": _f(_d(record.amount)),
            "reason": record.reason or "أوفر تايم",
            "date": record.date.isoformat(),
            "origin": "EMPLOYEE_OVERTIME",
        })
    return items, issues, already_settled


def calculate_employee_payroll_preview(
    employee: Employee,
    date_from: date,
    date_to: date
) -> Dict[str, Any]:
    """
    Computes an exact, item-level payroll preview for an employee
    across ANY arbitrary inclusive date range (date_from to date_to).

    For BARBER employees, implements the Hassan Ragab Barber Compensation Calculation Layer:
    - Fixed Daily Wage per distinct closed operational attendance date
    - Tiered Daily Production Commission (0% < 1200, 5% 1200..<1700, 10% >= 1700)
    - Non-cumulative Monthly Production Bonus (payable only after full calendar month
      and all relevant operational days are completed)
    - Legacy per-service barber commissions are NEVER added to barber payroll.
    - Assistant and Product Sales commissions remain intact.

    For non-BARBER employees, preserves existing payroll preview behavior.
    Consistent Decimal + ROUND_HALF_UP arithmetic and cash-paid OVERTIME protection
    apply across all employees.
    """
    if date_from > date_to:
        raise ValueError("date_from must be earlier than or equal to date_to")

    is_barber_role = (employee.employee_type == EmployeeType.BARBER)
    start_utc, end_utc = cairo_day_window(date_from, date_to)

    # -------------------------------------------------------------------------
    # 0. QUERY LOCKED ALLOCATED ITEMS (To support overlapping ranges safely)
    # -------------------------------------------------------------------------
    from app.models.payroll_settlement import (
        PayrollSettlement,
        SettlementAllocatedItem,
        SettlementStatus,
    )
    locked_allocated_keys: Set[Tuple[str, int]] = set()
    locked_query = (
        db.session.query(SettlementAllocatedItem.item_type, SettlementAllocatedItem.source_item_id)
        .join(PayrollSettlement, PayrollSettlement.id == SettlementAllocatedItem.settlement_id)
        .filter(
            PayrollSettlement.employee_id == employee.id,
            PayrollSettlement.status.in_([
                SettlementStatus.APPROVED,
                SettlementStatus.PARTIALLY_PAID,
                SettlementStatus.PAID,
            ])
        )
    )
    for row in locked_query.all():
        locked_allocated_keys.add((str(row[0]), int(row[1])))

    # -------------------------------------------------------------------------
    # 0B. DERIVE PRIOR UNABSORBED CARRIED BALANCES (Debt or Unpaid Salary)
    # -------------------------------------------------------------------------
    carried_balance_dec = ZERO
    absorbed_settlement_id: Optional[int] = None
    unabsorbed_priors: List[Any] = []
    prior_settlements = (
        PayrollSettlement.query.filter(
            PayrollSettlement.employee_id == employee.id,
            PayrollSettlement.status.in_([
                SettlementStatus.APPROVED,
                SettlementStatus.PARTIALLY_PAID,
            ]),
            PayrollSettlement.remaining_balance != 0,
            PayrollSettlement.date_to <= date_to,
        )
        .order_by(PayrollSettlement.date_to.asc(), PayrollSettlement.id.asc())
        .all()
    )
    for prior in prior_settlements:
        if ("CARRIED_SETTLEMENT_BALANCE", prior.id) in locked_allocated_keys:
            continue
        if prior.absorbed_by is not None:
            continue
        unabsorbed_priors.append(prior)

    if unabsorbed_priors:
        carried_balance_dec = sum((_d(p.remaining_balance) for p in unabsorbed_priors), ZERO)
        absorbed_settlement_id = unabsorbed_priors[-1].id

    carried_balance_applied = _f(carried_balance_dec)

    # -------------------------------------------------------------------------
    # 1. COMMISSIONS & BARBER SMART COMPENSATION
    # -------------------------------------------------------------------------
    commission_items: List[Dict[str, Any]] = []
    total_barber_commission_dec = ZERO
    total_assistant_commission_dec = ZERO
    total_product_commission_dec = ZERO
    branch_attribution: Dict[str, Dict[str, Any]] = {}
    already_settled_items_count = 0

    def _ensure_branch_attr(branch_id: Optional[int], branch_name: str) -> None:
        if branch_name not in branch_attribution:
            branch_attribution[branch_name] = {
                "branch_id": branch_id,
                "branch_name": branch_name,
                "operations_count": 0,
                "service_commissions": 0.0,
                "product_commissions": 0.0,
                "total_commissions": 0.0,
            }

    # Query assistant & product items (and non-barber service items) within Cairo window
    eligible_items_query = (
        db.session.query(InvoiceItem, Invoice)
        .join(Invoice, Invoice.id == InvoiceItem.invoice_id)
        .filter(
            Invoice.status == InvoiceStatus.PAID,
            Invoice.is_fully_discounted.is_(False),
            func.coalesce(Invoice.paid_at, Invoice.created_at) >= start_utc,
            func.coalesce(Invoice.paid_at, Invoice.created_at) <= end_utc,
            or_(
                InvoiceItem.barber_id == employee.id,
                InvoiceItem.assistant_id == employee.id,
                InvoiceItem.assigned_employee_id == employee.id,
            )
        )
        .order_by(Invoice.created_at.asc(), InvoiceItem.id.asc())
    )
    eligible_records = eligible_items_query.all()

    for item, invoice in eligible_records:
        branch_name = invoice.branch.name if invoice.branch else "Unknown"
        branch_id = invoice.branch_id
        _ensure_branch_attr(branch_id, branch_name)

        # A. Legacy Barber Service Commission — ONLY for non-BARBER roles (never added to BARBER payroll)
        if not is_barber_role and item.item_type == "SERVICE_ITEM" and item.barber_id == employee.id:
            if ("INVOICE_ITEM_BARBER", item.id) in locked_allocated_keys:
                already_settled_items_count += 1
            else:
                pct = _d(item.barber_commission_percent or 0)
                price = _d(_raw_d(item.service_price) * Decimal(int(item.quantity or 1)))
                share = _d((price * pct) / HUNDRED)
                if share > ZERO:
                    service_title = item.service.name if item.service else f"Service #{item.service_id}"
                    commission_items.append({
                        "source_id": f"INVOICE_ITEM:{item.id}:BARBER",
                        "item_id": item.id,
                        "invoice_id": invoice.id,
                        "invoice_number": invoice.invoice_number,
                        "earning_role": "BARBER",
                        "item_type": "SERVICE_ITEM",
                        "title": service_title,
                        "gross_price": _f(price),
                        "commission_percent": _f(pct),
                        "commission_amount": _f(share),
                        "branch_id": branch_id,
                        "branch_name": branch_name,
                        "date": to_iso_string(invoice.paid_at or invoice.created_at),
                    })
                    total_barber_commission_dec += share
                    branch_attribution[branch_name]["operations_count"] += 1
                    branch_attribution[branch_name]["service_commissions"] = _f(
                        _d(branch_attribution[branch_name]["service_commissions"]) + share
                    )
                    branch_attribution[branch_name]["total_commissions"] = _f(
                        _d(branch_attribution[branch_name]["total_commissions"]) + share
                    )

        # B. Assistant Service Commission (preserved for all roles)
        if item.item_type == "SERVICE_ITEM" and item.assistant_id == employee.id:
            if ("INVOICE_ITEM_ASSISTANT", item.id) in locked_allocated_keys:
                already_settled_items_count += 1
            else:
                pct = _d(item.assistant_commission_percent or 0)
                price = _d(_raw_d(item.service_price) * Decimal(int(item.quantity or 1)))
                share = _d((price * pct) / HUNDRED)
                if share > ZERO:
                    service_title = item.service.name if item.service else f"Service #{item.service_id}"
                    commission_items.append({
                        "source_id": f"INVOICE_ITEM:{item.id}:ASSISTANT",
                        "item_id": item.id,
                        "invoice_id": invoice.id,
                        "invoice_number": invoice.invoice_number,
                        "earning_role": "ASSISTANT",
                        "item_type": "SERVICE_ITEM",
                        "title": f"{service_title} (مساعد)",
                        "gross_price": _f(price),
                        "commission_percent": _f(pct),
                        "commission_amount": _f(share),
                        "branch_id": branch_id,
                        "branch_name": branch_name,
                        "date": to_iso_string(invoice.paid_at or invoice.created_at),
                    })
                    total_assistant_commission_dec += share
                    branch_attribution[branch_name]["operations_count"] += 1
                    branch_attribution[branch_name]["service_commissions"] = _f(
                        _d(branch_attribution[branch_name]["service_commissions"]) + share
                    )
                    branch_attribution[branch_name]["total_commissions"] = _f(
                        _d(branch_attribution[branch_name]["total_commissions"]) + share
                    )

        # C. Product Sales Commission (excluded from barber production thresholds, preserved separately)
        if item.item_type == "PRODUCT_ITEM" and item.assigned_employee_id == employee.id:
            if ("INVOICE_ITEM_PRODUCT", item.id) in locked_allocated_keys:
                already_settled_items_count += 1
            else:
                share = _d(item.sales_commission_amount or 0)
                pct = _d(item.sales_commission_percent or 0)
                price = _d(_raw_d(item.service_price) * Decimal(int(item.quantity or 1)))
                if share > ZERO:
                    product_title = item.product.name if item.product else f"Product #{item.product_id}"
                    commission_items.append({
                        "source_id": f"INVOICE_ITEM:{item.id}:PRODUCT_SALES",
                        "item_id": item.id,
                        "invoice_id": invoice.id,
                        "invoice_number": invoice.invoice_number,
                        "earning_role": "PRODUCT_SALES",
                        "item_type": "PRODUCT_ITEM",
                        "title": product_title,
                        "gross_price": _f(price),
                        "commission_percent": _f(pct),
                        "commission_amount": _f(share),
                        "branch_id": branch_id,
                        "branch_name": branch_name,
                        "date": to_iso_string(invoice.paid_at or invoice.created_at),
                    })
                    total_product_commission_dec += share
                    branch_attribution[branch_name]["operations_count"] += 1
                    branch_attribution[branch_name]["product_commissions"] = _f(
                        _d(branch_attribution[branch_name]["product_commissions"]) + share
                    )
                    branch_attribution[branch_name]["total_commissions"] = _f(
                        _d(branch_attribution[branch_name]["total_commissions"]) + share
                    )

    # -------------------------------------------------------------------------
    # 1B. HASSAN RAGAB BARBER COMPENSATION LAYER (BARBER ROLE ONLY)
    # -------------------------------------------------------------------------
    configured_daily_wage_dec = _d(getattr(employee, "daily_wage", None) or 0)
    daily_wage_items: List[Dict[str, Any]] = []
    daily_breakdown: List[Dict[str, Any]] = []
    missing_attendance_days: List[str] = []
    open_business_days_excluded: List[str] = []
    total_daily_wages_dec = ZERO
    total_daily_production_commission_dec = ZERO
    total_eligible_period_production_dec = ZERO
    monthly_bonus_payable_dec = ZERO
    monthly_bonus_info: Dict[str, Any] = {}
    monthly_bonus_items: List[Dict[str, Any]] = []
    recommended_unsettled_window: Optional[Dict[str, Any]] = None

    if is_barber_role:
        # 1. Gather all OPEN BusinessDays across branches so any date with an open day
        #    where the barber worked or had invoices is excluded from finalizable earnings.
        open_bdays = BusinessDay.query.filter_by(status=BusinessDayStatus.OPEN).all()
        open_bday_ids: Set[int] = {b.id for b in open_bdays}
        open_branch_dates: Set[Tuple[int, date]] = set()
        for b in open_bdays:
            if b.opened_at:
                b_date = _ensure_utc(b.opened_at).astimezone(CAIRO_TZ).date()
                open_branch_dates.add((b.branch_id, b_date))

        # 2. Query Barber PAID Service Invoices in operational window [date_from, date_to]
        barber_invoices = _query_barber_invoices_for_operational_window(
            employee.id, date_from, date_to
        )
        invoice_ids = [inv.id for inv in barber_invoices]
        promo_map: Dict[int, PromoRedemption] = {}
        if invoice_ids:
            redemptions = PromoRedemption.query.filter(PromoRedemption.invoice_id.in_(invoice_ids)).all()
            promo_map = {r.invoice_id: r for r in redemptions}

        # Group barber service items by operational date
        prod_by_date: Dict[date, Decimal] = defaultdict(lambda: ZERO)
        gross_by_date: Dict[date, Decimal] = defaultdict(lambda: ZERO)
        discount_by_date: Dict[date, Decimal] = defaultdict(lambda: ZERO)
        items_by_date: Dict[date, List[Tuple[InvoiceItem, Invoice, Dict[str, Decimal]]]] = defaultdict(list)
        open_dates_set: Set[date] = set()
        invoice_dates_set: Set[date] = set()

        for inv in barber_invoices:
            op_date, inv_is_open = _resolve_invoice_operational_date(inv)
            if (inv.branch_id, op_date) in open_branch_dates:
                inv_is_open = True

            allocations = allocate_invoice_net_item_revenues(inv, promo_map.get(inv.id))
            for it in sorted(inv.invoice_items or [], key=lambda x: (x.id is None, x.id or 0)):
                if it.item_type != "SERVICE_ITEM" or it.barber_id != employee.id:
                    continue
                item_alloc = allocations.get(it.id)
                if not item_alloc or item_alloc["net_amount"] <= ZERO:
                    continue

                invoice_dates_set.add(op_date)
                if inv_is_open:
                    open_dates_set.add(op_date)

                prod_by_date[op_date] += item_alloc["net_amount"]
                gross_by_date[op_date] += item_alloc["gross_amount"]
                discount_by_date[op_date] += item_alloc["discount_allocated"]
                items_by_date[op_date].append((it, inv, item_alloc))

        # 3. Query Barber Attendance rows in operational window [date_from, date_to]
        padded_att_start = date_from - timedelta(days=2)
        padded_att_end = date_to + timedelta(days=2)
        raw_attendances = (
            Attendance.query
            .outerjoin(BusinessDay, BusinessDay.id == Attendance.business_day_id)
            .filter(
                Attendance.employee_id == employee.id,
                Attendance.status.in_([AttendanceStatus.PRESENT, AttendanceStatus.LEFT]),
                Attendance.date >= padded_att_start,
                Attendance.date <= padded_att_end,
            )
            .order_by(Attendance.check_in_time.asc(), Attendance.id.asc())
            .all()
        )

        attendance_by_date: Dict[date, List[Attendance]] = defaultdict(list)
        for att in raw_attendances:
            att_op_date, att_is_open = _resolve_attendance_operational_date(att)
            if not (date_from <= att_op_date <= date_to):
                continue
            if (att.branch_id, att_op_date) in open_branch_dates:
                att_is_open = True
            if att_is_open:
                open_dates_set.add(att_op_date)
            attendance_by_date[att_op_date].append(att)

        # Also check if employee's home branch has an open business day within [date_from, date_to]
        for b_branch_id, b_date in open_branch_dates:
            if b_branch_id == employee.branch_id and (date_from <= b_date <= date_to):
                if b_date in attendance_by_date or b_date in invoice_dates_set:
                    open_dates_set.add(b_date)

        open_business_days_excluded = sorted(d.isoformat() for d in open_dates_set)

        # 4. Evaluate day-by-day earnings (Daily Wage + Daily Production Commission)
        all_active_dates = sorted(set(attendance_by_date.keys()) | invoice_dates_set)

        for op_date in all_active_dates:
            is_day_open = op_date in open_dates_set
            has_attendance = len(attendance_by_date.get(op_date, [])) > 0
            has_paid_invoices = op_date in invoice_dates_set
            day_prod = _d(prod_by_date.get(op_date, ZERO))
            day_gross = _d(gross_by_date.get(op_date, ZERO))
            day_disc = _d(discount_by_date.get(op_date, ZERO))
            day_items = items_by_date.get(op_date, [])

            if has_paid_invoices and not has_attendance:
                missing_attendance_days.append(op_date.isoformat())

            # Daily wage eligibility:
            # - Distinct operational attendance date (multiple check-ins / branch transfers = 1 daily wage)
            # - Must have attendance (missing attendance days do NOT silently earn daily wage)
            # - Operational day must NOT be OPEN
            # - Must not already be locked in an approved/paid settlement
            date_source_int = _date_to_source_id(op_date)
            wage_locked = ("BARBER_DAILY_WAGE", date_source_int) in locked_allocated_keys

            day_wage_earned = ZERO
            wage_status = "NOT_ELIGIBLE"
            if has_attendance:
                if is_day_open:
                    wage_status = "EXCLUDED_OPEN_BUSINESS_DAY"
                elif wage_locked:
                    wage_status = "ALREADY_SETTLED"
                    already_settled_items_count += 1
                else:
                    day_wage_earned = configured_daily_wage_dec
                    wage_status = "ELIGIBLE"
                    if day_wage_earned > ZERO:
                        total_daily_wages_dec += day_wage_earned
                        first_att = attendance_by_date[op_date][0]
                        att_branch_name = first_att.branch.name if first_att.branch else (employee.branch.name if employee.branch else "Unknown")
                        daily_wage_items.append({
                            "source_id": f"BARBER_DAILY_WAGE:{op_date.isoformat()}",
                            "source_item_id": date_source_int,
                            "item_type": "BARBER_DAILY_WAGE",
                            "operational_date": op_date.isoformat(),
                            "attendance_sessions_count": len(attendance_by_date[op_date]),
                            "branches_visited": sorted({
                                a.branch.name for a in attendance_by_date[op_date] if a.branch
                            }),
                            "branch_id": first_att.branch_id,
                            "branch_name": att_branch_name,
                            "amount": _f(day_wage_earned),
                        })

            # Daily production commission eligibility:
            # - Calculated on FULL eligible daily production across all branches on op_date
            # - Operational day must NOT be OPEN
            # - Individual invoice items already locked in a prior settlement are excluded
            unsettled_day_items: List[Tuple[InvoiceItem, Invoice, Dict[str, Decimal]]] = []
            settled_day_items_count = 0
            for it, inv, item_alloc in day_items:
                if ("INVOICE_ITEM_BARBER", it.id) in locked_allocated_keys:
                    settled_day_items_count += 1
                    already_settled_items_count += 1
                else:
                    unsettled_day_items.append((it, inv, item_alloc))

            unsettled_day_prod = sum((ia["net_amount"] for _, _, ia in unsettled_day_items), ZERO)
            full_day_comm, day_comm_rate, day_tier_label = calculate_daily_production_commission(day_prod)

            day_comm_earned = ZERO
            comm_status = "BELOW_THRESHOLD"
            if is_day_open:
                comm_status = "EXCLUDED_OPEN_BUSINESS_DAY"
            else:
                total_eligible_period_production_dec += unsettled_day_prod
                if not unsettled_day_items and settled_day_items_count > 0:
                    comm_status = "ALREADY_SETTLED"
                elif unsettled_day_prod > ZERO:
                    # Evaluate tier rate on unsettled day production (or full day production if unsettled)
                    day_comm_earned, day_comm_rate, day_tier_label = calculate_daily_production_commission(unsettled_day_prod)
                    comm_status = "ELIGIBLE" if day_comm_earned > ZERO else "BELOW_THRESHOLD"

                    # Allocate day_comm_earned across unsettled_day_items proportionally (with penny reconciliation)
                    # so every SERVICE_ITEM has an exact auditable line item & source lock key (INVOICE_ITEM_BARBER, item.id)
                    running_comm = ZERO
                    for idx, (it, inv, item_alloc) in enumerate(unsettled_day_items):
                        b_name = inv.branch.name if inv.branch else "Unknown"
                        b_id = inv.branch_id
                        _ensure_branch_attr(b_id, b_name)

                        if day_comm_earned <= ZERO:
                            item_comm = ZERO
                        elif idx == len(unsettled_day_items) - 1:
                            item_comm = day_comm_earned - running_comm
                        else:
                            item_comm = _d((day_comm_earned * item_alloc["net_amount"]) / unsettled_day_prod)
                            if running_comm + item_comm > day_comm_earned:
                                item_comm = day_comm_earned - running_comm
                        running_comm += item_comm

                        service_title = it.service.name if it.service else f"Service #{it.service_id}"
                        commission_items.append({
                            "source_id": f"INVOICE_ITEM:{it.id}:BARBER",
                            "item_id": it.id,
                            "invoice_id": inv.id,
                            "invoice_number": inv.invoice_number,
                            "earning_role": "BARBER",
                            "item_type": "SERVICE_ITEM",
                            "title": service_title,
                            "quantity": int(it.quantity or 1),
                            "gross_price": _f(item_alloc["gross_amount"]),
                            "discount_allocated": _f(item_alloc["discount_allocated"]),
                            "net_production_value": _f(item_alloc["net_amount"]),
                            "operational_date": op_date.isoformat(),
                            "daily_production_total": _f(unsettled_day_prod),
                            "daily_tier": day_tier_label,
                            "commission_percent": _f(day_comm_rate),
                            "commission_amount": _f(item_comm),
                            "branch_id": b_id,
                            "branch_name": b_name,
                            "date": to_iso_string(inv.paid_at or inv.created_at),
                        })
                        branch_attribution[b_name]["operations_count"] += 1
                        branch_attribution[b_name]["service_commissions"] = _f(
                            _d(branch_attribution[b_name]["service_commissions"]) + item_comm
                        )
                        branch_attribution[b_name]["total_commissions"] = _f(
                            _d(branch_attribution[b_name]["total_commissions"]) + item_comm
                        )

                    total_daily_production_commission_dec += day_comm_earned

            daily_breakdown.append({
                "operational_date": op_date.isoformat(),
                "is_open_business_day": is_day_open,
                "has_attendance": has_attendance,
                "attendance_sessions_count": len(attendance_by_date.get(op_date, [])),
                "missing_attendance_warning": (has_paid_invoices and not has_attendance),
                "gross_service_production": _f(day_gross),
                "discount_allocated": _f(day_disc),
                "eligible_net_production": _f(day_prod),
                "unsettled_net_production": _f(unsettled_day_prod),
                "daily_wage_status": wage_status,
                "daily_wage_amount": _f(day_wage_earned),
                "daily_commission_status": comm_status,
                "daily_commission_tier": day_tier_label,
                "daily_commission_percent": _f(day_comm_rate),
                "daily_commission_amount": _f(day_comm_earned),
                "total_day_earnings": _f(day_wage_earned + day_comm_earned),
                "invoices": [
                    {
                        "item_id": it.id,
                        "invoice_id": inv.id,
                        "invoice_number": inv.invoice_number,
                        "service_name": it.service.name if it.service else f"Service #{it.service_id}",
                        "quantity": int(it.quantity or 1),
                        "gross_amount": _f(ia["gross_amount"]),
                        "discount_allocated": _f(ia["discount_allocated"]),
                        "net_amount": _f(ia["net_amount"]),
                        "branch_name": inv.branch.name if inv.branch else "Unknown",
                        "paid_at": to_iso_string(inv.paid_at or inv.created_at),
                        "is_already_settled": ("INVOICE_ITEM_BARBER", it.id) in locked_allocated_keys,
                    }
                    for it, inv, ia in day_items
                ],
            })

        # 5. Evaluate each calendar month touched by the settlement period.
        today_cairo = datetime.now(timezone.utc).astimezone(CAIRO_TZ).date()
        month_start = date_from.replace(day=1)
        last_month_start = date_to.replace(day=1)
        while month_start <= last_month_start:
            target_year, target_month = month_start.year, month_start.month
            last_day_of_month = calendar.monthrange(target_year, target_month)[1]
            month_end = month_start.replace(day=last_day_of_month)
            month_source_int = _month_to_source_id(target_year, target_month)

            # Monthly production includes ALL qualifying PAID service invoices for the calendar month,
            # INCLUDING invoices whose daily wages and commissions were previously settled!
            month_invoices = _query_barber_invoices_for_operational_window(
                employee.id, month_start, month_end
            )
            month_inv_ids = [inv.id for inv in month_invoices]
            month_promo_map: Dict[int, PromoRedemption] = {}
            if month_inv_ids:
                m_redemptions = PromoRedemption.query.filter(PromoRedemption.invoice_id.in_(month_inv_ids)).all()
                month_promo_map = {r.invoice_id: r for r in m_redemptions}

            monthly_total_production_dec = ZERO
            month_has_open_business_day = any(
                month_start <= open_date <= month_end for _, open_date in open_branch_dates
            )
            for inv in month_invoices:
                op_date, inv_is_open = _resolve_invoice_operational_date(inv)
                if (inv.branch_id, op_date) in open_branch_dates:
                    inv_is_open = True
                if inv_is_open:
                    month_has_open_business_day = True
                m_allocs = allocate_invoice_net_item_revenues(inv, month_promo_map.get(inv.id))
                for it in inv.invoice_items or []:
                    if it.item_type == "SERVICE_ITEM" and it.barber_id == employee.id:
                        ia = m_allocs.get(it.id)
                        if ia and ia["net_amount"] > ZERO:
                            if not inv_is_open:
                                monthly_total_production_dec += ia["net_amount"]

            is_full_month_completed = (
                date_to >= month_end
                and today_cairo > month_end
                and not month_has_open_business_day
            )

            bonus_eval = evaluate_monthly_production_bonus(monthly_total_production_dec)
            bonus_already_settled = ("BARBER_MONTHLY_BONUS", month_source_int) in locked_allocated_keys
            bonus_tier_amount: Decimal = bonus_eval["bonus_amount"]

            if bonus_already_settled:
                bonus_status = "ALREADY_SETTLED"
                month_payable_dec = ZERO
                already_settled_items_count += 1
            elif is_full_month_completed:
                if bonus_tier_amount > ZERO:
                    bonus_status = "PAYABLE"
                    month_payable_dec = bonus_tier_amount
                    monthly_bonus_items.append({
                        "source_id": f"BARBER_MONTHLY_BONUS:{target_year:04d}-{target_month:02d}",
                        "source_item_id": month_source_int,
                        "item_type": "BARBER_MONTHLY_BONUS",
                        "month": f"{target_year:04d}-{target_month:02d}",
                        "monthly_production": _f(monthly_total_production_dec),
                        "tier": bonus_eval["current_tier"],
                        "amount": _f(month_payable_dec),
                    })
                else:
                    bonus_status = "COMPLETED_BELOW_THRESHOLD"
                    month_payable_dec = ZERO
            else:
                bonus_status = "PROVISIONAL"
                month_payable_dec = ZERO

            monthly_bonus_payable_dec += month_payable_dec
            # Keep the existing progress payload focused on the period end month.
            monthly_bonus_info = {
                "month": f"{target_year:04d}-{target_month:02d}",
                "month_start": month_start.isoformat(),
                "month_end": month_end.isoformat(),
                "monthly_production": _f(monthly_total_production_dec),
                "current_tier": bonus_eval["current_tier"],
                "provisional_bonus_amount": _f(bonus_tier_amount),
                "payable_bonus_amount": _f(month_payable_dec),
                "next_tier": bonus_eval["next_tier"],
                "next_tier_threshold": _f(bonus_eval["next_tier_threshold"]) if bonus_eval["next_tier_threshold"] is not None else None,
                "remaining_production_to_next_tier": _f(bonus_eval["remaining_to_next_tier"]),
                "status": bonus_status,
                "is_month_completed": is_full_month_completed,
                "has_open_business_days_in_month": month_has_open_business_day,
                "is_already_settled": bonus_already_settled,
            }

            month_start = month_end + timedelta(days=1)

        total_barber_commission_dec = total_daily_production_commission_dec

        # 6. Compute Recommended Unsettled Window up to Latest Closed Operational Day
        last_closed_bday = (
            BusinessDay.query
            .filter_by(branch_id=employee.branch_id, status=BusinessDayStatus.CLOSED)
            .order_by(BusinessDay.opened_at.desc(), BusinessDay.id.desc())
            .first()
        )
        if not last_closed_bday:
            last_closed_bday = (
                BusinessDay.query
                .filter_by(status=BusinessDayStatus.CLOSED)
                .order_by(BusinessDay.opened_at.desc(), BusinessDay.id.desc())
                .first()
            )
        latest_closed_op_date = (
            _ensure_utc(last_closed_bday.opened_at).astimezone(CAIRO_TZ).date()
            if (last_closed_bday and last_closed_bday.opened_at)
            else (
                (today_cairo - timedelta(days=1))
                if (employee.branch_id, today_cairo) in open_branch_dates
                else today_cairo
            )
        )

        # Find earliest unsettled attendance date or unsettled paid invoice date (or day after last approved settlement)
        last_approved_settlement = (
            PayrollSettlement.query
            .filter(
                PayrollSettlement.employee_id == employee.id,
                PayrollSettlement.status.in_([
                    SettlementStatus.APPROVED,
                    SettlementStatus.PARTIALLY_PAID,
                    SettlementStatus.PAID,
                ]),
            )
            .order_by(PayrollSettlement.date_to.desc(), PayrollSettlement.id.desc())
            .first()
        )
        unsettled_candidate_dates: List[date] = [
            op_d for op_d in all_active_dates
            if op_d not in open_dates_set and (
                (len(attendance_by_date.get(op_d, [])) > 0 and ("BARBER_DAILY_WAGE", _date_to_source_id(op_d)) not in locked_allocated_keys)
                or any(("INVOICE_ITEM_BARBER", it.id) not in locked_allocated_keys for it, _, _ in items_by_date.get(op_d, []))
            )
        ]
        if unsettled_candidate_dates:
            rec_from = min(unsettled_candidate_dates)
        elif last_approved_settlement:
            rec_from = min(last_approved_settlement.date_to + timedelta(days=1), latest_closed_op_date)
        else:
            rec_from = min(month_start, latest_closed_op_date)

        rec_to = max(rec_from, latest_closed_op_date)
        recommended_unsettled_window = {
            "date_from": rec_from.isoformat(),
            "date_to": rec_to.isoformat(),
            "latest_closed_operational_date": latest_closed_op_date.isoformat(),
            "has_unsettled_days_in_view": len(unsettled_candidate_dates) > 0,
        }

    total_barber_commission = _f(total_barber_commission_dec)
    total_assistant_commission = _f(total_assistant_commission_dec)
    total_product_commission = _f(total_product_commission_dec)
    total_service_commission_dec = total_barber_commission_dec + total_assistant_commission_dec
    total_commissions_earned_dec = total_service_commission_dec + total_product_commission_dec
    total_service_commission = _f(total_service_commission_dec)
    total_commissions_earned = _f(total_commissions_earned_dec)

    # -------------------------------------------------------------------------
    # 2. FINANCIAL ACTIONS (Advances, Commission Withdrawals, Deductions, Overtime)
    # -------------------------------------------------------------------------
    actions = (
        EmployeeFinancialAction.query.filter(
            EmployeeFinancialAction.employee_id == employee.id,
            EmployeeFinancialAction.action_type != EmployeeActionType.OVERTIME,
            EmployeeFinancialAction.created_at >= start_utc,
            EmployeeFinancialAction.created_at <= end_utc,
        )
        .order_by(EmployeeFinancialAction.created_at.asc(), EmployeeFinancialAction.id.asc())
        .all()
    )

    advance_items: List[Dict[str, Any]] = []
    commission_withdrawal_items: List[Dict[str, Any]] = []
    deduction_items: List[Dict[str, Any]] = []

    total_advances_dec = ZERO
    total_commission_withdrawals_dec = ZERO
    total_deductions_dec = ZERO

    for act in actions:
        amt_dec = _d(act.amount or 0)
        amt = _f(amt_dec)
        base_record = {
            "source_id": f"FINANCIAL_ACTION:{act.id}:{act.action_type.value}",
            "action_id": act.id,
            "action_type": act.action_type.value,
            "amount": amt,
            "is_cash_event": act.is_cash_event,
            "notes": act.notes or "",
            "date": to_iso_string(act.created_at),
            "branch_id": act.branch_id,
        }

        if (act.action_type.value, act.id) in locked_allocated_keys:
            already_settled_items_count += 1
            continue

        if act.action_type == EmployeeActionType.ADVANCE:
            advance_items.append(base_record)
            total_advances_dec += amt_dec

        elif act.action_type == EmployeeActionType.COMMISSION_WITHDRAWAL:
            commission_withdrawal_items.append(base_record)
            total_commission_withdrawals_dec += amt_dec

        elif act.action_type == EmployeeActionType.DEDUCTION:
            deduction_items.append(base_record)
            total_deductions_dec += amt_dec

    overtime_items, overtime_ambiguities, settled_overtime_count = _reconcile_overtime(
        employee.id, date_from, date_to, locked_allocated_keys
    )
    total_overtime_dec = sum((_d(item["amount"]) for item in overtime_items), ZERO)
    already_settled_items_count += settled_overtime_count

    total_advances = _f(total_advances_dec)
    total_commission_withdrawals = _f(total_commission_withdrawals_dec)
    total_deductions = _f(total_deductions_dec)
    total_overtime = _f(total_overtime_dec)

    # -------------------------------------------------------------------------
    # 4. FIXED SALARY & SUGGESTED PRORATION (Non-barber vs Barber Daily Wage)
    # -------------------------------------------------------------------------
    configured_base_salary_dec = _d(employee.base_salary or 0)
    configured_base_salary = _f(configured_base_salary_dec)
    days_in_period = (date_to - date_from).days + 1
    days_in_month = calendar.monthrange(date_from.year, date_from.month)[1]
    suggested_prorated_base_salary_dec = ZERO
    if not is_barber_role and configured_base_salary_dec > ZERO:
        suggested_prorated_base_salary_dec = _d(
            (configured_base_salary_dec * Decimal(days_in_period)) / Decimal(days_in_month)
        )
    suggested_prorated_base_salary = _f(suggested_prorated_base_salary_dec)

    # -------------------------------------------------------------------------
    # 5. NET PAYABLE COMPUTATION (Negative Balances Preserved)
    # -------------------------------------------------------------------------
    total_money_already_received_dec = total_advances_dec + total_commission_withdrawals_dec
    total_deductions_combined_dec = total_money_already_received_dec + total_deductions_dec

    if is_barber_role:
        total_earnings_dec = (
            total_daily_wages_dec
            + total_commissions_earned_dec
            + monthly_bonus_payable_dec
            + total_overtime_dec
        )
    else:
        total_earnings_dec = total_commissions_earned_dec + total_overtime_dec

    net_payable_dec = total_earnings_dec - total_deductions_combined_dec + carried_balance_dec
    net_payable_with_suggested_salary_dec = net_payable_dec + suggested_prorated_base_salary_dec

    total_money_already_received = _f(total_money_already_received_dec)
    total_deductions_combined = _f(total_deductions_combined_dec)
    total_earnings = _f(total_earnings_dec)
    net_payable = _f(net_payable_dec)
    net_payable_with_suggested_salary = _f(net_payable_with_suggested_salary_dec)

    # -------------------------------------------------------------------------
    # 6. UNRESOLVED AMBIGUITIES & WARNINGS
    # -------------------------------------------------------------------------
    ambiguities: List[str] = []
    if overtime_ambiguities:
        ambiguities.append(
            "تعذرت مطابقة سجلات الوقت الإضافي. البنود المعلّقة تحتاج مراجعة يدوية قبل الاعتماد: "
            + "، ".join(overtime_ambiguities)
        )
    if not is_barber_role and configured_base_salary_dec > ZERO and total_commissions_earned_dec > ZERO:
        ambiguities.append(
            "تم رصد نموذج أجر مركب: الموظف مسجل براتب أساسي ونسبة عمولة. "
            "الراتب الأساسي معروض كاقتراح استرشادي منفصل ولم يتم دمجه تلقائياً في صافي المستحق."
        )
    if is_barber_role and missing_attendance_days:
        days_str = "، ".join(missing_attendance_days)
        ambiguities.append(
            f"تنبيه مراجعة حضور: توجد فواتير مدفوعة للحلاق في أيام لا تحتوي على سجل حضور ({days_str}). "
            "لم يتم احتساب يومية حضور لهذه الأيام تلقائياً وتحتاج مراجعة واعتماد المدير."
        )
    if is_barber_role and open_business_days_excluded:
        open_str = "، ".join(open_business_days_excluded)
        ambiguities.append(
            f"تم استبعاد أيام عمل مفتوحة حالياً ({open_str}) من المستحقات القابلة للتقفيل النهائي حتى يتم إغلاق يوم العمل."
        )
    if net_payable_dec < ZERO:
        ambiguities.append(
            f"صافي المستحق قيمة سالبة ({net_payable:,.2f} ج.م): المسحوبات والسلف تجاوزت الأرباح المحققة. "
            "الموظف مدين للصالون بهذا الفارق ويجب ترحيله كدين أو تحصيله نقداً."
        )
    if total_commission_withdrawals_dec > ZERO:
        ambiguities.append(
            f"تم رصد سحوبات نِسَب يومية مسبقة بقيمة {total_commission_withdrawals:,.2f} ج.م. "
            "تم خصمها تلقائياً كأموال مستلمة مسبقاً لمنع الصرف المزدوج لنفس العمولات."
        )
    if carried_balance_dec != ZERO:
        priors_desc = ", ".join(f"#{p.settlement_number}" for p in unabsorbed_priors) if unabsorbed_priors else f"#{absorbed_settlement_id}"
        if carried_balance_dec < ZERO:
            ambiguities.append(
                f"تم ترحيل مديونية سابقة غير مسددة بقيمة {abs(carried_balance_applied):,.2f} ج.م "
                f"من تسوية سابقة ({priors_desc})."
            )
        else:
            ambiguities.append(
                f"تم ترحيل رصيد مستحق سابق غير منصرف بقيمة {carried_balance_applied:,.2f} ج.م "
                f"من تسوية سابقة ({priors_desc})."
            )
    if already_settled_items_count > 0:
        ambiguities.append(
            f"تم استبعاد {already_settled_items_count} بند مالي مصفى مسبقاً في تسويات معتمدة أخرى ضمن هذا النطاق الزمني."
        )

    carried_balance_items = [
        {
            "source_id": f"SETTLEMENT:{p.settlement_number}",
            "settlement_id": p.id,
            "settlement_number": p.settlement_number,
            "amount": _f(_d(p.remaining_balance)),
        }
        for p in unabsorbed_priors
    ]

    result: Dict[str, Any] = {
        "meta": {
            "version": "v3-hassan-ragab-smart-payroll" if is_barber_role else "v2-calculation-preview",
            "compensation_model": "HASSAN_RAGAB_BARBER_DAILY_TIERED" if is_barber_role else "STANDARD_COMMISSION_SALARY",
            "employee_id": employee.id,
            "employee_name": employee.full_name,
            "employee_type": employee.employee_type.value if employee.employee_type else "BARBER",
            "home_branch": employee.branch.name if employee.branch else "Unknown",
            "date_from": date_from.isoformat(),
            "date_to": date_to.isoformat(),
            "days_in_period": days_in_period,
            "generated_at": datetime.now().isoformat(),
            "reference_wallet_balance": _f(_d(employee.commission_wallet_balance or 0)),
            "absorbed_settlement_id": absorbed_settlement_id,
            "absorbed_settlement_ids": [p.id for p in unabsorbed_priors],
            "absorbed_settlements": [
                {
                    "id": p.id,
                    "settlement_number": p.settlement_number,
                    "remaining_balance": _f(_d(p.remaining_balance)),
                }
                for p in unabsorbed_priors
            ],
            "already_settled_items_excluded_count": already_settled_items_count,
            "open_business_days_excluded": open_business_days_excluded,
            "missing_attendance_days": missing_attendance_days,
            "overtime_ambiguities": overtime_ambiguities,
            "recommended_unsettled_window": recommended_unsettled_window,
            "disclaimer": "معاينة حسابية استرشادية للقراءة فقط. لا يتم تعديل قاعدة البيانات أو الخزينة أو الأرصدة.",
        },
        "summary": {
            "daily_wages": _f(total_daily_wages_dec),
            "eligible_days_worked": len(daily_wage_items),
            "eligible_service_production": _f(total_eligible_period_production_dec),
            "daily_production_commissions": _f(total_daily_production_commission_dec),
            "monthly_production_bonus": _f(monthly_bonus_payable_dec),
            "gross_commissions": total_commissions_earned,
            "service_commissions": total_service_commission,
            "barber_commissions": total_barber_commission,
            "assistant_commissions": total_assistant_commission,
            "product_commissions": total_product_commission,
            "overtime": total_overtime,
            "total_earnings": total_earnings,

            # Deductions Breakdown
            "advances": total_advances,
            "commission_withdrawals": total_commission_withdrawals,
            "money_already_received": total_money_already_received,
            "administrative_deductions": total_deductions,
            "total_deductions": total_deductions_combined,

            # Carried balances & Net
            "carried_balance_applied": carried_balance_applied,
            "net_payable": net_payable,
            "net_payable_with_suggested_salary": net_payable_with_suggested_salary,
            "is_negative_balance": net_payable_dec < ZERO,
        },
        "fixed_salary_info": {
            "configured_base_salary": configured_base_salary,
            "configured_daily_wage": _f(configured_daily_wage_dec),
            "eligible_attendance_days": len(daily_wage_items),
            "earned_daily_wages": _f(total_daily_wages_dec),
            "days_in_period": days_in_period,
            "days_in_month": days_in_month,
            "suggested_prorated_base_salary": suggested_prorated_base_salary,
            "is_included_in_net": is_barber_role,
            "note": (
                "يتم احتساب اليومية الثابتة للحلاق تلقائياً عن كل يوم عمل مغلق مسجل به حضور فعلي دون تكرار."
                if is_barber_role
                else "لم يتم إدراج الراتب الأساسي تلقائياً في صافي المستحق. يتطلب قراراً إدارياً صريحاً عند الاعتماد."
            ),
        },
        "branch_attribution": list(branch_attribution.values()),
        "line_items": {
            "daily_wages": daily_wage_items,
            "monthly_bonuses": monthly_bonus_items,
            "commissions": commission_items,
            "advances": advance_items,
            "commission_withdrawals": commission_withdrawal_items,
            "deductions": deduction_items,
            "overtimes": overtime_items,
            "carried_balances": carried_balance_items,
        },
        "ambiguities": ambiguities,
    }

    if is_barber_role:
        result["barber_compensation"] = {
            "configured_daily_wage": _f(configured_daily_wage_dec),
            "eligible_attendance_days_count": len(daily_wage_items),
            "total_daily_wages": _f(total_daily_wages_dec),
            "total_eligible_service_production": _f(total_eligible_period_production_dec),
            "total_daily_production_commission": _f(total_daily_production_commission_dec),
            "monthly_bonus": monthly_bonus_info,
            "missing_attendance_days": missing_attendance_days,
            "open_business_days_excluded": open_business_days_excluded,
            "recommended_unsettled_window": recommended_unsettled_window,
            "daily_breakdown": daily_breakdown,
        }

    return result
