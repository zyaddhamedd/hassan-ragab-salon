import type { SettlementRecord } from './settlementTypes';

const money = new Intl.NumberFormat('ar-EG-u-nu-latn', { maximumFractionDigits: 2 });
const date = new Intl.DateTimeFormat('ar-EG', { dateStyle: 'medium', timeZone: 'Africa/Cairo' });
const timestamp = new Intl.DateTimeFormat('ar-EG', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'Africa/Cairo',
});

export function receiptMoney(value: number) {
  return money.format(value);
}

export function normalizeEgyptianMobile(phone?: string | null) {
  const compact = phone?.trim().replace(/[\s()-]/g, '').replace(/[٠-٩۰-۹]/g, digit => (
    String(digit.charCodeAt(0) - (digit <= '٩' ? 0x660 : 0x6f0))
  ));
  const match = compact?.match(/^(?:0|\+?20)(1[0125]\d{8})$/);
  return match ? `20${match[1]}` : null;
}

const cents = (value: number) => Math.round(value * 100);
const sum = (values: number[]) => values.reduce((total, amount) => total + cents(amount), 0);

export function settlementReceipt(record: SettlementRecord, paymentId: number) {
  if (record.status !== 'PAID' && record.status !== 'PARTIALLY_PAID') return null;
  const payment = record.payments?.find(item => item.id === paymentId && item.settlement_id === record.id);
  if (!payment || payment.is_reversed || !(payment.amount > 0) || !payment.paid_at) return null;
  const paidAt = new Date(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(payment.paid_at) ? payment.paid_at : payment.paid_at + 'Z');
  if (!Number.isFinite(paidAt.getTime())) return null;

  const s = record.summary;
  const earnings: [string, number][] = [
    ['الأجر اليومي', s.base_salary_allocated],
    ['عمولة الإنتاج اليومية', s.daily_production_commissions ?? NaN],
    ['مكافأة الإنتاج الشهرية', s.monthly_production_bonus ?? NaN],
    ['عمولات أخرى', s.total_assistant_commission + s.total_product_commission],
    ['الوقت الإضافي', s.total_overtime],
    ['إضافات التسوية', s.total_manual_additions],
  ];
  const deductions: [string, number][] = [
    ['السلف', s.total_advances],
    ['مسحوبات العمولة', s.total_commission_withdrawals],
    ['الخصومات الإدارية', s.total_administrative_deductions],
    ['خصومات التسوية', s.total_manual_deductions],
  ];
  const earningsReconcile = sum(earnings.map(([, amount]) => amount)) === cents(s.total_gross_earnings)
    && earnings.slice(0, 3).every(([, amount]) => amount >= 0);
  const deductionsReconcile = sum(deductions.map(([, amount]) => amount)) === cents(s.total_deductions);
  const netReconciles = sum([s.total_gross_earnings, -s.total_deductions, s.carried_balance_applied]) === cents(s.net_payable);
  const balance = payment.receipt_remaining_balance ?? null;
  const earlierPaid = balance === null ? null : (
    cents(s.net_payable) - cents(payment.amount) - cents(balance)
  ) / 100;
  const wageItems = record.allocated_items?.filter(item => item.item_type === 'BARBER_DAILY_WAGE');
  const attendance = wageItems && (wageItems.length || payment.receipt_employee_name)
    && sum(wageItems.map(item => item.allocated_amount)) === cents(s.base_salary_allocated)
    ? new Set(wageItems.map(item => item.source_item_id)).size : null;
  return {
    payment,
    employeeName: payment.receipt_employee_name || null,
    balance,
    earlierPaid,
    attendance,
    period: `${date.format(new Date(record.date_from))} – ${date.format(new Date(record.date_to))}`,
    paidDate: date.format(paidAt),
    paidAt: timestamp.format(paidAt),
    earnings: earningsReconcile ? earnings : [],
    deductions: deductionsReconcile ? deductions : [],
    reconciles: earningsReconcile && deductionsReconcile && netReconciles,
  };
}

export function settlementWhatsAppMessage(record: SettlementRecord, receipt: NonNullable<ReturnType<typeof settlementReceipt>>) {
  return [
    'صالون حسن رجب | إيصال صرف مستحقات',
    '',
    receipt.employeeName ? `أستاذ ${receipt.employeeName}،` : 'تحية طيبة،',
    `تم تسجيل صرف مستحقاتكم عن التسوية رقم ${record.settlement_number}.`,
    `الفترة: ${receipt.period}`,
    `مرجع الصرف: ${receipt.payment.payment_reference}`,
    `المبلغ المصروف: ${receiptMoney(receipt.payment.amount)} ج.م`,
    `تاريخ الصرف: ${receipt.paidDate}`,
    `الرصيد بعد هذه الدفعة: ${receipt.balance === null ? 'غير موثّق في سجل الصرف' : `${receiptMoney(receipt.balance)} ج.م`}`,
    '',
    'مع تحيات إدارة صالون حسن رجب.',
  ].join('\n');
}
