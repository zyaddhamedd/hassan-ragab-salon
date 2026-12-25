import React, { useState } from 'react';
import { ArrowRight, FileDown, MessageCircle, Printer } from 'lucide-react';
import logo from '../../../local/hassan/assets/hassan-ragab-logo.png';
import { normalizeEgyptianMobile, receiptMoney, settlementReceipt, settlementWhatsAppMessage } from './settlementReceiptData';
import type { SettlementRecord } from './settlementTypes';
import './settlementPaymentReceipt.css';

const methods: Record<string, string> = {
  CASH: 'نقدي', INSTAPAY: 'إنستاباي', BANK_TRANSFER: 'تحويل بنكي', VODAFONE_CASH: 'فودافون كاش', OTHER: 'أخرى',
};
const unknown = 'غير موثّق';
const Money = ({ amount }: { amount: number }) => <span className="receipt-money"><bdi>{receiptMoney(amount)}</bdi> ج.م</span>;

interface Props {
  record: SettlementRecord;
  paymentId: number;
  phone?: string;
  onClose: () => void;
}

export function SettlementPaymentReceipt({ record, paymentId, phone, onClose }: Props) {
  const [confirmRecipient, setConfirmRecipient] = useState(false);
  const receipt = settlementReceipt(record, paymentId);
  if (!receipt) return null;

  const { payment, balance, earlierPaid } = receipt;
  const s = record.summary;
  const recipient = normalizeEgyptianMobile(phone);
  const method = Object.hasOwn(methods, payment.payment_method) ? methods[payment.payment_method] : unknown;
  const funding = payment.funding_source === 'BRANCH_DRAWER' ? 'درج الفرع'
    : payment.funding_source === 'MANAGEMENT_EXTERNAL' ? 'الإدارة · خارج الدرج' : unknown;
  const shareUrl = recipient
    ? `https://wa.me/${recipient}?text=${encodeURIComponent(settlementWhatsAppMessage(record, receipt))}`
    : undefined;
  const printReceipt = async () => {
    await document.fonts.ready;
    window.print();
  };
  const renderAmounts = (rows: [string, number][]) => rows.map(([label, amount]) => (
    <div key={label}><dt>{label}</dt><dd><Money amount={amount} /></dd></div>
  ));

  return (
    <section className="settlement-receipt-view" aria-label="إيصال صرف المستحقات">
      <style>{'@page { size: A4 portrait; margin: 13mm; }'}</style>
      <div className="receipt-toolbar">
        <button type="button" onClick={onClose}><ArrowRight size={16} /> العودة</button>
        <button type="button" className="receipt-toolbar-primary" onClick={printReceipt}><Printer size={16} /> طباعة الإيصال</button>
        <button type="button" onClick={printReceipt}><FileDown size={16} /> حفظ PDF من نافذة الطباعة</button>
        <button type="button" aria-expanded={confirmRecipient} onClick={() => setConfirmRecipient(value => !value)}>
          <MessageCircle size={16} /> إرسال واتساب
        </button>
      </div>
      {confirmRecipient && (
        <div className="receipt-recipient">
          {recipient ? <>
            <p>المستلم: {receipt.employeeName ?? record.employee_name} <bdi>+{recipient}</bdi></p>
            <a href={shareUrl} target="_blank" rel="noopener noreferrer">فتح واتساب بالرسالة الجاهزة</a>
          </> : <p role="status">رقم المحمول المحفوظ غير متاح أو غير صالح. حدّثه في ملف الموظف.</p>}
        </div>
      )}
      <article className="settlement-receipt-paper" dir="rtl" lang="ar">
        <header className="receipt-masthead">
          <div>
            <p className="receipt-salon">صالون حسن رجب</p>
            <h2>إيصال صرف المستحقات</h2>
          </div>
          <img src={logo} alt="" />
        </header>
        <div className="receipt-hero">
          <div><p>المبلغ المصروف</p><strong><Money amount={payment.amount} /></strong></div>
          <div className="receipt-reference">
            <span>{balance === null ? 'حالة الدفعة غير موثّقة' : balance === 0 ? 'تم الصرف بالكامل' : 'صرف جزئي'}</span>
            <bdi>{payment.payment_reference}</bdi>
          </div>
        </div>
        <dl className="receipt-meta">
          <div><dt>المصفف</dt><dd>{receipt.employeeName ?? unknown}</dd></div>
          <div><dt>رقم التسوية</dt><dd><bdi>{record.settlement_number}</bdi></dd></div>
          <div><dt>الفترة</dt><dd>{receipt.period}</dd></div>
          <div><dt>أيام الحضور المستحقة</dt><dd>{receipt.attendance ?? unknown}</dd></div>
          <div><dt>طريقة الدفع</dt><dd>{method}</dd></div>
          <div><dt>مصدر الصرف</dt><dd>{funding}</dd></div>
          <div><dt>وقت الصرف · القاهرة</dt><dd>{receipt.paidAt}</dd></div>
        </dl>
        <div className="receipt-breakdown">
          <section>
            <h3>المستحقات</h3>
            <dl>{renderAmounts(receipt.earnings)}
              <div className="receipt-subtotal"><dt>إجمالي المستحقات</dt><dd><Money amount={s.total_gross_earnings} /></dd></div>
            </dl>
          </section>
          <section>
            <h3>الاستقطاعات</h3>
            <dl>{renderAmounts(receipt.deductions)}
              <div className="receipt-subtotal"><dt>إجمالي الاستقطاعات</dt><dd><Money amount={s.total_deductions} /></dd></div>
            </dl>
          </section>
        </div>
        <dl className="receipt-totals">
          <div><dt>الرصيد المرحّل من تسويات سابقة</dt><dd><Money amount={s.carried_balance_applied} /></dd></div>
          <div><dt>صافي التسوية</dt><dd><Money amount={s.net_payable} /></dd></div>
          {earlierPaid !== null && earlierPaid > 0 && <div><dt>المدفوع قبل هذه الدفعة</dt><dd><Money amount={earlierPaid} /></dd></div>}
          <div><dt>الرصيد بعد هذه الدفعة</dt><dd>{balance === null ? unknown : <Money amount={balance} />}</dd></div>
        </dl>
        {!receipt.reconciles && <p className="receipt-note">بعض تفاصيل التسوية التاريخية غير قابلة للمطابقة. الإجماليات المعروضة من سجل التسوية.</p>}
        <footer className="receipt-signatures"><span>توقيع المصفف</span><span>توقيع المدير</span></footer>
      </article>
    </section>
  );
}
