import assert from 'node:assert/strict';
import test from 'node:test';
import { normalizeEgyptianMobile, settlementReceipt, settlementWhatsAppMessage } from './settlementReceiptData.ts';

const record = {
  id: 9, status: 'PAID', employee_name: 'اسم جديد', settlement_number: 'ST-9',
  date_from: '2026-10-01', date_to: '2026-10-31',
  allocated_items: [{ item_type: 'BARBER_DAILY_WAGE', source_item_id: 20261015, allocated_amount: 200 }],
  summary: {
    base_salary_allocated: 200, daily_production_commissions: 200.55, monthly_production_bonus: 500,
    total_assistant_commission: 0, total_product_commission: 0, total_overtime: 20,
    total_manual_additions: 0, total_gross_earnings: 920.55, total_advances: 30,
    total_commission_withdrawals: 20, total_administrative_deductions: 10, total_manual_deductions: 0,
    total_deductions: 60, carried_balance_applied: 100, net_payable: 960.55, remaining_balance: 0,
  },
  payments: [{
    id: 14, settlement_id: 9, payment_reference: 'PAY-14', amount: 560.55, payment_method: 'INSTAPAY',
    funding_source: 'MANAGEMENT_EXTERNAL', receipt_employee_name: 'كريم منصور', receipt_remaining_balance: 0,
    paid_at: '2026-11-02T23:30:00+00:00', is_reversed: false,
  }],
};

test('receipt uses each recorded figure once and formats payment time in Cairo', () => {
  const receipt = settlementReceipt(record, 14);
  assert.equal(receipt.payment.payment_reference, 'PAY-14');
  assert.equal(receipt.payment.funding_source, 'MANAGEMENT_EXTERNAL');
  assert.equal(receipt.payment.amount, 560.55);
  assert.equal(receipt.employeeName, 'كريم منصور');
  assert.equal(receipt.attendance, 1);
  assert.equal(receipt.balance, 0);
  assert.equal(receipt.earlierPaid, 400);
  assert.equal(receipt.reconciles, true);
  assert.deepEqual(receipt.earnings.filter(([label]) => label.includes('مكافأة')), [['مكافأة الإنتاج الشهرية', 500]]);
  assert.match(receipt.paidDate, /[3٣]/);
  assert.match(settlementWhatsAppMessage(record, receipt), /ST-9[\s\S]+PAY-14[\s\S]+560\.55[\s\S]+الدفعة: 0/);
});

test('unpaid, missing, mismatched and reversed payment records cannot produce a receipt', () => {
  assert.equal(settlementReceipt({ ...record, status: 'APPROVED' }, 14), null);
  assert.equal(settlementReceipt(record, 15), null);
  for (const change of [{ is_reversed: true }, { settlement_id: 8 }, { amount: 0 }]) {
    assert.equal(settlementReceipt({ ...record, payments: [{ ...record.payments[0], ...change }] }, 14), null);
  }
});

test('earlier receipt remains stable after later payments and unknown legacy details stay unknown', () => {
  const early = { ...record.payments[0], amount: 400, receipt_remaining_balance: 560.55, funding_source: 'BRANCH_DRAWER' };
  const partial = { ...record, status: 'PARTIALLY_PAID', payments: [early] };
  const final = { ...record, payments: [early, { ...record.payments[0], id: 15 }] };
  assert.deepEqual(settlementReceipt(partial, 14), settlementReceipt(final, 14));
  assert.equal(settlementReceipt(final, 14).payment.funding_source, 'BRANCH_DRAWER');
  const legacy = { ...early, receipt_employee_name: null, receipt_remaining_balance: null, funding_source: null };
  const receipt = settlementReceipt({ ...final, payments: [legacy] }, 14);
  assert.equal(receipt.employeeName, null);
  assert.equal(receipt.balance, null);
  assert.equal(receipt.earlierPaid, null);
  assert.doesNotMatch(settlementWhatsAppMessage(final, receipt), /اسم جديد/);
});

test('unreconciled historical breakdown is withheld while its recorded totals are preserved', () => {
  const receipt = settlementReceipt({ ...record, summary: { ...record.summary, monthly_production_bonus: 1000 } }, 14);
  assert.equal(receipt.reconciles, false);
  assert.deepEqual(receipt.earnings, []);
  assert.equal(receipt.payment.amount, 560.55);
});

test('Egyptian mobiles normalize and invalid or missing numbers produce no recipient', () => {
  for (const value of ['01012345678', '+201012345678', '201012345678', '+20 (10) 1234-5678', '٠١٠١٢٣٤٥٦٧٨']) {
    assert.equal(normalizeEgyptianMobile(value), '201012345678');
  }
  for (const value of [undefined, null, '', '0101234567', '02012345678', '+2121012345678', '01012345678 ext 1']) {
    assert.equal(normalizeEgyptianMobile(value), null);
  }
});
