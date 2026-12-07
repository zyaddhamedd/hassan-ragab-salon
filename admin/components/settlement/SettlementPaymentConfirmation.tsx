import React, { useEffect, useRef, useState } from 'react';
import { ArrowRight, Building2, ShieldCheck, Store } from 'lucide-react';
import { adminFetch } from '../../api/adminFetch';
import { getCurrentUser } from '../../api/auth';
import { barberPayDate, barberPayMoney } from './BarberPay';
import type { RecordedSettlementPayment, SettlementRecord } from './settlementTypes';
import './settlementPaymentConfirmation.css';

const methods = {
  CASH: 'نقدي',
  INSTAPAY: 'إنستا باي',
  BANK_TRANSFER: 'تحويل بنكي',
  VODAFONE_CASH: 'فودافون كاش',
} as const;

type FundingSource = NonNullable<RecordedSettlementPayment['funding_source']>;
type PaymentResult = { payment: RecordedSettlementPayment; settlement: SettlementRecord };
type PaymentAttempt = {
  key: string;
  payload: {
    expected_amount: string;
    payment_method: keyof typeof methods;
    funding_source: FundingSource;
    paying_branch_id: number | null;
    acknowledged: true;
  };
};
type PaymentState = 'READY' | 'SUBMITTING' | 'VERIFYING' | 'FAILED_NOT_COMMITTED';

const storageKey = (id: number) => `hr:settlement-payment:${getCurrentUser()?.id}:${id}`;
function savedAttempt(id: number): PaymentAttempt | null {
  try {
    return JSON.parse(sessionStorage.getItem(storageKey(id)) ?? 'null');
  } catch {
    return null;
  }
}
export const hasPendingSettlementPayment = (id: number) => Boolean(savedAttempt(id));

const Money = ({ value }: { value: number }) => <><bdi>{barberPayMoney(value)}</bdi> <small>ج.م</small></>;

function matchesAttempt(payment: RecordedSettlementPayment, operation: PaymentAttempt, id: number) {
  const payload = operation.payload;
  return payment.idempotency_key === operation.key && payment.settlement_id === id
    && payment.amount === Number(payload.expected_amount) && payment.payment_method === payload.payment_method
    && payment.funding_source === payload.funding_source && payment.paying_branch_id === payload.paying_branch_id
    && !payment.is_reversed && Boolean(payment.payment_reference);
}

export function SettlementPaymentConfirmation({ record, apiBase, onClose, onPaid }: {
  record: SettlementRecord;
  apiBase: string;
  onClose: () => void;
  onPaid: (result: PaymentResult) => void;
}) {
  const [attempt, setAttempt] = useState(() => savedAttempt(record.id));
  const [state, setState] = useState<PaymentState>(attempt ? 'VERIFYING' : 'READY');
  const [funding, setFunding] = useState<FundingSource | ''>(attempt?.payload.funding_source ?? '');
  const [method, setMethod] = useState<keyof typeof methods>(attempt?.payload.payment_method ?? 'CASH');
  const [branchId, setBranchId] = useState(attempt?.payload.paying_branch_id?.toString() ?? '');
  const [branches, setBranches] = useState<Array<{ id: number; name: string; is_active: boolean }>>([]);
  const [acknowledged, setAcknowledged] = useState(false);
  const [checking, setChecking] = useState(false);
  const [canReplay, setCanReplay] = useState(false);
  const [message, setMessage] = useState('');
  const working = useRef(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const endpoint = `${apiBase}/api/admin/settlements/${record.id}`;

  useEffect(() => heading.current?.focus(), []);
  useEffect(() => {
    if (funding !== 'BRANCH_DRAWER' || attempt) return;
    const controller = new AbortController();
    const options = { signal: controller.signal };
    Promise.all([
      adminFetch(`${apiBase}/api/admin/branches?exclude_main_warehouse=true`, options),
      adminFetch(`${apiBase}/api/admin/business-days?status=OPEN`, options),
    ]).then(async ([branchesResponse, daysResponse]) => {
      if (!branchesResponse.ok || !daysResponse.ok) throw new Error();
      const [availableBranches, days] = await Promise.all([branchesResponse.json(), daysResponse.json()]);
      if (controller.signal.aborted) return;
      const openBranches = new Set(days.map((day: { branch_id: number }) => day.branch_id));
      const choices = availableBranches.filter((branch: { id: number; is_active: boolean }) =>
        branch.is_active && openBranches.has(branch.id)
      );
      setBranches(choices);
      if (!choices.length) setMessage('لا يوجد درج فرع مفتوح متاح للصرف.');
    }).catch(() => {
      if (!controller.signal.aborted) setMessage('تعذر تحميل فروع الصرف.');
    });
    return () => controller.abort();
  }, [apiBase, funding, attempt]);

  const amount = attempt ? Number(attempt.payload.expected_amount) : record.summary.effective_remaining_balance;
  const busy = state === 'SUBMITTING' || checking;
  const canSubmit = amount > 0 && acknowledged && funding
    && (funding !== 'BRANCH_DRAWER' || branches.some(branch => String(branch.id) === branchId));

  const confirm = (result: PaymentResult) => {
    sessionStorage.removeItem(storageKey(record.id));
    onPaid(result);
  };

  const verify = async (operation: PaymentAttempt, rejection?: string) => {
    setState('VERIFYING');
    setChecking(true);
    setCanReplay(false);
    setMessage('');
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 10000);
    try {
      const response = await adminFetch(endpoint, { signal: controller.signal, cache: 'no-store' });
      if (!response.ok) throw new Error();
      const data = await response.json();
      const settlement: SettlementRecord = data.settlement ?? data;
      if (settlement.id !== record.id || !Array.isArray(settlement.payments) || !settlement.summary) throw new Error();
      const payment = settlement.payments.find(item => item.idempotency_key === operation.key);
      if (payment) {
        if (matchesAttempt(payment, operation, record.id) && settlement.status === 'PAID') {
          confirm({ payment, settlement });
        } else {
          setMessage('المحاولة موجودة في السجل وتحتاج مراجعة. راجع سجل الصرف.');
        }
        return;
      }
      const stillPayable = !settlement.is_absorbed
        && ['DRAFT', 'APPROVED', 'PARTIALLY_PAID'].includes(settlement.status)
        && settlement.summary.effective_remaining_balance === Number(operation.payload.expected_amount);
      if (rejection) {
        sessionStorage.removeItem(storageKey(record.id));
        setAttempt(null);
        setAcknowledged(false);
        setState('FAILED_NOT_COMMITTED');
        setMessage(rejection);
        return;
      }
      // A read can beat an in-flight POST. Retain the original operation even when nothing is visible yet.
      setCanReplay(stillPayable);
      setMessage(stillPayable
        ? 'لم يظهر تسجيل لهذه المحاولة بعد. يمكنك إعادة إرسال الطلب نفسه فقط.'
        : 'تغيّرت حالة التسوية أو رصيدها. راجع سجل الصرف.');
    } catch {
      setMessage('تعذر التحقق من سجل الصرف. مرجع المحاولة محفوظ.');
    } finally {
      window.clearTimeout(timeout);
      setChecking(false);
    }
  };

  const check = async () => {
    if (!attempt || working.current) return;
    working.current = true;
    try {
      await verify(attempt);
    } finally {
      working.current = false;
    }
  };

  const submit = async () => {
    const replay = Boolean(attempt);
    if (working.current || (replay ? !canReplay : !canSubmit || state === 'FAILED_NOT_COMMITTED')) return;
    const operation: PaymentAttempt = attempt ?? {
      key: crypto.randomUUID(),
      payload: {
        expected_amount: amount.toFixed(2),
        payment_method: funding === 'BRANCH_DRAWER' ? 'CASH' : method,
        funding_source: funding as FundingSource,
        paying_branch_id: funding === 'BRANCH_DRAWER' ? Number(branchId) : null,
        acknowledged: true,
      },
    };
    try {
      sessionStorage.setItem(storageKey(record.id), JSON.stringify(operation));
    } catch {
      setMessage('تعذر حفظ مرجع المحاولة. لم يُرسل الطلب.');
      return;
    }

    working.current = true;
    setAttempt(operation);
    setState('SUBMITTING');
    setCanReplay(false);
    setMessage('');
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 15000);
    let rejection: string | undefined;
    try {
      const response = await adminFetch(`${endpoint}/pay`, {
        method: 'POST', signal: controller.signal,
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': operation.key },
        body: JSON.stringify(operation.payload),
      });
      const result = await response.json();
      if (response.ok && result.payment && result.settlement?.id === record.id && result.settlement.status === 'PAID'
          && matchesAttempt(result.payment, operation, record.id)) {
        working.current = false;
        confirm(result);
        return;
      }
      if (!replay && (response.status === 400 || response.status === 409) && typeof result.error === 'string') {
        rejection = result.error || 'رفض الخادم تسجيل الصرف.';
      }
    } catch {
      // A timeout or lost response is an unknown outcome. Verification only reads the ledger.
    } finally {
      window.clearTimeout(timeout);
    }
    try {
      await verify(operation, rejection);
    } finally {
      working.current = false;
    }
  };

  return (
    <section className="settlement-payment-panel" aria-labelledby="settlement-payment-title" data-payment-state={state}>
      <header className="settlement-payment-header">
        <div>
          <h2 ref={heading} tabIndex={-1} id="settlement-payment-title">تسجيل صرف التصفية</h2>
          <p><strong>{record.employee_name}</strong> <span>{barberPayDate(record.date_from)} — {barberPayDate(record.date_to)}</span></p>
        </div>
        <button type="button" className="barber-pay-text-button" disabled={busy} onClick={onClose}>
          <ArrowRight size={17} /> العودة
        </button>
      </header>
      <div className="settlement-payment-amount">
        <span>{attempt ? 'مبلغ المحاولة' : 'المبلغ المستحق للصرف'}</span>
        <strong><Money value={amount} /></strong>
      </div>
      <dl className="settlement-payment-breakdown">
        <div><dt>المستحقات الجديدة</dt><dd className="is-earning"><Money value={record.summary.total_gross_earnings} /></dd></div>
        <div><dt>الخصومات</dt><dd className="is-deduction"><Money value={record.summary.total_deductions} /></dd></div>
        <div><dt>رصيد سابق غير مدفوع</dt><dd><Money value={record.summary.carried_balance_applied} /></dd></div>
        {record.status !== 'PAID' && record.summary.total_paid > 0 && <div><dt>صُرف سابقًا</dt><dd><Money value={record.summary.total_paid} /></dd></div>}
      </dl>
      {state === 'READY' && (
        <>
          <div className="settlement-payment-fields">
            <div className="settlement-payment-field-group">
              <span className="settlement-payment-field-label">مصدر الصرف</span>
              <div className="settlement-payment-choice-grid" role="group" aria-label="مصدر الصرف">
                <button
                  type="button"
                  className="settlement-payment-choice-card"
                  aria-pressed={funding === 'MANAGEMENT_EXTERNAL'}
                  onClick={() => {
                    setFunding('MANAGEMENT_EXTERNAL');
                    setBranches([]);
                    setBranchId('');
                    setAcknowledged(false);
                    setMessage('');
                  }}
                >
                  <Building2 size={18} aria-hidden="true" />
                  <span>
                    <strong>أموال الإدارة خارج الخزنة</strong>
                    <small>تسوية إدارية مباشرة دون خصم من درج الفرع</small>
                  </span>
                </button>
                <button
                  type="button"
                  className="settlement-payment-choice-card"
                  aria-pressed={funding === 'BRANCH_DRAWER'}
                  onClick={() => {
                    setFunding('BRANCH_DRAWER');
                    setBranches([]);
                    setBranchId('');
                    setAcknowledged(false);
                    setMessage('');
                  }}
                >
                  <Store size={18} aria-hidden="true" />
                  <span>
                    <strong>درج الفرع المفتوح</strong>
                    <small>صرف نقدي مباشر من عهدة خزينة الفرع</small>
                  </span>
                </button>
              </div>
            </div>

            <div className="settlement-payment-field-group">
              <span className="settlement-payment-field-label">
                طريقة الدفع {funding === 'BRANCH_DRAWER' ? '· نقدي إلزامي لدرج الفرع' : ''}
              </span>
              <div className="settlement-payment-methods" role="group" aria-label="طريقة الدفع">
                {(Object.entries(methods) as Array<[keyof typeof methods, string]>).map(([value, label]) => {
                  const activeMethod = (funding === 'BRANCH_DRAWER' ? 'CASH' : method) === value;
                  return (
                    <button
                      key={value}
                      type="button"
                      className="settlement-payment-method-pill"
                      disabled={!funding || funding === 'BRANCH_DRAWER'}
                      aria-pressed={activeMethod}
                      onClick={() => {
                        setMethod(value);
                        setAcknowledged(false);
                      }}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>
            </div>

            {funding === 'BRANCH_DRAWER' && (
              <label className="settlement-payment-branch-label">فرع الصرف
                <select value={branchId} onChange={event => { setBranchId(event.target.value); setAcknowledged(false); }}>
                  <option value="">اختر الفرع المفتوح</option>
                  {branches.map(branch => <option key={branch.id} value={branch.id}>{branch.name}</option>)}
                </select>
              </label>
            )}
          </div>
          <label className={`settlement-payment-ack ${acknowledged ? 'is-checked' : ''}`}>
            <input type="checkbox" checked={acknowledged} onChange={event => setAcknowledged(event.target.checked)} />
            أؤكد أن المبلغ الموضح تم تسليمه للمصفف بالفعل.
          </label>
        </>
      )}
      {state !== 'READY' && <div className={`settlement-payment-status ${
        state === 'VERIFYING' ? 'is-verifying' : state === 'FAILED_NOT_COMMITTED' ? 'is-failed' : ''
      }`} role="status">
        <ShieldCheck size={19} />
        <div>
          <strong>{state === 'SUBMITTING' ? 'جارٍ تسجيل الصرف…' : state === 'VERIFYING'
            ? checking ? 'جارٍ التحقق من سجل الصرف…' : 'نتيجة التسجيل غير مؤكدة' : 'لم تُسجّل هذه المحاولة'}</strong>
          {state === 'VERIFYING' && <p>لا تسلّم المبلغ مرة أخرى.</p>}
          {message && <p>{message}</p>}
        </div>
      </div>}
      {state === 'READY' && message && <p role="alert" className="barber-pay-review-error">{message}</p>}
      <div className="settlement-payment-actions">
        {state === 'FAILED_NOT_COMMITTED' ? (
          <button type="button" className="barber-pay-primary" onClick={onClose}>مراجعة التصفية</button>
        ) : state === 'VERIFYING' ? (
          <>
            <button type="button" className={canReplay ? 'barber-pay-secondary' : 'barber-pay-primary'} disabled={busy} onClick={check}>تحقق من التسجيل</button>
            {canReplay && <button type="button" className="barber-pay-primary" disabled={busy} onClick={submit}>أعد إرسال الطلب نفسه</button>}
          </>
        ) : (
          <button type="button" className="barber-pay-primary" disabled={busy || !canSubmit} onClick={submit}>
            {busy ? 'جارٍ تسجيل الصرف…' : 'تأكيد تسجيل الصرف'}
          </button>
        )}
      </div>
    </section>
  );
}
