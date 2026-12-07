import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  CalendarDays,
  ChevronDown,
  ClipboardCheck,
  History,
  Scissors,
  TrendingUp,
  Trophy,
  Wallet,
  X,
} from 'lucide-react';
import adminApi from '../../api/client';
import { getTodayISO } from '../../utils/dateFormatter';
import { PayrollPreviewResponse, SettlementRecord } from './settlementTypes';
import './barberPay.css';

export type BarberPayPeriod = { from: string; to: string };
type Preset = 'unsettled' | 'last5' | 'last10' | 'custom';

const money = new Intl.NumberFormat('ar-EG-u-nu-latn', { maximumFractionDigits: 2 });
const dateFormat = new Intl.DateTimeFormat('ar-EG-u-nu-latn', {
  day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
});
const monthFormat = new Intl.DateTimeFormat('ar-EG-u-nu-latn', {
  month: 'long', year: 'numeric', timeZone: 'UTC',
});
const ticketMonth = new Intl.DateTimeFormat('ar-EG-u-nu-latn', { month: 'short', timeZone: 'UTC' });

export const barberPayMoney = (value: number) => money.format(value);
export const barberPayDate = (iso: string) => dateFormat.format(new Date(iso + 'T00:00:00Z'));
export const barberPayVisibleNotes = (notes: string | null) =>
  (notes ?? '').replace(/\[ABSORBED_SETTLEMENT:\d+\]/g, '').trim();
export const barberPayStatus: Record<SettlementRecord['status'], string> = {
  DRAFT: 'مسودة',
  APPROVED: 'معتمدة',
  PARTIALLY_PAID: 'مدفوعة جزئياً',
  PAID: 'مدفوعة',
  CANCELLED: 'ملغاة',
};

export function BarberPayBreakdown({ preview, record }: {
  preview: PayrollPreviewResponse | null;
  record?: SettlementRecord | null;
}) {
  const summary = preview?.summary;
  const saved = record?.summary;
  if (!summary && !saved) return null;

  const bonus = record
    ? saved?.monthly_production_bonus ?? record.allocated_items?.filter(item => item.item_type === 'BARBER_MONTHLY_BONUS')
      .reduce((sum, item) => sum + item.allocated_amount, 0) ?? 0
    : summary?.monthly_production_bonus ?? 0;
  const earnings = [
    { label: 'الأجر اليومي', value: saved?.base_salary_allocated ?? summary?.daily_wages ?? 0, always: true },
    {
      label: 'عمولة الإنتاج',
      value: saved
        ? saved.daily_production_commissions ?? saved.total_barber_commission - bonus
        : summary?.daily_production_commissions ?? 0,
      always: true,
    },
    { label: 'المكافأة الشهرية المستحقة', value: bonus },
    {
      label: 'عمولات أخرى',
      value: (saved?.total_assistant_commission ?? summary?.assistant_commissions ?? 0)
        + (saved?.total_product_commission ?? summary?.product_commissions ?? 0),
    },
    { label: 'وقت إضافي', value: saved?.total_overtime ?? summary?.overtime ?? 0 },
    { label: 'إضافات يدوية', value: saved?.total_manual_additions ?? 0 },
  ];
  const deductions = [
    { label: 'السلف', value: -(saved?.total_advances ?? summary?.advances ?? 0) },
    { label: 'الخصومات', value: -(saved?.total_administrative_deductions ?? summary?.administrative_deductions ?? 0) },
    { label: 'السحوبات', value: -(saved?.total_commission_withdrawals ?? summary?.commission_withdrawals ?? 0) },
    { label: 'خصومات يدوية', value: -(saved?.total_manual_deductions ?? 0) },
  ];
  const balances = [
    { label: 'الرصيد المرحّل', value: saved?.carried_balance_applied ?? summary?.carried_balance_applied ?? 0 },
    { label: 'المدفوع', value: saved?.total_paid ?? 0 },
    { label: 'الرصيد المتبقي', value: saved?.effective_remaining_balance ?? 0, always: Boolean(saved?.total_paid) },
  ];
  const groups = [
    { label: 'المستحقات', tone: 'earning' as const, rows: earnings },
    { label: 'الاستقطاعات', tone: 'deduction' as const, rows: deductions },
    { label: 'الأرصدة', tone: 'balance' as const, rows: balances },
  ];
  return (
    <div className="barber-pay-breakdown">
      {groups.map(group => {
        const entries = group.rows.filter(row => row.always || row.value !== 0);
        return entries.length > 0 && (
          <div className={`barber-pay-breakdown-group is-${group.tone}`} key={group.label}>
            <h3>{group.label}</h3>
            <dl>{entries.map(({ label, value }) => {
              const toneClass = group.tone === 'earning' && value > 0
                ? 'is-earning'
                : group.tone === 'deduction' && value < 0
                ? 'is-deduction'
                : 'is-balance';
              const prefix = group.tone === 'earning' && value > 0 ? '+' : '';
              return (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd className={toneClass}>
                    <bdi>{prefix}{barberPayMoney(value)}</bdi> <small>ج.م</small>
                  </dd>
                </div>
              );
            })}</dl>
          </div>
        );
      })}
    </div>
  );
}

const productionTiers = [
  { rate: '0%', range: 'أقل من 1,200' },
  { rate: '5%', range: 'من 1,200 إلى أقل من 1,700' },
  { rate: '10%', range: '1,700 فأكثر' },
];

function BarberPayAttendance({ preview, configuredWage }: {
  preview: PayrollPreviewResponse;
  configuredWage: number;
}) {
  const wages = preview.line_items.daily_wages ?? [];
  const missing = preview.barber_compensation?.missing_attendance_days ?? preview.meta.missing_attendance_days ?? [];
  return (
    <section className="barber-pay-attendance" aria-label="الحضور والأجر الثابت">
      <h3><ClipboardCheck size={16} strokeWidth={1.7} /> الحضور والأجر الثابت</h3>
      <dl className="barber-pay-attendance-totals">
        <div><dt>اليومية</dt><dd><bdi>{barberPayMoney(configuredWage)}</bdi> ج.م</dd></div>
        <div><dt>أيام مستحقة</dt><dd><bdi>{preview.summary.eligible_days_worked ?? wages.length}</bdi></dd></div>
        <div><dt>إجمالي الأجر</dt><dd><bdi>{barberPayMoney(preview.summary.daily_wages ?? 0)}</bdi> ج.م</dd></div>
      </dl>
      {missing.length > 0 && (
        <details className="barber-pay-attendance-dates">
          <summary><span>أيام بلا حضور مسجّل <bdi>({missing.length})</bdi></span><ChevronDown size={15} /></summary>
          <ul>{missing.map(day => <li key={day}>{barberPayDate(day)}</li>)}</ul>
        </details>
      )}
      {wages.length > 0 && (
        <details className="barber-pay-attendance-dates">
          <summary><span>عرض تواريخ الحضور المستحقة</span><ChevronDown size={15} /></summary>
          <p>أجر واحد لكل يوم تشغيل مؤهل، حتى مع تكرار تسجيل الحضور.</p>
          <ul>{wages.map(wage => (
            <li key={wage.source_id}>
              <time dateTime={wage.operational_date}>{barberPayDate(wage.operational_date)}</time>
              <span><bdi>{barberPayMoney(wage.amount)}</bdi> ج.م</span>
            </li>
          ))}</ul>
        </details>
      )}
    </section>
  );
}

function BarberPayDays({ preview, unsettledOnly }: { preview: PayrollPreviewResponse; unsettledOnly: boolean }) {
  const [openDays, setOpenDays] = useState<string[]>([]);
  const days = (preview.barber_compensation?.daily_breakdown ?? []).filter(day =>
    !unsettledOnly || (!day.is_open_business_day && (day.daily_wage_amount > 0 || day.unsettled_net_production > 0))
  );
  return (
    <details className="barber-pay-days">
      <summary><span>تفاصيل أيام العمل <small><bdi>{days.length}</bdi> يوم</small></span><ChevronDown size={16} /></summary>
      <div className="barber-pay-day-list">
        {days.length === 0 && <p className="barber-pay-empty">لا توجد أيام عمل في الفترة المختارة.</p>}
        {days.map(day => {
          const settled = day.daily_wage_status === 'ALREADY_SETTLED' && day.daily_commission_status === 'ALREADY_SETTLED';
          const status = day.is_open_business_day ? 'يوم مفتوح'
            : settled ? 'تمت التسوية'
            : day.has_attendance ? 'حضور مسجّل' : 'بدون حضور';
          const isException = day.is_open_business_day || !day.has_attendance;
          const pctClass = day.daily_commission_percent >= 10
            ? 'is-tier-10'
            : day.daily_commission_percent >= 5
            ? 'is-tier-5'
            : '';
          return (
            <details key={day.operational_date} className="barber-pay-day" onToggle={event => {
              const open = event.currentTarget.open;
              setOpenDays(dates => open ? [...dates.filter(date => date !== day.operational_date), day.operational_date]
                : dates.filter(date => date !== day.operational_date));
            }}>
              <summary>
                <time className="barber-pay-ticket-date" dateTime={day.operational_date}
                  aria-label={barberPayDate(day.operational_date)}>
                  <bdi>{day.operational_date.slice(-2)}</bdi>
                  <small>{ticketMonth.format(new Date(day.operational_date + 'T00:00:00Z'))}</small>
                </time>
                <div className="barber-pay-ticket-body">
                  <div className="barber-pay-ticket-production">
                    <small>إنتاج اليوم</small>
                    <strong><bdi>{barberPayMoney(day.eligible_net_production)}</bdi> ج.م</strong>
                  </div>
                  <dl className="barber-pay-ticket-totals">
                    <div>
                      <dt>العمولة</dt>
                      <dd>
                        <bdi>{barberPayMoney(day.daily_commission_amount)}</bdi> ج.م
                        {!day.is_open_business_day && (
                          <span className={`barber-pay-pct-pill ${pctClass}`}>
                            <bdi>{barberPayMoney(day.daily_commission_percent)}%</bdi>
                          </span>
                        )}
                      </dd>
                    </div>
                    <div>
                      <dt>الأجر اليومي</dt>
                      <dd><bdi>{barberPayMoney(day.daily_wage_amount)}</bdi> ج.م</dd>
                    </div>
                  </dl>
                  <div className="barber-pay-ticket-end">
                    <span className={`barber-pay-day-badge ${isException ? 'is-exception' : day.has_attendance && !settled ? 'is-present' : ''}`}>
                      {status}
                    </span>
                    <ChevronDown size={15} aria-hidden="true" />
                  </div>
                </div>
              </summary>
              {openDays.includes(day.operational_date) && <div className="barber-pay-invoices">
                <div className="barber-pay-invoice-heading">الفواتير · صافي إنتاج الخدمات</div>
                {day.invoices?.length ? (
                  <ul>{day.invoices.map(invoice => (
                    <li key={invoice.item_id}>
                      <span><strong>{invoice.service_name}</strong>
                        <small><bdi>#{invoice.invoice_number || invoice.invoice_id}</bdi> · {invoice.branch_name}
                          {invoice.quantity > 1 && <> · <bdi>×{invoice.quantity}</bdi></>}
                          {invoice.is_already_settled && ' · تمت تسويتها'}
                        </small>
                        {invoice.discount_allocated > 0 && <small>الخصم <bdi>{barberPayMoney(invoice.discount_allocated)}</bdi> ج.م</small>}
                      </span>
                      <bdi>{barberPayMoney(invoice.net_amount)} ج.م</bdi>
                    </li>
                  ))}</ul>
                ) : <p className="barber-pay-empty">لا توجد فواتير لهذا اليوم.</p>}
              </div>}
            </details>
          );
        })}
      </div>
    </details>
  );
}

export function BarberPay({ employeeId, name, dailyWage, employmentDate, refresh, onReview }: {
  employeeId: string;
  name: string;
  dailyWage?: number;
  employmentDate: string;
  refresh: number;
  onReview: (period: BarberPayPeriod, openHistory?: boolean) => void;
}) {
  const [preset, setPreset] = useState<Preset>('unsettled');
  const [custom, setCustom] = useState<BarberPayPeriod | null>(null);
  const [preview, setPreview] = useState<PayrollPreviewResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const [periodEditor, setPeriodEditor] = useState<BarberPayPeriod | null>(null);
  const [latestClosedDate, setLatestClosedDate] = useState<string | null>(null);
  const today = getTodayISO();
  const firstDay = /^\d{4}-\d{2}-\d{2}$/.test(employmentDate) && employmentDate <= today
    ? employmentDate : today.slice(0, 8) + '01';

  useEffect(() => {
    const controller = new AbortController();
    setPreview(null);
    setError(null);
    const getPreview = async (from: string, to: string) => {
      const response = await adminApi.get<PayrollPreviewResponse>(`/employees/${employeeId}/payroll/preview`, {
        params: { start_date: from, end_date: to }, signal: controller.signal,
      });
      return response.data;
    };
    const load = async () => {
      if (preset === 'custom' && custom) return getPreview(custom.from, custom.to);

      const initial = await getPreview(firstDay, today);
      const recommended = initial.meta.recommended_unsettled_window;
      const to = recommended?.latest_closed_operational_date ?? initial.meta.date_to;
      if (!controller.signal.aborted) setLatestClosedDate(to);

      // Keep the full employment range so an earlier bonus or financial action
      // can still be included even when all wages for its dates were settled.
      let from = firstDay < to ? firstDay : to;
      if (preset === 'last5' || preset === 'last10') {
        const start = new Date(to + 'T00:00:00Z');
        start.setUTCDate(start.getUTCDate() - (preset === 'last5' ? 4 : 9));
        from = start.toISOString().slice(0, 10);
      }
      return from === initial.meta.date_from && to === initial.meta.date_to
        ? initial : getPreview(from, to);
    };
    load().then(data => {
      if (!controller.signal.aborted) setPreview(data);
    }).catch(err => {
      if (!controller.signal.aborted) setError(err.response?.data?.error || 'تعذر تحميل المستحقات.');
    });
    return () => controller.abort();
  }, [employeeId, firstDay, today, preset, custom, refresh, retry]);

  const period = preview && { from: preview.meta.date_from, to: preview.meta.date_to };
  const bonus = preview?.barber_compensation?.monthly_bonus;
  const nextThreshold = bonus?.next_tier_threshold;
  const hasNextTarget = nextThreshold != null && !bonus?.is_month_completed && !bonus?.is_already_settled;
  const progressLimit = nextThreshold ?? Math.max(1, bonus?.monthly_production ?? 0);
  const openDays = preview?.meta.open_business_days_excluded?.length ?? 0;
  const missingDays = preview?.barber_compensation?.missing_attendance_days ?? preview?.meta.missing_attendance_days ?? [];
  const configuredWage = preview?.barber_compensation?.configured_daily_wage ?? dailyWage ?? 0;
  const eligibleDays = preview?.summary.eligible_days_worked ?? preview?.line_items.daily_wages?.length ?? 0;
  const bonusStatus = bonus?.is_already_settled ? 'سُوّيت سابقاً'
    : bonus?.status === 'PAYABLE' ? 'مستحقة للتسوية'
    : bonus?.is_month_completed ? 'انتهى الشهر دون بلوغ الحد' : 'مؤقتة حتى إقفال الشهر';
  const selectPeriod = (next: Preset) => {
    if (next === 'custom') {
      setPeriodEditor(custom ?? period ?? { from: firstDay, to: latestClosedDate ?? today });
      return;
    }
    if (next === preset) return;
    setPeriodEditor(null);
    setPreview(null);
    setPreset(next);
  };

  return (
    <section className="barber-pay" dir="rtl" aria-label="مستحقات المصفف" data-omar-admin-workforce-document>
      <header className="barber-pay-header">
        <div className="barber-pay-identity">
          <span className="barber-pay-emblem"><Scissors size={18} strokeWidth={1.6} /></span>
          <div className="barber-pay-title-group">
            <h2>مستحقات المصفف</h2>
            <span>{name}</span>
            <span className="barber-pay-wage-chip">
              اليومية <strong><bdi>{barberPayMoney(configuredWage)}</bdi> ج.م</strong>
            </span>
          </div>
        </div>
        <button type="button" className="barber-pay-text-button" onClick={() => onReview(
          period ?? { from: firstDay, to: today }, true
        )}><History size={16} /> سجل التسويات</button>
      </header>

      <div className="barber-pay-period">
        <div className="barber-pay-period-label">
          <CalendarDays size={15} />
          {period ? <span>{barberPayDate(period.from)} — {barberPayDate(period.to)}</span> : <span>فترة التسوية</span>}
        </div>
        <div className="barber-pay-presets" role="group" aria-label="فترة التسوية">
          {([['unsettled', 'كل غير المسوّى'], ['last5', 'آخر ٥ أيام'], ['last10', 'آخر ١٠ أيام'], ['custom', 'تخصيص']] as const)
            .map(([value, label]) => (
              <button type="button" key={value} aria-pressed={preset === value}
                onClick={() => selectPeriod(value)}>{label}</button>
            ))}
        </div>
        {periodEditor && (
          <form className="barber-pay-custom" onSubmit={event => {
            event.preventDefault();
            setPreview(null);
            setCustom({ ...periodEditor });
            setPreset('custom');
            setPeriodEditor(null);
          }}>
            <label>من<input type="date" required max={periodEditor.to || today} value={periodEditor.from}
              onChange={event => setPeriodEditor({ ...periodEditor, from: event.target.value })} /></label>
            <label>إلى<input type="date" required min={periodEditor.from} max={today} value={periodEditor.to}
              onChange={event => setPeriodEditor({ ...periodEditor, to: event.target.value })} /></label>
            <button className="barber-pay-secondary" type="submit">تطبيق</button>
            <button type="button" className="barber-pay-text-button" aria-label="إغلاق اختيار الفترة"
              onClick={() => setPeriodEditor(null)}><X size={16} /></button>
          </form>
        )}
      </div>

      {preview && period ? (
        <>
          <div className="barber-pay-main">
            <div className="barber-pay-net">
              <div>
                <p className="barber-pay-net-label"><Wallet size={16} strokeWidth={1.7} aria-hidden="true" /> صافي المستحق</p>
                <div className={`barber-pay-net-amount ${preview.summary.net_payable < 0 ? 'is-negative' : ''}`}>
                  <bdi data-barber-pay-net={preview.summary.net_payable}>{barberPayMoney(preview.summary.net_payable)}</bdi>
                  <span>ج.م</span>
                </div>
              </div>
              <div className="barber-pay-review-action">
                <button className="barber-pay-primary" type="button" onClick={() => onReview(period)}>
                  <span>مراجعة واعتماد التصفية</span><ArrowLeft size={17} aria-hidden="true" />
                </button>
              </div>
            </div>
            <BarberPayBreakdown preview={preview} />
          </div>

          {openDays > 0 && (
            <div className="barber-pay-notice-row">
              <p className="barber-pay-notice">
                <AlertTriangle size={14} aria-hidden="true" />
                <span>أيام مفتوحة مستبعدة: <bdi>{openDays}</bdi></span>
              </p>
            </div>
          )}

          <details className="barber-pay-context-disclosure">
            <summary>
              <span className="barber-pay-context-summary">
                <span className="barber-pay-context-title">الحضور وشرائح العمولة</span>
                <span className="barber-pay-context-metrics">
                  <bdi>{eligibleDays}</bdi> يوم مستحق · <bdi>{barberPayMoney(configuredWage)}</bdi> ج.م/يوم · شرائح 0% / 5% / 10%
                </span>
                {missingDays.length > 0 && (
                  <span className="barber-pay-missing-pill">
                    <bdi>{missingDays.length}</bdi> يوم بلا حضور
                  </span>
                )}
              </span>
              <ChevronDown size={16} aria-hidden="true" />
            </summary>
            <div className="barber-pay-context">
              <BarberPayAttendance preview={preview} configuredWage={configuredWage} />
              <section className="barber-pay-tiers" aria-label="شرائح عمولة الإنتاج">
                <h3><TrendingUp size={16} strokeWidth={1.7} /> شرائح عمولة الإنتاج اليومية</h3>
                <ol>{productionTiers.map(tier => (
                  <li key={tier.rate}><bdi>{tier.rate}</bdi><span>{tier.range} ج.م</span></li>
                ))}</ol>
                <p>تُحسب النسبة على كامل الإنتاج المؤهل لليوم.</p>
              </section>
            </div>
          </details>

          {bonus && (
            <section className="barber-pay-bonus" aria-label="المكافأة الشهرية">
              <div className="barber-pay-bonus-heading">
                <span className="barber-pay-bonus-icon"><Trophy size={17} strokeWidth={1.6} aria-hidden="true" /></span>
                <div>
                  <h3>المكافأة الشهرية <small>{monthFormat.format(new Date(bonus.month_start + 'T00:00:00Z'))}</small></h3>
                </div>
                <span className={`barber-pay-bonus-status ${
                  bonus.status === 'PAYABLE' ? 'is-payable' : bonus.is_already_settled ? '' : 'is-provisional'
                }`}>{bonusStatus}</span>
              </div>
              <dl className="barber-pay-bonus-figures">
                <div>
                  <dt>إنتاج الشهر المؤهل</dt>
                  <dd><bdi>{barberPayMoney(bonus.monthly_production)}</bdi> <small>ج.م</small></dd>
                </div>
                {hasNextTarget && (
                  <div>
                    <dt>الهدف التالي</dt>
                    <dd><bdi>{barberPayMoney(nextThreshold)}</bdi> <small>ج.م</small></dd>
                  </div>
                )}
                {bonus.status === 'PAYABLE' && (
                  <div>
                    <dt>قيمة المكافأة المستحقة</dt>
                    <dd><bdi>{barberPayMoney(bonus.payable_bonus_amount)}</bdi> <small>ج.م</small></dd>
                  </div>
                )}
              </dl>
              {hasNextTarget && (
                <>
                  <progress aria-label="التقدّم نحو هدف الإنتاج التالي" max={progressLimit}
                    value={Math.min(bonus.monthly_production, progressLimit)} />
                  <div className="barber-pay-bonus-footer">
                    <p className="barber-pay-bonus-caption">
                      متبقي <strong><bdi>{barberPayMoney(bonus.remaining_production_to_next_tier)}</bdi> ج.م</strong> للوصول للهدف التالي
                    </p>
                    <div className="barber-pay-bonus-tiers" aria-hidden="true">
                      <span className={bonus.monthly_production >= 50000 ? 'is-reached' : ''}>50k</span>
                      <span>·</span>
                      <span className={bonus.monthly_production >= 60000 ? 'is-reached' : ''}>60k</span>
                      <span>·</span>
                      <span className={bonus.monthly_production >= 70000 ? 'is-reached' : ''}>70k</span>
                    </div>
                  </div>
                </>
              )}
              {!bonus.is_month_completed && nextThreshold == null && !bonus.is_already_settled && (
                <p className="barber-pay-bonus-caption">تم بلوغ أعلى شريحة إنتاج (70,000+ ج.م)</p>
              )}
            </section>
          )}
          <BarberPayDays preview={preview} unsettledOnly={preset === 'unsettled'} />
        </>
      ) : (
        <div className="barber-pay-empty" role={error ? 'alert' : 'status'}>
          {error || 'جارٍ تحميل المستحقات…'}
          {error && <button type="button" className="barber-pay-secondary" onClick={() => setRetry(value => value + 1)}>إعادة المحاولة</button>}
        </div>
      )}
    </section>
  );
}
