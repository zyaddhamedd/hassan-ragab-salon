"""Phase A settlement payment tests. Uses disposable databases only."""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from inspect import unwrap
from threading import Barrier, Event
from unittest import TestCase
from unittest.mock import patch

from flask import g
from sqlalchemy import event, func

import test_hr_smart_barber_payroll as fixtures
from app.models.business_day import BusinessDay, BusinessDayStatus
from app.models.expense import Expense
from app.models.expense_category import ExpenseCategory
from app.models.payroll_settlement import PayrollSettlement, SettlementPayment, SettlementStatus
from app.models.user import UserRole
from app.services.financial_service import calculate_expenses
from app.services.payroll_settlement_service import (
    SETTLEMENT_DISBURSEMENT_CODE, SettlementConflictError, SettlementValidationError,
    approve_settlement, cancel_settlement, create_settlement_draft, get_settlement_by_id, pay_settlement,
)

db = fixtures.db


class SettlementPaymentTests(TestCase):
    _create_business_day = fixtures.HassanRagabSmartBarberPayrollTests._create_business_day
    _record_attendance = fixtures.HassanRagabSmartBarberPayrollTests._record_attendance
    _create_paid_invoice = fixtures.HassanRagabSmartBarberPayrollTests._create_paid_invoice
    day = fixtures.date(2026, 10, 16)

    def setUp(self):
        fixtures.HassanRagabSmartBarberPayrollTests.setUp(self)
        db.session.add(ExpenseCategory(
            code=SETTLEMENT_DISBURSEMENT_CODE, name="Settlement disbursement", is_active=False,
        ))
        db.session.commit()

    def wage_draft(self, *, start=None, end=None):
        day = start or self.day
        business_day = self._create_business_day(day)
        self._record_attendance(self.barber_1, business_day, day)
        return create_settlement_draft(self.barber_1.id, day, end or day)

    def drawer(self, *, branch=None):
        day = self._create_business_day(
            self.day + fixtures.timedelta(days=1), branch_id=(branch or self.branch_2).id,
            status=BusinessDayStatus.OPEN,
        )
        db.session.commit()
        return day

    def operation(self, amount=200, **overrides):
        return {
            "user_id": self.admin_user.id, "expected_amount": amount, "payment_method": "INSTAPAY",
            "funding_source": "MANAGEMENT_EXTERNAL", "paying_branch_id": None,
            "acknowledged": True, "idempotency_key": "payment-test", **overrides,
        }

    def drawer_operation(self, day):
        return self.operation(payment_method="CASH", funding_source="BRANCH_DRAWER", paying_branch_id=day.branch_id)

    def test_external_full_payment_and_replay_keep_sources_locked(self):
        draft = self.wage_draft()
        approve_settlement(draft.id, self.admin_user.id)
        operation = self.operation()
        first = pay_settlement(draft.id, **operation)
        same = pay_settlement(draft.id, **operation)
        self.assertEqual(first.id, same.id)
        self.assertEqual(SettlementPayment.query.count(), 1)
        self.assertEqual(Expense.query.count(), 0)
        self.assertEqual(draft.status, SettlementStatus.PAID)
        self.assertEqual((draft.total_paid, draft.remaining_balance), (Decimal("200"), Decimal("0")))
        preview = fixtures.calculate_employee_payroll_preview(self.barber_1, self.day, self.day)
        self.assertEqual((preview["summary"]["carried_balance_applied"], preview["summary"]["daily_wages"]), (0, 0))
        self.assertEqual(len(draft.allocated_items), 1)

    def test_receipt_snapshot_survives_employee_edits_and_replay(self):
        draft = self.wage_draft()
        original_name = self.barber_1.full_name
        payment = pay_settlement(draft.id, **self.operation())
        self.barber_1.full_name = "Updated name"
        self.barber_1.daily_wage = Decimal("900")
        db.session.commit()

        replayed = pay_settlement(draft.id, **self.operation())
        detail = get_settlement_by_id(draft.id)
        self.assertEqual(detail["employee_name"], "Updated name")
        self.assertEqual(detail["payments"], [replayed.to_dict()])
        self.assertEqual(replayed.id, payment.id)
        self.assertEqual(replayed.receipt_employee_name, original_name)
        self.assertEqual(replayed.receipt_remaining_balance, Decimal("0"))
        self.assertEqual(detail["summary"]["base_salary_allocated"], 200)

    def test_drawer_payment_posts_once_to_open_business_day(self):
        draft = self.wage_draft()
        drawer_day = self.drawer()
        operation = self.drawer_operation(drawer_day)
        payment = pay_settlement(draft.id, **operation)
        self.assertEqual(pay_settlement(draft.id, **operation).id, payment.id)
        self.assertEqual(draft.status, SettlementStatus.PAID)
        self.assertIsNotNone(draft.approved_at)
        expense = db.session.get(Expense, payment.treasury_expense_id)
        self.assertEqual((expense.business_day_id, expense.branch_id), (drawer_day.id, drawer_day.branch_id))
        self.assertTrue(expense.is_cash_event)
        self.assertFalse(expense.is_business_expense)
        self.assertEqual(Expense.query.count(), 1)
        cash_out = db.session.query(func.sum(Expense.amount)).filter(
            Expense.business_day_id == drawer_day.id, Expense.is_cash_event.is_(True),
        ).scalar()
        self.assertEqual(cash_out, Decimal("200"))
        self.assertEqual(calculate_expenses(expense.expense_date, expense.expense_date, expense.branch_id), 0)

    def test_drawer_closed_does_not_approve_or_post(self):
        draft = self.wage_draft()
        drawer_day = self.drawer()
        drawer_day.status = BusinessDayStatus.CLOSED
        db.session.commit()
        with self.assertRaisesRegex(SettlementConflictError, "يوم عمل مفتوح"):
            pay_settlement(draft.id, **self.drawer_operation(drawer_day))
        self.assertEqual(draft.status, SettlementStatus.DRAFT)
        self.assertEqual((SettlementPayment.query.count(), Expense.query.count()), (0, 0))

    def test_failure_after_expense_flush_rolls_back_everything(self):
        draft = self.wage_draft()
        drawer_day = self.drawer()
        add = db.session.add

        def fail_when_adding_payment(row):
            if isinstance(row, SettlementPayment):
                self.assertEqual(Expense.query.count(), 1)
                raise RuntimeError("injected payment failure")
            return add(row)

        with patch.object(db.session, "add", side_effect=fail_when_adding_payment):
            with self.assertRaisesRegex(RuntimeError, "injected"):
                pay_settlement(draft.id, **self.drawer_operation(drawer_day))
        self.assertEqual((SettlementPayment.query.count(), Expense.query.count()), (0, 0))
        self.assertEqual((draft.status, draft.approved_at, draft.total_paid, draft.remaining_balance),
                         (SettlementStatus.DRAFT, None, Decimal("0"), Decimal("200")))

    def test_key_rejects_changed_amount_method_source_branch_and_settlement(self):
        first = self.wage_draft()
        drawer_day = self.drawer()
        other_branch_day = self.drawer(branch=self.branch_1)
        pay_settlement(first.id, **self.drawer_operation(drawer_day))
        second = self.wage_draft(start=self.day + fixtures.timedelta(days=2))
        changed = [
            (first.id, {**self.drawer_operation(drawer_day), "expected_amount": 201}),
            (first.id, {**self.drawer_operation(drawer_day), "payment_method": "INSTAPAY"}),
            (first.id, {**self.drawer_operation(drawer_day), "funding_source": "MANAGEMENT_EXTERNAL"}),
            (first.id, self.drawer_operation(other_branch_day)),
            (first.id, self.operation(payment_method="CASH")),
            (second.id, self.drawer_operation(drawer_day)),
        ]
        for settlement_id, operation in changed:
            with self.subTest(settlement_id=settlement_id, operation=operation), self.assertRaises(SettlementConflictError):
                pay_settlement(settlement_id, **operation)
        external = pay_settlement(second.id, **self.operation(idempotency_key="another-key"))
        with self.assertRaises(SettlementConflictError):
            pay_settlement(second.id, **self.operation(idempotency_key=external.idempotency_key, payment_method="BANK_TRANSFER"))

    def test_absorbed_and_historical_partial_close_with_zero_carry(self):
        first = self.wage_draft()
        approve_settlement(first.id, self.admin_user.id)
        second_day = self.day + fixtures.timedelta(days=1)
        successor = self.wage_draft(start=second_day)
        approve_settlement(successor.id, self.admin_user.id)
        self.assertEqual(successor.carried_balance_applied, Decimal("200"))
        with self.assertRaisesRegex(SettlementConflictError, "مرحّل"):
            pay_settlement(first.id, **self.operation())
        # Simulate a preexisting partial disbursement with legacy nullable funding fields.
        db.session.add(SettlementPayment(
            settlement_id=successor.id, amount=Decimal("70"), payment_method="CASH",
            idempotency_key="legacy-partial", paid_by=self.admin_user.id,
        ))
        successor.status = SettlementStatus.PARTIALLY_PAID
        successor.total_paid = Decimal("70")
        successor.remaining_balance = Decimal("330")
        db.session.commit()
        final_payment = pay_settlement(successor.id, **self.operation(amount=330))
        history = {payment["idempotency_key"]: payment for payment in get_settlement_by_id(successor.id)["payments"]}
        self.assertEqual(history["legacy-partial"]["amount"], 70)
        self.assertIsNone(history["legacy-partial"]["receipt_employee_name"])
        self.assertIsNone(history["legacy-partial"]["receipt_remaining_balance"])
        self.assertEqual(final_payment.receipt_remaining_balance, Decimal("0"))
        preview = fixtures.calculate_employee_payroll_preview(self.barber_1, self.day, second_day)
        self.assertEqual(preview["summary"]["carried_balance_applied"], 0)
        self.assertEqual(preview["summary"]["net_payable"], 0)
        self.assertEqual(first.remaining_balance, Decimal("200"))
        self.assertEqual(first.to_dict()["summary"]["effective_remaining_balance"], 0)
        self.assertEqual(successor.total_paid, Decimal("400"))
        self.assertEqual(SettlementPayment.query.count(), 2)

    def test_invalid_balances_statuses_and_missing_acknowledgment(self):
        zero = create_settlement_draft(self.barber_1.id, self.day, self.day)
        with self.assertRaises(SettlementConflictError):
            pay_settlement(zero.id, **self.operation())
        draft = self.wage_draft()
        with self.assertRaises(SettlementValidationError):
            pay_settlement(draft.id, **self.operation(acknowledged=False))
        with self.assertRaises(SettlementConflictError):
            pay_settlement(draft.id, **self.operation(amount=201))
        cancel_settlement(draft.id, "Cancelled", self.admin_user.id)
        with self.assertRaises(SettlementConflictError):
            pay_settlement(draft.id, **self.operation())
        negative = create_settlement_draft(self.barber_1.id, self.day, self.day, adjustments=[
            {"amount": 250, "reason": "Test negative", "is_addition": False}
        ])
        self.assertLess(negative.net_payable, 0)
        with self.assertRaises(SettlementConflictError):
            pay_settlement(negative.id, **self.operation())
        paid = create_settlement_draft(self.barber_1.id, self.day, self.day)
        pay_settlement(paid.id, **self.operation())
        with self.assertRaises(SettlementConflictError):
            pay_settlement(paid.id, **self.operation(idempotency_key="different"))

    def test_saved_bonus_breakdown_excludes_bonus_from_production_commission(self):
        end = fixtures.date(2026, 10, 31)
        day = self._create_business_day(self.day)
        self._create_paid_invoice(day, [{"barber_id": self.barber_1.id, "price": 50000}])
        draft = create_settlement_draft(self.barber_1.id, self.day, end)
        approve_settlement(draft.id, self.admin_user.id)
        summary = get_settlement_by_id(draft.id)["summary"]
        self.assertEqual(summary["daily_production_commissions"], 5000)
        self.assertEqual(summary["monthly_production_bonus"], 1000)
        self.assertEqual(summary["net_payable"], 6000)
        self.assertEqual(draft.total_barber_commission, Decimal("6000"))

    def test_inconsistent_historical_partial_cannot_be_paid(self):
        draft = self.wage_draft()
        approve_settlement(draft.id, self.admin_user.id)
        draft.status = SettlementStatus.PARTIALLY_PAID
        draft.total_paid = Decimal("70")
        draft.remaining_balance = Decimal("130")
        db.session.commit()
        with self.assertRaisesRegex(SettlementConflictError, "سجل الصرف السابق"):
            pay_settlement(draft.id, **self.operation(amount=130))
        self.assertEqual(draft.remaining_balance, Decimal("130"))
        self.assertEqual(SettlementPayment.query.count(), 0)

    def test_payment_route_denies_unauthorized_roles_and_branch_scopes(self):
        from app.api import admin

        draft = self.wage_draft()
        body = {k: v for k, v in self.operation().items() if k not in {"user_id", "idempotency_key"}}
        route = unwrap(admin.pay_settlement_route)
        for role in (UserRole.CASHIER, UserRole.BRANCH_MANAGER):
            with self.app.test_request_context(method="POST", json=body):
                g.current_user = fixtures.User(role=role)
                _, status = route(draft.id)
                self.assertEqual(status, 403)
        with self.app.test_request_context(method="POST", json=body):
            g.current_user = self.admin_user
            with patch.object(admin, "resolve_branch_scope", return_value=[]):
                _, status = route(draft.id)
                self.assertEqual(status, 403)
        drawer_day = self.drawer()
        body.update(paying_branch_id=drawer_day.branch_id, payment_method="CASH", funding_source="BRANCH_DRAWER")
        with self.app.test_request_context(method="POST", json=body):
            g.current_user = self.admin_user
            with patch.object(admin, "resolve_branch_scope", side_effect=([draft.branch_id], [])):
                _, status = route(draft.id)
                self.assertEqual(status, 403)
        self.assertEqual(SettlementPayment.query.count(), 0)

    def test_two_concurrent_admin_payments_only_record_one(self):
        if db.engine.dialect.name != "postgresql":
            self.skipTest("Requires PostgreSQL row locks")
        draft_id = self.wage_draft().id
        other_admin = fixtures.User(
            full_name="Second Admin", email="second@test.invalid", password_hash="!test", role=UserRole.EXEC_ADMIN,
        )
        db.session.add(other_admin)
        db.session.commit()
        operations = [self.operation(idempotency_key="second-operator", user_id=other_admin.id), self.operation()]
        db.session.remove()
        start = Barrier(2)

        def work(operation):
            with self.app.app_context():
                start.wait(timeout=5)
                try:
                    pay_settlement(draft_id, **operation)
                    return "paid"
                except SettlementConflictError:
                    return "conflict"

        with ThreadPoolExecutor(2) as executor:
            self.assertCountEqual(executor.map(work, operations), ["paid", "conflict"])
        self.assertEqual(SettlementPayment.query.count(), 1)
        self.assertEqual(db.session.get(PayrollSettlement, draft_id).remaining_balance, 0)

    def test_concurrent_drawer_closure_wins_and_rolls_back_payment(self):
        if db.engine.dialect.name != "postgresql":
            self.skipTest("Requires PostgreSQL row locks")
        draft_id = self.wage_draft().id
        drawer_day = self.drawer()
        day_id = drawer_day.id
        operation = self.drawer_operation(drawer_day)
        db.session.remove()
        locked_day = db.session.get(BusinessDay, day_id, with_for_update=True)
        attempted_lock = Event()
        engine = db.engine

        def observe_lock(conn, cursor, statement, parameters, context, executemany):
            if "FROM business_days" in statement and "FOR UPDATE" in statement:
                attempted_lock.set()

        def worker():
            with self.app.app_context():
                with self.assertRaisesRegex(SettlementConflictError, "يوم عمل مفتوح"):
                    pay_settlement(draft_id, **operation)

        event.listen(engine, "before_cursor_execute", observe_lock)
        try:
            with ThreadPoolExecutor(1) as executor:
                future = executor.submit(worker)
                try:
                    self.assertTrue(attempted_lock.wait(timeout=5))
                    self.assertFalse(future.done())
                    locked_day.status = BusinessDayStatus.CLOSED
                    db.session.commit()
                finally:
                    db.session.rollback()
                future.result(timeout=5)
        finally:
            event.remove(engine, "before_cursor_execute", observe_lock)
        self.assertEqual((SettlementPayment.query.count(), Expense.query.count()), (0, 0))
        self.assertEqual(db.session.get(PayrollSettlement, draft_id).status, SettlementStatus.DRAFT)
