"""
Hassan Ragab Salon — Phase 1: Smart Barber Payroll Calculation Layer
Automated Financial Test Suite (15+ Scenarios).

Uses 100% isolated disposable in-memory/temporary database data only.
Never touches operational or local persistent databases.
"""

import os
import sys
from inspect import unwrap
import unittest
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from flask import Flask, g
from app.extensions import db
from app.models.branch import Branch
from app.models.user import User, UserRole
from app.models.employee import Employee, EmployeeType, EmployeeStatus
from app.models.customer import Customer
from app.models.service import Service, ServiceCategory
from app.models.product import Product
from app.models.business_day import BusinessDay, BusinessDayStatus
from app.models.attendance import Attendance, AttendanceStatus
from app.models.invoice import Invoice, InvoiceItem, InvoicePayment, InvoiceStatus, PaymentMethod
from app.models.appointment import Appointment, AppointmentStatus
from app.models.appointment_deposit_transaction import (
    AppointmentDepositTransaction,
    AppointmentDepositTransactionType,
)
from app.models.employee_financial_action import EmployeeFinancialAction, EmployeeActionType
from app.models.employee_overtime import EmployeeOvertime
from app.models.payroll_settlement import (
    PayrollSettlement,
    SettlementAllocatedItem,
    SettlementAdjustment,
    SettlementPayment,
    SettlementStatus,
)
from app.models.promo_code import (
    PromoCode,
    PromoCodeCategory,
    PromoCodeBranch,
    PromoRedemption,
    PromoDiscountType,
    PromoDiscountScope,
    PromoCategoryScope,
    PromoBranchScope,
)
from app.services.payroll_calculation_service import (
    calculate_employee_payroll_preview,
    calculate_daily_production_commission,
    evaluate_monthly_production_bonus,
    allocate_invoice_net_item_revenues,
)
from app.services.payroll_settlement_service import (
    create_settlement_draft,
    update_settlement_draft,
    approve_settlement,
    cancel_settlement,
    SettlementConflictError,
    SettlementValidationError,
)


CAIRO_TZ = ZoneInfo("Africa/Cairo")


def cairo_dt(y: int, m: int, d: int, hh: int = 12, mm: int = 0, ss: int = 0) -> datetime:
    """Create a timezone-aware UTC datetime from Cairo wall-clock components."""
    return datetime(y, m, d, hh, mm, ss, tzinfo=CAIRO_TZ).astimezone(timezone.utc)


class HassanRagabSmartBarberPayrollTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(
            SQLALCHEMY_DATABASE_URI="sqlite:///:memory:",
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            TESTING=True,
        )
        db.init_app(self.app)
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.addCleanup(self.ctx.pop)
        self.addCleanup(db.session.remove)

        db.create_all()

        # Seed branches, admin user, services, products
        self.branch_1 = Branch(name="Hassan Ragab Branch 1", city="Giza", is_active=True, allow_discounts=True)
        self.branch_2 = Branch(name="Hassan Ragab Branch 2", city="Cairo", is_active=True, allow_discounts=True)
        db.session.add_all([self.branch_1, self.branch_2])
        db.session.flush()

        self.admin_user = User(
            full_name="Test Admin",
            email="admin@test.invalid",
            role=UserRole.SUPER_ADMIN,
            password_hash="!test",
            is_active=True,
        )
        db.session.add(self.admin_user)
        db.session.flush()

        self.cashier = Employee(
            full_name="Test Cashier",
            employee_type=EmployeeType.CASHIER,
            branch_id=self.branch_1.id,
            base_salary=6000.0,
            daily_wage=Decimal("0.00"),
            is_active=True,
            status=EmployeeStatus.ACTIVE,
        )
        self.barber_1 = Employee(
            full_name="Barber One",
            employee_type=EmployeeType.BARBER,
            branch_id=self.branch_1.id,
            base_salary=0.0,
            daily_wage=Decimal("200.00"),
            is_active=True,
            status=EmployeeStatus.ACTIVE,
        )
        self.barber_2 = Employee(
            full_name="Barber Two",
            employee_type=EmployeeType.BARBER,
            branch_id=self.branch_1.id,
            base_salary=0.0,
            daily_wage=Decimal("250.00"),
            is_active=True,
            status=EmployeeStatus.ACTIVE,
        )
        self.assistant = Employee(
            full_name="Assistant One",
            employee_type=EmployeeType.ASSISTANT,
            branch_id=self.branch_1.id,
            base_salary=3000.0,
            daily_wage=Decimal("0.00"),
            is_active=True,
            status=EmployeeStatus.ACTIVE,
        )
        db.session.add_all([self.cashier, self.barber_1, self.barber_2, self.assistant])
        db.session.flush()

        self.cat_hair = ServiceCategory(name="Haircuts", is_active=True)
        self.cat_skin = ServiceCategory(name="Skincare", is_active=True)
        db.session.add_all([self.cat_hair, self.cat_skin])
        db.session.flush()

        # Configure non-zero legacy service commission percentages to prove
        # they are preserved on InvoiceItem/Wallet but NEVER double-counted in barber payroll
        self.service_hair = Service(
            name="VIP Haircut",
            price=300.0,
            duration_minutes=45,
            category_id=self.cat_hair.id,
            barber_commission_percent=50.0,
            assistant_commission_percent=10.0,
            is_active=True,
        )
        self.service_skin = Service(
            name="Facial Package",
            price=500.0,
            duration_minutes=60,
            category_id=self.cat_skin.id,
            barber_commission_percent=40.0,
            assistant_commission_percent=10.0,
            is_active=True,
        )
        self.product_gel = Product(
            name="Styling Wax",
            category="Styling",
            unit="Piece",
            selling_price=400.0,
            sales_commission_percent=10.0,
            is_active=True,
        )
        db.session.add_all([self.service_hair, self.service_skin, self.product_gel])
        db.session.commit()

    def _create_business_day(
        self,
        op_date: date,
        branch_id: int = None,
        status: BusinessDayStatus = BusinessDayStatus.CLOSED,
        open_hour: int = 10,
    ) -> BusinessDay:
        b_id = branch_id or self.branch_1.id
        opened_at = cairo_dt(op_date.year, op_date.month, op_date.day, open_hour, 0, 0)
        closed_at = (
            opened_at + timedelta(hours=14)
            if status == BusinessDayStatus.CLOSED
            else None
        )
        bday = BusinessDay(
            branch_id=b_id,
            opened_by=self.cashier.id,
            closed_by=self.cashier.id if status == BusinessDayStatus.CLOSED else None,
            status=status,
            opened_at=opened_at,
            closed_at=closed_at,
            opening_balance=Decimal("500.00"),
        )
        db.session.add(bday)
        db.session.flush()
        return bday

    def _record_attendance(
        self,
        employee: Employee,
        bday: BusinessDay,
        op_date: date,
        check_in_offset_hours: int = 1,
        status: AttendanceStatus = AttendanceStatus.LEFT,
    ) -> Attendance:
        cin = bday.opened_at + timedelta(hours=check_in_offset_hours)
        cout = cin + timedelta(hours=8) if status == AttendanceStatus.LEFT else None
        att = Attendance(
            employee_id=employee.id,
            branch_id=bday.branch_id,
            business_day_id=bday.id,
            date=op_date,
            check_in_time=cin,
            check_out_time=cout,
            status=status,
        )
        db.session.add(att)
        db.session.flush()
        return att

    def _create_paid_invoice(
        self,
        bday: BusinessDay,
        items_spec: list,
        discount_amount: float = 0.0,
        paid_at: datetime = None,
        is_fully_discounted: bool = False,
    ) -> Invoice:
        """
        items_spec: list of dicts:
          - item_type: "SERVICE_ITEM" (default) or "PRODUCT_ITEM"
          - service: Service (default self.service_hair)
          - product: Product
          - barber_id: int
          - assistant_id: int (optional)
          - assigned_employee_id: int (optional)
          - price: float
          - quantity: int (default 1)
          - barber_pct: float (optional, defaults to service.barber_commission_percent)
          - assistant_pct: float (optional, defaults to service.assistant_commission_percent)
          - sales_comm_pct: float (optional)
          - sales_comm_amt: float (optional)
        """
        gross = sum(float(sp["price"]) * int(sp.get("quantity", 1)) for sp in items_spec)
        if discount_amount >= gross and gross > 0:
            is_fully_discounted = True

        paid_ts = paid_at or (bday.opened_at + timedelta(hours=2))
        op_date = paid_ts.astimezone(CAIRO_TZ).date()

        inv = Invoice(
            branch_id=bday.branch_id,
            cashier_id=self.cashier.id,
            confirmed_by=self.cashier.id,
            business_day_id=bday.id,
            status=InvoiceStatus.PAID,
            total_amount=gross,
            discount_amount=discount_amount,
            is_fully_discounted=is_fully_discounted,
            payment_method=PaymentMethod.CASH,
            paid_at=paid_ts,
            created_at=paid_ts,
            invoice_date=op_date,
        )
        db.session.add(inv)
        db.session.flush()

        for sp in items_spec:
            itype = sp.get("item_type", "SERVICE_ITEM")
            qty = int(sp.get("quantity", 1))
            price = float(sp["price"])
            if itype == "SERVICE_ITEM":
                svc = sp.get("service", self.service_hair)
                b_pct = sp.get("barber_pct", svc.barber_commission_percent if svc else 50.0)
                a_pct = sp.get("assistant_pct", svc.assistant_commission_percent if svc else 10.0)
                it = InvoiceItem(
                    invoice_id=inv.id,
                    item_type="SERVICE_ITEM",
                    service_id=svc.id if svc else None,
                    barber_id=sp.get("barber_id"),
                    assistant_id=sp.get("assistant_id"),
                    service_price=price,
                    quantity=qty,
                    barber_commission_percent=b_pct,
                    assistant_commission_percent=a_pct,
                    created_at=paid_ts,
                )
            else:
                prod = sp.get("product", self.product_gel)
                s_pct = sp.get("sales_comm_pct", prod.sales_commission_percent if prod else 10.0)
                s_amt = sp.get("sales_comm_amt", round(price * qty * s_pct / 100.0, 2))
                it = InvoiceItem(
                    invoice_id=inv.id,
                    item_type="PRODUCT_ITEM",
                    product_id=prod.id if prod else None,
                    assigned_employee_id=sp.get("assigned_employee_id"),
                    service_price=price,
                    quantity=qty,
                    barber_commission_percent=0.0,
                    assistant_commission_percent=0.0,
                    sales_commission_percent=s_pct,
                    sales_commission_amount=s_amt,
                    created_at=paid_ts,
                )
            db.session.add(it)
        db.session.commit()
        return inv

    # =========================================================================
    # TEST 1: Exact daily tier boundaries (1199.99, 1200, 1699.99, 1700)
    # =========================================================================
    def test_01_exact_daily_tier_boundaries_and_examples(self):
        # Verify helper boundaries & approved examples
        cases = [
            (Decimal("900.00"), Decimal("0.00"), Decimal("0.00")),
            (Decimal("1199.99"), Decimal("0.00"), Decimal("0.00")),
            (Decimal("1200.00"), Decimal("60.00"), Decimal("5.00")),
            (Decimal("1500.00"), Decimal("75.00"), Decimal("5.00")),
            (Decimal("1699.99"), Decimal("85.00"), Decimal("5.00")),  # 1699.99 * 0.05 = 84.9995 -> 85.00 ROUND_HALF_UP
            (Decimal("1700.00"), Decimal("170.00"), Decimal("10.00")),
            (Decimal("2000.00"), Decimal("200.00"), Decimal("10.00")),
        ]
        for prod, expected_comm, expected_rate in cases:
            comm, rate, _ = calculate_daily_production_commission(prod)
            self.assertEqual(comm, expected_comm, f"Failed for daily production {prod}")
            self.assertEqual(rate, expected_rate, f"Failed rate for daily production {prod}")

        # Now test end-to-end through calculate_employee_payroll_preview on 4 distinct days
        d1 = date(2026, 10, 1)  # 1199.99 -> 0.00
        d2 = date(2026, 10, 2)  # 1200.00 -> 60.00
        d3 = date(2026, 10, 3)  # 1699.99 -> 85.00
        d4 = date(2026, 10, 4)  # 1700.00 -> 170.00

        for d, amt in [(d1, 1199.99), (d2, 1200.00), (d3, 1699.99), (d4, 1700.00)]:
            bday = self._create_business_day(d)
            self._record_attendance(self.barber_1, bday, d)
            self._create_paid_invoice(bday, [{"barber_id": self.barber_1.id, "price": amt}])

        preview = calculate_employee_payroll_preview(self.barber_1, d1, d4)
        breakdown = {row["operational_date"]: row for row in preview["barber_compensation"]["daily_breakdown"]}

        self.assertEqual(breakdown["2026-10-01"]["daily_commission_amount"], 0.0)
        self.assertEqual(breakdown["2026-10-02"]["daily_commission_amount"], 60.0)
        self.assertEqual(breakdown["2026-10-03"]["daily_commission_amount"], 85.0)
        self.assertEqual(breakdown["2026-10-04"]["daily_commission_amount"], 170.0)

        # Total daily commissions = 0 + 60 + 85 + 170 = 315.00
        # Total daily wages = 4 days * 200 = 800.00
        self.assertEqual(preview["summary"]["daily_production_commissions"], 315.0)
        self.assertEqual(preview["summary"]["barber_commissions"], 315.0)
        self.assertEqual(preview["summary"]["daily_wages"], 800.0)
        self.assertEqual(preview["summary"]["net_payable"], 1115.0)

    # =========================================================================
    # TEST 2: Multiple invoices and multiple barbers on the same invoice
    # =========================================================================
    def test_02_multiple_invoices_and_multiple_barbers_on_same_invoice(self):
        op_date = date(2026, 10, 5)
        bday = self._create_business_day(op_date)
        self._record_attendance(self.barber_1, bday, op_date)
        self._record_attendance(self.barber_2, bday, op_date)

        # Invoice 1: Barber 1 has 800 EGP service (with Assistant), Barber 2 has 900 EGP service,
        # plus Barber 1 sells a 400 EGP product (excluded from service production threshold!)
        self._create_paid_invoice(
            bday,
            [
                {
                    "item_type": "SERVICE_ITEM",
                    "barber_id": self.barber_1.id,
                    "assistant_id": self.assistant.id,
                    "price": 800.0,
                },
                {
                    "item_type": "SERVICE_ITEM",
                    "barber_id": self.barber_2.id,
                    "price": 900.0,
                },
                {
                    "item_type": "PRODUCT_ITEM",
                    "assigned_employee_id": self.barber_1.id,
                    "price": 400.0,
                    "sales_comm_pct": 10.0,
                    "sales_comm_amt": 40.0,
                },
            ],
        )

        # Invoice 2: Barber 1 has 500 EGP service (total Barber 1 service production = 800 + 500 = 1300 -> 5% = 65 EGP)
        # Barber 2 has 300 EGP service (total Barber 2 service production = 900 + 300 = 1200 -> 5% = 60 EGP)
        self._create_paid_invoice(
            bday,
            [
                {"item_type": "SERVICE_ITEM", "barber_id": self.barber_1.id, "price": 500.0},
                {"item_type": "SERVICE_ITEM", "barber_id": self.barber_2.id, "price": 300.0},
            ],
        )

        p1 = calculate_employee_payroll_preview(self.barber_1, op_date, op_date)
        p2 = calculate_employee_payroll_preview(self.barber_2, op_date, op_date)

        # Barber 1:
        # - Service production = 1,300 (assistant participation does NOT reduce barber production;
        #   product sale of 400 does NOT inflate barber production to 1,700!)
        # - Daily service commission = 5% of 1,300 = 65.00
        # - Product commission = 40.00 (preserved separately)
        # - Daily wage = 200.00
        # - Total net = 200 + 65 + 40 = 305.00
        self.assertEqual(p1["summary"]["eligible_service_production"], 1300.0)
        self.assertEqual(p1["summary"]["barber_commissions"], 65.0)
        self.assertEqual(p1["summary"]["product_commissions"], 40.0)
        self.assertEqual(p1["summary"]["daily_wages"], 200.0)
        self.assertEqual(p1["summary"]["net_payable"], 305.0)

        # Barber 2:
        # - Service production = 1,200 (not attributed Barber 1's items)
        # - Daily service commission = 5% of 1,200 = 60.00
        # - Daily wage = 250.00
        # - Total net = 250 + 60 = 310.00
        self.assertEqual(p2["summary"]["eligible_service_production"], 1200.0)
        self.assertEqual(p2["summary"]["barber_commissions"], 60.0)
        self.assertEqual(p2["summary"]["daily_wages"], 250.0)
        self.assertEqual(p2["summary"]["net_payable"], 310.0)

    # =========================================================================
    # TEST 3: Quantity greater than 1
    # =========================================================================
    def test_03_quantity_greater_than_one(self):
        op_date = date(2026, 10, 6)
        bday = self._create_business_day(op_date)
        self._record_attendance(self.barber_1, bday, op_date)

        # Single invoice item with price 600 and quantity 3 -> 1,800 EGP production -> 10% = 180 EGP
        self._create_paid_invoice(
            bday,
            [{"barber_id": self.barber_1.id, "price": 600.0, "quantity": 3}],
        )

        preview = calculate_employee_payroll_preview(self.barber_1, op_date, op_date)
        self.assertEqual(preview["summary"]["eligible_service_production"], 1800.0)
        self.assertEqual(preview["summary"]["barber_commissions"], 180.0)
        self.assertEqual(preview["summary"]["net_payable"], 380.0)  # 200 wage + 180 comm

    # =========================================================================
    # TEST 4: Discounted and zero-total invoices
    # =========================================================================
    def test_04_discounted_and_zero_total_invoices(self):
        op_date = date(2026, 10, 7)
        bday = self._create_business_day(op_date)
        self._record_attendance(self.barber_1, bday, op_date)
        self._record_attendance(self.barber_2, bday, op_date)

        # 1. Fully discounted / free invoice (2,000 gross, 2,000 discount) -> excluded (0 production)
        self._create_paid_invoice(
            bday,
            [{"barber_id": self.barber_1.id, "price": 2000.0}],
            discount_amount=2000.0,
            is_fully_discounted=True,
        )

        # 2. Partially discounted invoice with two barbers:
        #    Barber 1 gross = 1,500 (75% of 2,000)
        #    Barber 2 gross = 500  (25% of 2,000)
        #    Total gross = 2,000, manual discount = 400 (20%)
        #    Deterministic proportional allocation:
        #    Barber 1 discount = 300 -> net eligible production = 1,200 -> 5% = 60 EGP
        #    Barber 2 discount = 100 -> net eligible production = 400  -> 0% = 0 EGP
        inv_partial = self._create_paid_invoice(
            bday,
            [
                {"barber_id": self.barber_1.id, "price": 1500.0},
                {"barber_id": self.barber_2.id, "price": 500.0},
            ],
            discount_amount=400.0,
        )

        # Verify stored invoice and items were not mutated
        self.assertEqual(inv_partial.total_amount, 2000.0)
        self.assertEqual(inv_partial.discount_amount, 400.0)

        p1 = calculate_employee_payroll_preview(self.barber_1, op_date, op_date)
        p2 = calculate_employee_payroll_preview(self.barber_2, op_date, op_date)

        self.assertEqual(p1["summary"]["eligible_service_production"], 1200.0)
        self.assertEqual(p1["summary"]["barber_commissions"], 60.0)
        self.assertEqual(p2["summary"]["eligible_service_production"], 400.0)
        self.assertEqual(p2["summary"]["barber_commissions"], 0.0)

        # 3. Verify penny-exact rounding allocation on a 3-way split discount (100 discount across 100, 100, 100)
        inv_penny = self._create_paid_invoice(
            bday,
            [
                {"barber_id": self.barber_1.id, "price": 100.0},
                {"barber_id": self.barber_1.id, "price": 100.0},
                {"barber_id": self.barber_1.id, "price": 100.0},
            ],
            discount_amount=100.0,
        )
        allocs = allocate_invoice_net_item_revenues(inv_penny)
        total_alloc_disc = sum(v["discount_allocated"] for v in allocs.values())
        total_alloc_net = sum(v["net_amount"] for v in allocs.values())
        self.assertEqual(total_alloc_disc, Decimal("100.00"))
        self.assertEqual(total_alloc_net, Decimal("200.00"))

    # =========================================================================
    # TEST 5: Booking deposit applied (must NOT reduce eligible production)
    # =========================================================================
    def test_05_booking_deposit_applied_does_not_reduce_production(self):
        op_date = date(2026, 10, 8)
        bday = self._create_business_day(op_date)
        self._record_attendance(self.barber_1, bday, op_date)

        customer = Customer(full_name="Deposit Client", phone="01099998888", branch_id=self.branch_1.id, is_active=True)
        db.session.add(customer)
        db.session.flush()

        appt = Appointment(
            branch_id=self.branch_1.id,
            customer_id=customer.id,
            barber_id=self.barber_1.id,
            appointment_date=op_date,
            appointment_time=time(14, 0),
            deposit_amount=500,
            status=AppointmentStatus.SCHEDULED,
        )
        db.session.add(appt)
        db.session.flush()

        # Service price is 1,200 EGP; 500 EGP booking deposit was applied, 700 EGP collected at cashier.
        # Full eligible production MUST remain 1,200 EGP (not 700 EGP!), earning 5% = 60 EGP.
        inv = self._create_paid_invoice(
            bday,
            [{"barber_id": self.barber_1.id, "price": 1200.0}],
            discount_amount=0.0,
        )
        dep_collect = AppointmentDepositTransaction(
            appointment_id=appt.id,
            customer_id=customer.id,
            branch_id=self.branch_1.id,
            business_day_id=bday.id,
            cashier_id=self.cashier.id,
            collected_by_user_id=self.admin_user.id,
            amount=Decimal("500.00"),
            payment_method=PaymentMethod.CASH,
            transaction_type=AppointmentDepositTransactionType.DEPOSIT_COLLECTION,
        )
        db.session.add(dep_collect)
        db.session.flush()

        dep_apply = AppointmentDepositTransaction(
            appointment_id=appt.id,
            customer_id=customer.id,
            branch_id=self.branch_1.id,
            business_day_id=bday.id,
            cashier_id=self.cashier.id,
            collected_by_user_id=self.admin_user.id,
            amount=Decimal("500.00"),
            payment_method=PaymentMethod.CASH,
            transaction_type=AppointmentDepositTransactionType.DEPOSIT_APPLIED,
            invoice_id=inv.id,
            source_collection_id=dep_collect.id,
        )
        pmt = InvoicePayment(
            invoice_id=inv.id,
            method=PaymentMethod.CASH,
            amount=Decimal("700.00"),
            entered_amount=Decimal("700.00"),
        )
        db.session.add_all([dep_apply, pmt])
        db.session.commit()

        preview = calculate_employee_payroll_preview(self.barber_1, op_date, op_date)
        self.assertEqual(preview["summary"]["eligible_service_production"], 1200.0)
        self.assertEqual(preview["summary"]["barber_commissions"], 60.0)

    # =========================================================================
    # TEST 6: Operational dates across midnight
    # =========================================================================
    def test_06_operational_dates_across_midnight(self):
        # BusinessDay opened on 2026-10-09 at 11:00 Cairo, closed on 2026-10-10 at 02:30 AM Cairo.
        op_date = date(2026, 10, 9)
        bday = self._create_business_day(op_date, open_hour=11)
        self._record_attendance(self.barber_1, bday, op_date)

        # Invoice 1 paid at 22:30 Cairo on Oct 9 (700 EGP)
        self._create_paid_invoice(
            bday,
            [{"barber_id": self.barber_1.id, "price": 700.0}],
            paid_at=cairo_dt(2026, 10, 9, 22, 30, 0),
        )
        # Invoice 2 paid at 01:15 AM Cairo on Oct 10, still under Oct 9 BusinessDay (600 EGP)
        self._create_paid_invoice(
            bday,
            [{"barber_id": self.barber_1.id, "price": 600.0}],
            paid_at=cairo_dt(2026, 10, 10, 1, 15, 0),
        )

        # Both invoices belong to operational date 2026-10-09 -> total 1,300 EGP -> 5% = 65 EGP
        preview_oct9 = calculate_employee_payroll_preview(self.barber_1, op_date, op_date)
        self.assertEqual(preview_oct9["summary"]["eligible_service_production"], 1300.0)
        self.assertEqual(preview_oct9["summary"]["barber_commissions"], 65.0)
        self.assertEqual(preview_oct9["summary"]["daily_wages"], 200.0)

        # Previewing Oct 10 alone must show 0 production for Oct 10
        preview_oct10 = calculate_employee_payroll_preview(self.barber_1, date(2026, 10, 10), date(2026, 10, 10))
        self.assertEqual(preview_oct10["summary"]["eligible_service_production"], 0.0)
        self.assertEqual(preview_oct10["summary"]["barber_commissions"], 0.0)

    # =========================================================================
    # TEST 7: Multiple attendance rows & cross-branch transfer on the same day
    # =========================================================================
    def test_07_multiple_attendance_rows_and_branch_transfer_same_day(self):
        op_date = date(2026, 10, 11)
        bday_b1 = self._create_business_day(op_date, branch_id=self.branch_1.id)
        bday_b2 = self._create_business_day(op_date, branch_id=self.branch_2.id)

        # Barber checks in twice at Branch 1 and once at Branch 2 on the same operational date
        self._record_attendance(self.barber_1, bday_b1, op_date, check_in_offset_hours=1)
        self._record_attendance(self.barber_1, bday_b1, op_date, check_in_offset_hours=4)
        self._record_attendance(self.barber_1, bday_b2, op_date, check_in_offset_hours=7)

        # Barber produces 900 EGP in Branch 1 and 850 EGP in Branch 2 on the same operational date
        # Combined daily production across branches = 1,750 EGP -> 10% = 175 EGP
        self._create_paid_invoice(bday_b1, [{"barber_id": self.barber_1.id, "price": 900.0}])
        self._create_paid_invoice(bday_b2, [{"barber_id": self.barber_1.id, "price": 850.0}])

        preview = calculate_employee_payroll_preview(self.barber_1, op_date, op_date)

        # Exactly ONE daily wage (200 EGP), NOT 600 EGP!
        self.assertEqual(preview["summary"]["eligible_days_worked"], 1)
        self.assertEqual(preview["summary"]["daily_wages"], 200.0)
        self.assertEqual(len(preview["line_items"]["daily_wages"]), 1)
        self.assertEqual(preview["line_items"]["daily_wages"][0]["attendance_sessions_count"], 3)

        # Combined cross-branch production = 1,750 -> 10% = 175 EGP
        self.assertEqual(preview["summary"]["eligible_service_production"], 1750.0)
        self.assertEqual(preview["summary"]["barber_commissions"], 175.0)
        self.assertEqual(preview["summary"]["net_payable"], 375.0)

    # =========================================================================
    # TEST 8: Missing attendance warning on PAID-invoice day
    # =========================================================================
    def test_08_missing_attendance_warning(self):
        op_date = date(2026, 10, 12)
        bday = self._create_business_day(op_date)
        # NO attendance row created for barber_1 on op_date!
        self._create_paid_invoice(bday, [{"barber_id": self.barber_1.id, "price": 1500.0}])

        preview = calculate_employee_payroll_preview(self.barber_1, op_date, op_date)

        # Do NOT silently create attendance or pay daily wage
        self.assertEqual(preview["summary"]["eligible_days_worked"], 0)
        self.assertEqual(preview["summary"]["daily_wages"], 0.0)
        self.assertEqual(Attendance.query.filter_by(employee_id=self.barber_1.id, date=op_date).count(), 0)

        # Daily production commission is still calculated (1,500 * 5% = 75.00),
        # and the missing attendance day is clearly reported for manager review
        self.assertEqual(preview["summary"]["barber_commissions"], 75.0)
        self.assertEqual(preview["meta"]["missing_attendance_days"], ["2026-10-12"])
        self.assertEqual(preview["barber_compensation"]["missing_attendance_days"], ["2026-10-12"])
        self.assertTrue(preview["barber_compensation"]["daily_breakdown"][0]["missing_attendance_warning"])
        self.assertTrue(any("2026-10-12" in msg for msg in preview["ambiguities"]))

    # =========================================================================
    # TEST 9: Open BusinessDay exclusion from finalizable earnings
    # =========================================================================
    def test_09_open_business_day_excluded_from_finalizable_earnings(self):
        d_closed = date(2026, 10, 13)
        d_open = date(2026, 10, 14)

        bday_closed = self._create_business_day(d_closed, status=BusinessDayStatus.CLOSED)
        self._record_attendance(self.barber_1, bday_closed, d_closed)
        self._create_paid_invoice(bday_closed, [{"barber_id": self.barber_1.id, "price": 1200.0}])

        bday_open = self._create_business_day(d_open, status=BusinessDayStatus.OPEN)
        self._record_attendance(self.barber_1, bday_open, d_open, status=AttendanceStatus.PRESENT)
        self._create_paid_invoice(bday_open, [{"barber_id": self.barber_1.id, "price": 2000.0}])

        preview = calculate_employee_payroll_preview(self.barber_1, d_closed, d_open)

        # Only d_closed (200 wage + 60 comm = 260) is included in finalizable earnings.
        # d_open (200 wage + 200 comm) is excluded while OPEN!
        self.assertEqual(preview["summary"]["eligible_days_worked"], 1)
        self.assertEqual(preview["summary"]["daily_wages"], 200.0)
        self.assertEqual(preview["summary"]["eligible_service_production"], 1200.0)
        self.assertEqual(preview["summary"]["barber_commissions"], 60.0)
        self.assertEqual(preview["summary"]["net_payable"], 260.0)
        self.assertEqual(preview["meta"]["open_business_days_excluded"], ["2026-10-14"])
        self.assertTrue(any("2026-10-14" in msg for msg in preview["ambiguities"]))

    # =========================================================================
    # TEST 10: Monthly bonus thresholds (below 50k, 50k, 60k, 70k)
    # =========================================================================
    def test_10_monthly_bonus_thresholds_non_cumulative(self):
        # Unit-verify exact non-cumulative tier boundaries
        b_49999 = evaluate_monthly_production_bonus(Decimal("49999.99"))
        self.assertEqual(b_49999["bonus_amount"], Decimal("0.00"))
        self.assertEqual(b_49999["current_tier"], "BELOW_50K")
        self.assertEqual(b_49999["remaining_to_next_tier"], Decimal("0.01"))

        b_50k = evaluate_monthly_production_bonus(Decimal("50000.00"))
        self.assertEqual(b_50k["bonus_amount"], Decimal("1000.00"))
        self.assertEqual(b_50k["current_tier"], "TIER_1_50K")
        self.assertEqual(b_50k["remaining_to_next_tier"], Decimal("10000.00"))

        b_59999 = evaluate_monthly_production_bonus(Decimal("59999.99"))
        self.assertEqual(b_59999["bonus_amount"], Decimal("1000.00"))
        self.assertEqual(b_59999["remaining_to_next_tier"], Decimal("0.01"))

        b_60k = evaluate_monthly_production_bonus(Decimal("60000.00"))
        self.assertEqual(b_60k["bonus_amount"], Decimal("1500.00"))
        self.assertEqual(b_60k["current_tier"], "TIER_2_60K")
        self.assertEqual(b_60k["remaining_to_next_tier"], Decimal("10000.00"))

        b_70k = evaluate_monthly_production_bonus(Decimal("70000.00"))
        self.assertEqual(b_70k["bonus_amount"], Decimal("2000.00"))
        self.assertEqual(b_70k["current_tier"], "TIER_3_70K")
        self.assertEqual(b_70k["remaining_to_next_tier"], Decimal("0.00"))
        self.assertIsNone(b_70k["next_tier"])

    # =========================================================================
    # TEST 11: Partial-month settlement without premature bonus
    # =========================================================================
    def test_11_partial_month_settlement_provisional_no_premature_bonus(self):
        # September 2026 (completed past month), settling only Sep 1 to Sep 10
        # Even if barber already achieved 55,000 EGP in the first 10 days,
        # a partial period ending Sep 10 (< Sep 30) must mark the bonus PROVISIONAL (0 payable)
        d_start = date(2026, 9, 1)
        d_mid = date(2026, 9, 10)
        bday = self._create_business_day(d_start)
        self._record_attendance(self.barber_1, bday, d_start)
        self._create_paid_invoice(bday, [{"barber_id": self.barber_1.id, "price": 55000.0}])

        preview = calculate_employee_payroll_preview(self.barber_1, d_start, d_mid)
        mb = preview["barber_compensation"]["monthly_bonus"]

        self.assertEqual(mb["monthly_production"], 55000.0)
        self.assertEqual(mb["current_tier"], "TIER_1_50K")
        self.assertEqual(mb["provisional_bonus_amount"], 1000.0)
        self.assertEqual(mb["payable_bonus_amount"], 0.0)
        self.assertEqual(mb["status"], "PROVISIONAL")
        self.assertEqual(preview["summary"]["monthly_production_bonus"], 0.0)
        self.assertEqual(len(preview["line_items"]["monthly_bonuses"]), 0)

    # =========================================================================
    # TEST 12: Full-month bonus after earlier partial settlements (5/10-day settlements)
    # =========================================================================
    def test_12_full_month_bonus_after_earlier_partial_settlements_and_no_double_pay(self):
        # Month: September 2026 (2026-09-01 to 2026-09-30)
        # Period 1 (Sep 1..10): 20,000 production -> settled & approved
        # Period 2 (Sep 11..20): 22,000 production -> settled & approved
        # Period 3 (Sep 21..30): 20,000 production -> total monthly production = 62,000 (>= 60,000 -> 1,500 EGP bonus)
        d_p1 = date(2026, 9, 5)
        d_p2 = date(2026, 9, 15)
        d_p3 = date(2026, 9, 25)

        b1 = self._create_business_day(d_p1)
        self._record_attendance(self.barber_1, b1, d_p1)
        self._create_paid_invoice(b1, [{"barber_id": self.barber_1.id, "price": 20000.0}])

        b2 = self._create_business_day(d_p2)
        self._record_attendance(self.barber_1, b2, d_p2)
        self._create_paid_invoice(b2, [{"barber_id": self.barber_1.id, "price": 22000.0}])

        b3 = self._create_business_day(d_p3)
        self._record_attendance(self.barber_1, b3, d_p3)
        self._create_paid_invoice(b3, [{"barber_id": self.barber_1.id, "price": 20000.0}])

        # Settle and approve Period 1 (Sep 1..10)
        draft_1 = create_settlement_draft(
            employee_id=self.barber_1.id,
            date_from=date(2026, 9, 1),
            date_to=date(2026, 9, 10),
            user_id=self.admin_user.id,
        )
        approve_settlement(draft_1.id, user_id=self.admin_user.id)
        # Mark draft_1 as fully paid so its remaining_balance is 0 (doesn't carry over unpaid balance)
        draft_1.total_paid = draft_1.net_payable
        draft_1.remaining_balance = Decimal("0.00")
        draft_1.status = SettlementStatus.PAID
        db.session.commit()

        # Settle and approve Period 2 (Sep 11..20)
        draft_2 = create_settlement_draft(
            employee_id=self.barber_1.id,
            date_from=date(2026, 9, 11),
            date_to=date(2026, 9, 20),
            user_id=self.admin_user.id,
        )
        approve_settlement(draft_2.id, user_id=self.admin_user.id)
        draft_2.total_paid = draft_2.net_payable
        draft_2.remaining_balance = Decimal("0.00")
        draft_2.status = SettlementStatus.PAID
        db.session.commit()

        # Now preview Period 3 (Sep 21..30, completing the month!)
        preview_p3 = calculate_employee_payroll_preview(
            self.barber_1, date(2026, 9, 21), date(2026, 9, 30)
        )
        mb = preview_p3["barber_compensation"]["monthly_bonus"]

        # Monthly production includes all 3 periods: 20,000 + 22,000 + 20,000 = 62,000 EGP
        self.assertEqual(mb["monthly_production"], 62000.0)
        self.assertEqual(mb["current_tier"], "TIER_2_60K")
        self.assertEqual(mb["remaining_production_to_next_tier"], 8000.0)
        self.assertEqual(mb["status"], "PAYABLE")
        self.assertEqual(mb["payable_bonus_amount"], 1500.0)
        self.assertEqual(preview_p3["summary"]["monthly_production_bonus"], 1500.0)

        # Period 3 earnings = 200 (1 day wage) + 2,000 (10% of 20,000) + 1,500 (monthly bonus) = 3,700 EGP
        self.assertEqual(preview_p3["summary"]["daily_wages"], 200.0)
        self.assertEqual(preview_p3["summary"]["barber_commissions"], 2000.0)
        self.assertEqual(preview_p3["summary"]["net_payable"], 3700.0)

        # Settle and approve Period 3 (locks BARBER_MONTHLY_BONUS for 202609)
        draft_3 = create_settlement_draft(
            employee_id=self.barber_1.id,
            date_from=date(2026, 9, 21),
            date_to=date(2026, 9, 30),
            user_id=self.admin_user.id,
        )
        approve_settlement(draft_3.id, user_id=self.admin_user.id)
        draft_3.total_paid = draft_3.net_payable
        draft_3.remaining_balance = Decimal("0.00")
        draft_3.status = SettlementStatus.PAID
        db.session.commit()

        # Re-previewing full month Sep 1..30 after all 3 settlements must show 0 payable and ALREADY_SETTLED bonus!
        preview_after = calculate_employee_payroll_preview(
            self.barber_1, date(2026, 9, 1), date(2026, 9, 30)
        )
        self.assertEqual(preview_after["barber_compensation"]["monthly_bonus"]["status"], "ALREADY_SETTLED")
        self.assertEqual(preview_after["summary"]["monthly_production_bonus"], 0.0)
        self.assertEqual(preview_after["summary"]["daily_wages"], 0.0)
        self.assertEqual(preview_after["summary"]["barber_commissions"], 0.0)
        self.assertEqual(preview_after["summary"]["net_payable"], 0.0)

    # =========================================================================
    # TEST 13: Legacy per-service commission compatibility (never double-counted)
    # =========================================================================
    def test_13_legacy_per_service_commission_never_added_to_barber_payroll(self):
        op_date = date(2026, 10, 15)
        bday = self._create_business_day(op_date)
        self._record_attendance(self.barber_1, bday, op_date)

        # Service has barber_commission_percent = 50.0%
        # Barber produces 1,000 EGP (below 1,200 threshold).
        # Legacy per-service engine would have paid 50% = 500 EGP.
        # Under Hassan Ragab Smart Barber Payroll, daily commission MUST be 0.00 EGP (never 500 EGP!).
        inv = self._create_paid_invoice(
            bday,
            [{"barber_id": self.barber_1.id, "price": 1000.0, "barber_pct": 50.0}],
        )
        # Meanwhile, InvoiceItem.barber_commission_percent remains intact at 50.0
        self.assertEqual(inv.invoice_items[0].barber_commission_percent, 50.0)

        preview = calculate_employee_payroll_preview(self.barber_1, op_date, op_date)
        self.assertEqual(preview["summary"]["barber_commissions"], 0.0)
        self.assertEqual(preview["summary"]["daily_wages"], 200.0)
        self.assertEqual(preview["summary"]["net_payable"], 200.0)

    # =========================================================================
    # TEST 14: Cash-paid overtime not double-counted
    # =========================================================================
    def test_14_cash_paid_overtime_not_double_counted(self):
        op_date = date(2026, 10, 16)
        bday = self._create_business_day(op_date)
        self._record_attendance(self.barber_1, bday, op_date)

        # Simulate Mini cashier recording a 150 EGP cash-paid OVERTIME action:
        # Mini creates both an EmployeeOvertime row AND an EmployeeFinancialAction(OVERTIME, is_cash_event=True)
        ot_row = EmployeeOvertime(
            employee_id=self.barber_1.id,
            amount=Decimal("150.00"),
            reason="ساعات إضافية مدفوعة نقداً من الدرج",
            date=op_date,
            created_at=cairo_dt(2026, 10, 16, 18, 0, 0),
        )
        efa_cash_ot = EmployeeFinancialAction(
            employee_id=self.barber_1.id,
            branch_id=self.branch_1.id,
            action_type=EmployeeActionType.OVERTIME,
            amount=Decimal("150.00"),
            is_cash_event=True,
            notes="[Barber One] - ساعات إضافية مدفوعة نقداً من الدرج",
            created_at=cairo_dt(2026, 10, 16, 18, 0, 0),
        )
        # Also test an unpaid overtime (e.g. standalone or is_cash_event=False) of 80 EGP on the same day
        efa_unpaid_ot = EmployeeFinancialAction(
            employee_id=self.barber_1.id,
            branch_id=self.branch_1.id,
            action_type=EmployeeActionType.OVERTIME,
            amount=Decimal("80.00"),
            is_cash_event=False,
            notes="أوفر تايم مستحق التسوية",
            created_at=cairo_dt(2026, 10, 16, 19, 0, 0),
        )
        db.session.add_all([ot_row, efa_cash_ot, efa_unpaid_ot])
        db.session.commit()

        preview = calculate_employee_payroll_preview(self.barber_1, op_date, op_date)

        # The 150 EGP cash-paid overtime MUST NOT be added to payable overtime!
        # Only the 80 EGP unpaid overtime is included.
        self.assertEqual(preview["summary"]["overtime"], 80.0)
        self.assertEqual(len(preview["line_items"]["overtimes"]), 1)
        self.assertEqual(preview["line_items"]["overtimes"][0]["amount"], 80.0)
        self.assertEqual(preview["summary"]["net_payable"], 280.0)  # 200 daily wage + 80 unpaid overtime

    # =========================================================================
    # TEST 15: Existing non-barber payroll unchanged
    # =========================================================================
    def test_15_existing_non_barber_payroll_unchanged(self):
        op_date = date(2026, 10, 17)
        bday = self._create_business_day(op_date)

        # Assistant assists on a 1,000 EGP service (10% assistant commission = 100 EGP)
        # and sells a 400 EGP product (10% product commission = 40 EGP)
        self._create_paid_invoice(
            bday,
            [
                {
                    "item_type": "SERVICE_ITEM",
                    "barber_id": self.barber_1.id,
                    "assistant_id": self.assistant.id,
                    "price": 1000.0,
                    "assistant_pct": 10.0,
                },
                {
                    "item_type": "PRODUCT_ITEM",
                    "assigned_employee_id": self.assistant.id,
                    "price": 400.0,
                    "sales_comm_pct": 10.0,
                    "sales_comm_amt": 40.0,
                },
            ],
        )

        # Record 50 EGP ADVANCE and 20 EGP DEDUCTION for assistant
        db.session.add_all([
            EmployeeFinancialAction(
                employee_id=self.assistant.id,
                branch_id=self.branch_1.id,
                action_type=EmployeeActionType.ADVANCE,
                amount=Decimal("50.00"),
                is_cash_event=True,
                created_at=cairo_dt(2026, 10, 17, 15, 0, 0),
            ),
            EmployeeFinancialAction(
                employee_id=self.assistant.id,
                branch_id=self.branch_1.id,
                action_type=EmployeeActionType.DEDUCTION,
                amount=Decimal("20.00"),
                is_cash_event=False,
                created_at=cairo_dt(2026, 10, 17, 16, 0, 0),
            ),
        ])
        db.session.commit()

        preview = calculate_employee_payroll_preview(self.assistant, op_date, op_date)

        self.assertEqual(preview["meta"]["version"], "v2-calculation-preview")
        self.assertNotIn("barber_compensation", preview)
        self.assertEqual(preview["summary"]["assistant_commissions"], 100.0)
        self.assertEqual(preview["summary"]["product_commissions"], 40.0)
        self.assertEqual(preview["summary"]["gross_commissions"], 140.0)
        self.assertEqual(preview["summary"]["advances"], 50.0)
        self.assertEqual(preview["summary"]["administrative_deductions"], 20.0)
        self.assertEqual(preview["summary"]["total_deductions"], 70.0)
        self.assertEqual(preview["summary"]["net_payable"], 70.0)
        self.assertEqual(preview["fixed_salary_info"]["configured_base_salary"], 3000.0)
        self.assertFalse(preview["fixed_salary_info"]["is_included_in_net"])

    # =========================================================================
    # TEST 16: Phase 2 Performance Studio contract (daily invoices, recommended
    # unsettled window, and daily_wage API validation)
    # =========================================================================
    def test_16_phase2_performance_studio_contract_and_daily_wage_validation(self):
        d1 = date(2026, 10, 20)
        d2 = date(2026, 10, 21)
        b1 = self._create_business_day(d1)
        b2 = self._create_business_day(d2)
        self._record_attendance(self.barber_1, b1, d1)
        self._record_attendance(self.barber_1, b2, d2)

        inv1 = self._create_paid_invoice(
            b1,
            [{"barber_id": self.barber_1.id, "price": 1500.0, "quantity": 1}],
        )
        inv2 = self._create_paid_invoice(
            b2,
            [{"barber_id": self.barber_1.id, "price": 1800.0, "quantity": 1}],
        )

        # Settle day 1 only
        s1 = create_settlement_draft(
            employee_id=self.barber_1.id,
            date_from=d1,
            date_to=d1,
            user_id=self.admin_user.id,
        )
        approve_settlement(s1.id, user_id=self.admin_user.id)

        # Preview across d1..d2: recommended_unsettled_window should start at d2
        preview = calculate_employee_payroll_preview(self.barber_1, d1, d2)
        bc = preview["barber_compensation"]
        self.assertIn("recommended_unsettled_window", bc)
        self.assertEqual(bc["recommended_unsettled_window"]["date_from"], d2.isoformat())
        self.assertEqual(bc["recommended_unsettled_window"]["date_to"], d2.isoformat())
        self.assertTrue(bc["recommended_unsettled_window"]["has_unsettled_days_in_view"])

        # Each day in daily_breakdown includes underlying invoice item details
        by_day = {row["operational_date"]: row for row in bc["daily_breakdown"]}
        self.assertEqual(len(by_day[d1.isoformat()]["invoices"]), 1)
        self.assertEqual(by_day[d1.isoformat()]["invoices"][0]["invoice_number"], inv1.invoice_number)
        self.assertTrue(by_day[d1.isoformat()]["invoices"][0]["is_already_settled"])

        self.assertEqual(len(by_day[d2.isoformat()]["invoices"]), 1)
        self.assertEqual(by_day[d2.isoformat()]["invoices"][0]["invoice_number"], inv2.invoice_number)
        self.assertFalse(by_day[d2.isoformat()]["invoices"][0]["is_already_settled"])

        # Verify employee serialization includes daily_wage without altering base_salary
        emp_dict = self.barber_1.to_dict()
        self.assertEqual(emp_dict["daily_wage"], 200.0)
        self.assertEqual(emp_dict["base_salary"], 0.0)


    def test_two_barbers_can_approve_wages_and_bonuses_for_same_date_and_month(self):
        day = date(2026, 9, 30)
        business_day = self._create_business_day(day)
        for barber in (self.barber_1, self.barber_2):
            self._record_attendance(barber, business_day, day)
        self._create_paid_invoice(business_day, [
            {"barber_id": self.barber_1.id, "price": 55000.0},
            {"barber_id": self.barber_2.id, "price": 65000.0},
        ])

        first = create_settlement_draft(self.barber_1.id, day, day)
        duplicate = create_settlement_draft(self.barber_1.id, day, day)
        second = create_settlement_draft(self.barber_2.id, day, day)
        approve_settlement(first.id, user_id=self.admin_user.id)
        approve_settlement(second.id, user_id=self.admin_user.id)

        for draft, bonus in ((first, Decimal("1000.00")), (second, Decimal("1500.00"))):
            self.assertEqual(draft.status, SettlementStatus.APPROVED)
            amounts = {item.item_type: item.allocated_amount for item in draft.allocated_items}
            self.assertEqual(amounts["BARBER_DAILY_WAGE"], draft.employee.daily_wage)
            self.assertEqual(amounts["BARBER_MONTHLY_BONUS"], bonus)
        with self.assertRaises(SettlementConflictError):
            approve_settlement(duplicate.id, user_id=self.admin_user.id)
        db.session.rollback()
        preview = calculate_employee_payroll_preview(self.barber_1, day, day)
        self.assertEqual(preview["line_items"]["daily_wages"], [])
        self.assertEqual(preview["line_items"]["monthly_bonuses"], [])

    def test_duplicate_bonus_conflicts_when_draft_has_no_other_sources(self):
        production_day, month_end = date(2026, 9, 10), date(2026, 9, 30)
        business_day = self._create_business_day(production_day)
        self._record_attendance(self.barber_1, business_day, production_day)
        self._create_paid_invoice(business_day, [{"barber_id": self.barber_1.id, "price": 55000.0}])
        wages = create_settlement_draft(self.barber_1.id, production_day, production_day)
        approve_settlement(wages.id, user_id=self.admin_user.id)

        first = create_settlement_draft(self.barber_1.id, month_end, month_end)
        duplicate = create_settlement_draft(self.barber_1.id, month_end, month_end)
        self.assertEqual([item.item_type for item in duplicate.allocated_items], ["BARBER_MONTHLY_BONUS"])
        approve_settlement(first.id, user_id=self.admin_user.id)
        with self.assertRaisesRegex(SettlementConflictError, "BARBER_MONTHLY_BONUS:2026-09"):
            approve_settlement(duplicate.id, user_id=self.admin_user.id)

    def test_forged_wage_rejected_on_create_and_update(self):
        day = date(2026, 9, 10)
        self._record_attendance(self.barber_1, self._create_business_day(day), day)
        for supplied in (0, 400, "NaN"):
            with self.subTest(supplied=supplied), self.assertRaisesRegex(
                SettlementValidationError, "server-calculated amount"
            ):
                create_settlement_draft(self.barber_1.id, day, day, base_salary_allocated=supplied)

        draft = create_settlement_draft(self.barber_1.id, day, day, base_salary_allocated=200)
        with self.assertRaisesRegex(SettlementValidationError, "server-calculated amount"):
            update_settlement_draft(draft.id, base_salary_allocated=400)
        db.session.rollback()
        updated = update_settlement_draft(draft.id, base_salary_allocated=200, notes="Reviewed")
        self.assertEqual(updated.base_salary_allocated, Decimal("200.00"))
        self.assertEqual(updated.net_payable, Decimal("200.00"))
        self.assertEqual(updated.notes, "Reviewed")

    def test_corrupt_draft_cannot_be_updated_or_approved(self):
        day = date(2026, 9, 10)
        self._record_attendance(self.barber_1, self._create_business_day(day), day)
        draft = create_settlement_draft(self.barber_1.id, day, day)
        draft.base_salary_allocated = Decimal("400.00")
        db.session.commit()

        with self.assertRaisesRegex(SettlementConflictError, "Draft daily wages"):
            update_settlement_draft(draft.id, base_salary_allocated=200)
        db.session.rollback()
        with self.assertRaisesRegex(SettlementConflictError, "Draft daily wages"):
            approve_settlement(draft.id, user_id=self.admin_user.id)
        db.session.rollback()
        self.assertEqual(draft.status, SettlementStatus.DRAFT)
        self.assertEqual(draft.base_salary_allocated, Decimal("400.00"))

        draft.base_salary_allocated = Decimal("200.00")
        draft.net_payable = Decimal("400.00")
        db.session.commit()
        with self.assertRaisesRegex(SettlementConflictError, "payable balance"):
            approve_settlement(draft.id, user_id=self.admin_user.id)

    def test_stale_draft_when_wage_or_attendance_changes(self):
        day = date(2026, 9, 10)
        attendance = self._record_attendance(self.barber_1, self._create_business_day(day), day)
        draft = create_settlement_draft(self.barber_1.id, day, day)
        self.barber_1.daily_wage = Decimal("250.00")
        db.session.commit()
        with self.assertRaisesRegex(SettlementConflictError, "Draft daily wages"):
            approve_settlement(draft.id, user_id=self.admin_user.id)
        db.session.rollback()

        self.barber_1.daily_wage = Decimal("200.00")
        db.session.delete(attendance)
        db.session.commit()
        with self.assertRaisesRegex(SettlementConflictError, "Draft daily wages"):
            update_settlement_draft(draft.id, notes="Reviewed")
        db.session.rollback()
        with self.assertRaisesRegex(SettlementConflictError, "Draft daily wages"):
            approve_settlement(draft.id, user_id=self.admin_user.id)

    def test_month_end_cutoff_and_open_business_day_in_another_branch(self):
        start, end = date(2026, 9, 1), date(2026, 9, 30)
        business_day = self._create_business_day(start)
        self._create_paid_invoice(business_day, [{"barber_id": self.barber_1.id, "price": 55000.0}])
        calculation_clock = "app.services.payroll_calculation_service.datetime"
        with patch(calculation_clock, wraps=datetime) as clock:
            clock.now.return_value = cairo_dt(2026, 9, 30, 23, 59)
            preview = calculate_employee_payroll_preview(self.barber_1, start, end)
            self.assertEqual(preview["line_items"]["monthly_bonuses"], [])

            clock.now.return_value = cairo_dt(2026, 10, 1, 0, 0)
            open_day = self._create_business_day(
                end, branch_id=self.branch_2.id, status=BusinessDayStatus.OPEN
            )
            preview = calculate_employee_payroll_preview(self.barber_1, start, end)
            self.assertEqual(preview["line_items"]["monthly_bonuses"], [])
            self.assertTrue(preview["barber_compensation"]["monthly_bonus"]["has_open_business_days_in_month"])

            open_day.status = BusinessDayStatus.CLOSED
            db.session.flush()
            preview = calculate_employee_payroll_preview(self.barber_1, start, end)
            self.assertEqual(preview["summary"]["monthly_production_bonus"], 1000.0)

    def test_custom_range_pays_all_completed_months_and_excludes_partial_end_month(self):
        start, end = date(2026, 8, 25), date(2026, 10, 10)
        for day, production in (
            (date(2026, 8, 10), 55000.0),
            (date(2026, 9, 12), 65000.0),
            (date(2026, 10, 5), 75000.0),
        ):
            business_day = self._create_business_day(day)
            self._create_paid_invoice(business_day, [{"barber_id": self.barber_1.id, "price": production}])

        draft = create_settlement_draft(self.barber_1.id, start, end)
        approved = approve_settlement(draft.id, user_id=self.admin_user.id)
        bonuses = {
            item.source_reference: item.allocated_amount for item in approved.allocated_items
            if item.item_type == "BARBER_MONTHLY_BONUS"
        }
        self.assertEqual(bonuses, {
            "BARBER_MONTHLY_BONUS:2026-08": Decimal("1000.00"),
            "BARBER_MONTHLY_BONUS:2026-09": Decimal("1500.00"),
        })
        self.assertEqual(approved.net_payable, Decimal("16500.00"))
        repeat = calculate_employee_payroll_preview(self.barber_1, start, end)
        self.assertEqual(repeat["line_items"]["monthly_bonuses"], [])

    def test_non_barber_draft_keeps_manual_base_salary_workflow(self):
        day = date(2026, 9, 10)
        draft = create_settlement_draft(self.cashier.id, day, day, base_salary_allocated=300)
        self.assertEqual(draft.net_payable, Decimal("300.00"))
        updated = update_settlement_draft(draft.id, base_salary_allocated=450)
        self.assertEqual(updated.net_payable, Decimal("450.00"))
        approved = approve_settlement(draft.id, user_id=self.admin_user.id)
        self.assertEqual(approved.base_salary_allocated, Decimal("450.00"))
        self.assertEqual(approved.net_payable, Decimal("450.00"))


    def _overtime_record(self, amount, day, created_at, reason):
        record = EmployeeOvertime(
            employee_id=self.barber_1.id, amount=amount, date=day,
            created_at=created_at, reason=reason,
        )
        db.session.add(record)
        return record

    def _financial_action(self, action_type, amount, created_at, *, cash=False, notes=None):
        action = EmployeeFinancialAction(
            employee_id=self.barber_1.id, branch_id=self.branch_1.id, action_type=action_type,
            amount=amount, created_at=created_at, is_cash_event=cash, notes=notes,
        )
        db.session.add(action)
        return action

    def test_paired_unpaid_overtime_is_payable_once_across_overlapping_periods(self):
        day = date(2026, 10, 16)
        recorded = cairo_dt(2026, 10, 16, 18)
        self._record_attendance(self.barber_1, self._create_business_day(day), day)
        self._overtime_record(150, day, recorded, "Closing inventory")
        action = self._financial_action(
            EmployeeActionType.OVERTIME, 150, recorded + timedelta(seconds=5), notes="Closing inventory"
        )
        db.session.commit()

        preview = calculate_employee_payroll_preview(self.barber_1, day, day)
        self.assertEqual(preview["summary"]["net_payable"], 350)
        self.assertEqual(len(preview["line_items"]["overtimes"]), 1)
        draft = create_settlement_draft(self.barber_1.id, day, day)
        approved = approve_settlement(draft.id, self.admin_user.id)
        self.assertEqual(approved.net_payable, Decimal("350.00"))
        self.assertIn(("OVERTIME", action.id), {(item.item_type, item.source_item_id) for item in approved.allocated_items})

        for end in (day, day + timedelta(days=1)):
            preview = calculate_employee_payroll_preview(self.barber_1, day - timedelta(days=1), end)
            self.assertEqual(preview["summary"]["overtime"], 0)
            self.assertEqual(preview["summary"]["carried_balance_applied"], 350)
            self.assertEqual(preview["summary"]["net_payable"], 350)

    def test_historical_employee_overtime_lock_also_excludes_linked_action(self):
        day = date(2026, 10, 16)
        recorded = cairo_dt(2026, 10, 16, 18)
        row = self._overtime_record(150, day, recorded, "Closing inventory")
        db.session.commit()
        draft = create_settlement_draft(self.barber_1.id, day, day)
        approve_settlement(draft.id, self.admin_user.id)
        self.assertEqual(
            [(item.item_type, item.source_item_id) for item in draft.allocated_items],
            [("EMPLOYEE_OVERTIME", row.id)],
        )
        self._financial_action(
            EmployeeActionType.OVERTIME, 150, recorded + timedelta(seconds=5), notes="Closing inventory"
        )
        db.session.commit()
        preview = calculate_employee_payroll_preview(self.barber_1, day, day)
        self.assertEqual(preview["summary"]["overtime"], 0)
        self.assertEqual(preview["summary"]["net_payable"], 150)

    def test_cash_paid_overtime_is_excluded_across_cairo_midnight(self):
        day = date(2026, 10, 16)
        self._overtime_record(150, day, cairo_dt(2026, 10, 16, 23, 59, 58), "Closing inventory")
        self._financial_action(
            EmployeeActionType.OVERTIME, 150, cairo_dt(2026, 10, 17, 0, 0, 4),
            cash=True, notes="[Barber One] - Closing inventory",
        )
        db.session.commit()
        for start, end in ((day, day), (day, day + timedelta(days=1)), (day + timedelta(days=1), day + timedelta(days=1))):
            preview = calculate_employee_payroll_preview(self.barber_1, start, end)
            self.assertEqual(preview["summary"]["overtime"], 0)
            self.assertEqual(preview["meta"]["overtime_ambiguities"], [])

    def test_same_day_same_amount_independent_overtime_remains_payable(self):
        day = date(2026, 10, 16)
        self._overtime_record(150, day, cairo_dt(2026, 10, 16, 14), "Stock count")
        self._overtime_record(150, day, cairo_dt(2026, 10, 16, 18), "أوفر تايم")
        self._financial_action(
            EmployeeActionType.OVERTIME, 150, cairo_dt(2026, 10, 16, 18, 0, 5),
            cash=True, notes="[Barber One]",
        )
        db.session.commit()
        preview = calculate_employee_payroll_preview(self.barber_1, day, day)
        self.assertEqual(preview["summary"]["overtime"], 150)
        self.assertEqual([item["reason"] for item in preview["line_items"]["overtimes"]], ["Stock count"])
        self.assertEqual(preview["meta"]["overtime_ambiguities"], [])

    def test_ambiguous_historical_overtime_blocks_approval(self):
        day = date(2026, 10, 16)
        self._overtime_record(150, day, cairo_dt(2026, 10, 16, 14), "أوفر تايم")
        self._financial_action(
            EmployeeActionType.OVERTIME, 150, cairo_dt(2026, 10, 17, 9),
            cash=True, notes="[Barber One]",
        )
        stand_alone = self._overtime_record(80, day, cairo_dt(2026, 10, 16, 20), "Stock count")
        db.session.commit()
        preview = calculate_employee_payroll_preview(self.barber_1, day, day)
        self.assertTrue(preview["meta"]["overtime_ambiguities"])
        self.assertIn("مراجعة يدوية", preview["ambiguities"][0])
        self.assertEqual(preview["summary"]["overtime"], 80)
        self.assertEqual(preview["line_items"]["overtimes"][0]["source_id"], f"EMPLOYEE_OVERTIME:{stand_alone.id}")
        draft = create_settlement_draft(self.barber_1.id, day, day)
        with self.assertRaisesRegex(SettlementConflictError, "الوقت الإضافي"):
            approve_settlement(draft.id, self.admin_user.id)
        db.session.rollback()
        self.assertEqual(draft.status, SettlementStatus.DRAFT)

    def test_multiple_plausible_cash_matches_are_held_without_choosing_a_row(self):
        day = date(2026, 10, 16)
        recorded = cairo_dt(2026, 10, 16, 18)
        self._overtime_record(150, day, recorded, "Closing inventory")
        self._overtime_record(150, day, recorded + timedelta(seconds=1), "Closing inventory")
        self._financial_action(
            EmployeeActionType.OVERTIME, 150, recorded + timedelta(seconds=5),
            cash=True, notes="[Barber One] - Closing inventory",
        )
        db.session.commit()
        preview = calculate_employee_payroll_preview(self.barber_1, day, day)
        self.assertEqual(len(preview["meta"]["overtime_ambiguities"]), 2)
        self.assertEqual(preview["line_items"]["overtimes"], [])

    def test_absorbed_settlement_cancellation_is_blocked_and_sources_stay_locked(self):
        day = date(2026, 10, 16)
        self._record_attendance(self.barber_1, self._create_business_day(day), day)
        recorded = cairo_dt(2026, 10, 16, 18)
        self._financial_action(EmployeeActionType.ADVANCE, 40, recorded, cash=True)
        self._financial_action(EmployeeActionType.DEDUCTION, 10, recorded)
        db.session.commit()
        first = create_settlement_draft(self.barber_1.id, day, day)
        approve_settlement(first.id, self.admin_user.id)
        self.assertEqual(first.net_payable, Decimal("150.00"))

        next_day = day + timedelta(days=1)
        newer = create_settlement_draft(self.barber_1.id, next_day, next_day)
        approve_settlement(newer.id, self.admin_user.id)
        self.assertEqual(newer.carried_balance_applied, Decimal("150.00"))
        with self.assertRaisesRegex(SettlementConflictError, newer.settlement_number):
            cancel_settlement(first.id, "Requested", self.admin_user.id)
        db.session.rollback()

        from app.api import admin

        with self.app.test_request_context(method="POST", json={"reason": "Requested"}):
            g.current_user = self.admin_user
            with patch.object(admin, "resolve_branch_scope"):
                response, status = unwrap(admin.cancel_settlement_route)(first.id)
            self.assertEqual(status, 409)
            self.assertEqual(response.json["code"], "SETTLEMENT_ABSORBED")
            self.assertIn("رصيدها مرحّل", response.json["message"])
        db.session.rollback()
        self.assertEqual(first.status, SettlementStatus.APPROVED)
        preview = calculate_employee_payroll_preview(self.barber_1, day, next_day)
        self.assertEqual(preview["summary"]["advances"], 0)
        self.assertEqual(preview["summary"]["administrative_deductions"], 0)
        self.assertEqual(preview["summary"]["net_payable"], 150)

        cancelled = cancel_settlement(newer.id, "Requested", self.admin_user.id)
        self.assertEqual(cancelled.status, SettlementStatus.CANCELLED)
        cancel_settlement(first.id, "Requested", self.admin_user.id)
        preview = calculate_employee_payroll_preview(self.barber_1, day, next_day)
        self.assertEqual(preview["summary"]["advances"], 40)
        self.assertEqual(preview["summary"]["administrative_deductions"], 10)
        self.assertEqual(preview["summary"]["carried_balance_applied"], 0)
        self.assertEqual(preview["summary"]["net_payable"], 150)


if __name__ == "__main__":
    unittest.main()
