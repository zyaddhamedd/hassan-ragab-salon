/**
 * Secret Settlement Studio Types
 * -------------------------------------------------------------
 * Authoritative types mirroring backend Phase 1 calculation engine
 * and Phase 2 settlement ledger contracts.
 */

export type SettlementStatusType =
  | 'DRAFT'
  | 'APPROVED'
  | 'PARTIALLY_PAID'
  | 'PAID'
  | 'CANCELLED';

export interface SettlementAdjustmentInput {
  id?: string | number;
  category: 'BONUS' | 'PENALTY' | 'ABSENCE' | 'OTHER_ADDITION' | 'OTHER_DEDUCTION';
  is_addition: boolean;
  amount: number;
  reason: string;
}

export interface RecommendedUnsettledWindow {
  date_from: string;
  date_to: string;
  latest_closed_operational_date: string;
  has_unsettled_days_in_view: boolean;
}

export interface PayrollPreviewMeta {
  version: string;
  compensation_model?: 'HASSAN_RAGAB_BARBER_DAILY_TIERED' | 'STANDARD_COMMISSION_SALARY';
  employee_id: number;
  employee_name: string;
  employee_type: string;
  home_branch: string;
  date_from: string;
  date_to: string;
  days_in_period: number;
  generated_at?: string;
  reference_wallet_balance: number;
  absorbed_settlement_id: number | null;
  absorbed_settlement_ids: number[];
  absorbed_settlements?: Array<{
    id: number;
    settlement_number: string;
    remaining_balance: number;
  }>;
  already_settled_items_excluded_count: number;
  open_business_days_excluded?: string[];
  missing_attendance_days?: string[];
  recommended_unsettled_window?: RecommendedUnsettledWindow | null;
  disclaimer: string;
}

export interface PayrollPreviewSummary {
  daily_wages?: number;
  eligible_days_worked?: number;
  eligible_service_production?: number;
  daily_production_commissions?: number;
  monthly_production_bonus?: number;
  gross_commissions: number;
  service_commissions: number;
  barber_commissions: number;
  assistant_commissions: number;
  product_commissions: number;
  overtime: number;
  total_earnings: number;
  advances: number;
  commission_withdrawals: number;
  money_already_received: number;
  administrative_deductions: number;
  total_deductions: number;
  carried_balance_applied: number;
  net_payable: number;
  net_payable_with_suggested_salary: number;
  is_negative_balance: boolean;
}

export interface FixedSalaryInfo {
  configured_base_salary: number;
  configured_daily_wage?: number;
  eligible_attendance_days?: number;
  earned_daily_wages?: number;
  days_in_period: number;
  days_in_month: number;
  suggested_prorated_base_salary: number;
  is_included_in_net: boolean;
  note: string;
}

export interface BranchAttribution {
  branch_id: number;
  branch_name: string;
  operations_count: number;
  service_commissions: number;
  product_commissions: number;
  total_commissions: number;
}

export interface LineItemDailyWage {
  source_id: string;
  source_item_id: number;
  item_type: 'BARBER_DAILY_WAGE';
  operational_date: string;
  attendance_sessions_count: number;
  branches_visited: string[];
  branch_id: number;
  branch_name: string;
  amount: number;
}

export interface LineItemMonthlyBonus {
  source_id: string;
  source_item_id: number;
  item_type: 'BARBER_MONTHLY_BONUS';
  month: string;
  monthly_production: number;
  tier: string;
  amount: number;
}

export interface LineItemCommission {
  source_id: string;
  item_id: number;
  invoice_id: number;
  invoice_number: string | number;
  earning_role: 'BARBER' | 'ASSISTANT' | 'PRODUCT_SALES';
  item_type: string;
  title: string;
  quantity?: number;
  gross_price: number;
  discount_allocated?: number;
  net_production_value?: number;
  operational_date?: string;
  daily_production_total?: number;
  daily_tier?: string;
  commission_percent: number;
  commission_amount: number;
  branch_id: number;
  branch_name: string;
  date: string;
}

export interface LineItemFinancialAction {
  source_id: string;
  action_id: number;
  action_type?: string;
  amount: number;
  is_cash_event?: boolean;
  created_at?: string;
  date?: string;
  created_by?: number;
  notes?: string;
  branch_id?: number;
}

export interface LineItemOvertime {
  source_id: string;
  amount: number;
  reason?: string;
  hours?: number;
  rate?: number;
  date: string;
  origin?: string;
}

export interface LineItemCarriedBalance {
  source_id: string;
  settlement_id: number;
  settlement_number: string;
  amount: number;
}

export interface PayrollPreviewLineItems {
  daily_wages?: LineItemDailyWage[];
  monthly_bonuses?: LineItemMonthlyBonus[];
  commissions: LineItemCommission[];
  advances: LineItemFinancialAction[];
  commission_withdrawals: LineItemFinancialAction[];
  deductions: LineItemFinancialAction[];
  overtimes: LineItemOvertime[];
  carried_balances?: LineItemCarriedBalance[];
}

export interface BarberMonthlyBonusInfo {
  month: string;
  month_start: string;
  month_end: string;
  monthly_production: number;
  current_tier: 'BELOW_50K' | 'TIER_1_50K' | 'TIER_2_60K' | 'TIER_3_70K' | string;
  provisional_bonus_amount: number;
  payable_bonus_amount: number;
  next_tier: string | null;
  next_tier_threshold: number | null;
  remaining_production_to_next_tier: number;
  status: 'PROVISIONAL' | 'PAYABLE' | 'ALREADY_SETTLED' | 'COMPLETED_BELOW_THRESHOLD' | string;
  is_month_completed: boolean;
  has_open_business_days_in_month: boolean;
  is_already_settled: boolean;
}

export interface BarberDailyInvoiceDetail {
  item_id: number;
  invoice_id: number;
  invoice_number: number | string | null;
  service_name: string;
  quantity: number;
  gross_amount: number;
  discount_allocated: number;
  net_amount: number;
  branch_name: string;
  paid_at: string;
  is_already_settled: boolean;
}

export interface BarberDailyBreakdownItem {
  operational_date: string;
  is_open_business_day: boolean;
  has_attendance: boolean;
  attendance_sessions_count: number;
  missing_attendance_warning: boolean;
  gross_service_production: number;
  discount_allocated: number;
  eligible_net_production: number;
  unsettled_net_production: number;
  daily_wage_status: 'ELIGIBLE' | 'ALREADY_SETTLED' | 'EXCLUDED_OPEN_BUSINESS_DAY' | 'NOT_ELIGIBLE' | string;
  daily_wage_amount: number;
  daily_commission_status: 'ELIGIBLE' | 'BELOW_THRESHOLD' | 'ALREADY_SETTLED' | 'EXCLUDED_OPEN_BUSINESS_DAY' | string;
  daily_commission_tier: 'BELOW_1200_0PCT' | 'TIER_1200_5PCT' | 'TIER_1700_10PCT' | string;
  daily_commission_percent: number;
  daily_commission_amount: number;
  total_day_earnings: number;
  invoices?: BarberDailyInvoiceDetail[];
}

export interface BarberCompensationInfo {
  configured_daily_wage: number;
  eligible_attendance_days_count: number;
  total_daily_wages: number;
  total_eligible_service_production: number;
  total_daily_production_commission: number;
  monthly_bonus: BarberMonthlyBonusInfo;
  missing_attendance_days: string[];
  open_business_days_excluded: string[];
  recommended_unsettled_window?: RecommendedUnsettledWindow | null;
  daily_breakdown: BarberDailyBreakdownItem[];
}

export interface PayrollPreviewResponse {
  meta: PayrollPreviewMeta;
  summary: PayrollPreviewSummary;
  fixed_salary_info: FixedSalaryInfo;
  branch_attribution: BranchAttribution[];
  line_items: PayrollPreviewLineItems;
  barber_compensation?: BarberCompensationInfo;
  ambiguities: string[];
}

export interface SettlementAllocatedItemRecord {
  id: number;
  settlement_id: number;
  item_type: string;
  source_item_id: number;
  earning_role: string | null;
  allocated_amount: number;
  source_reference: string;
  created_at: string;
}

export interface SettlementAdjustmentRecord {
  id: number;
  settlement_id: number;
  category: string;
  is_addition: boolean;
  amount: number;
  reason: string;
  created_by: number;
  created_at: string;
}

export interface SettlementRecord {
  id: number;
  settlement_number: string;
  employee_id: number;
  employee_name: string;
  branch_id: number;
  branch_name: string;
  date_from: string;
  date_to: string;
  status: SettlementStatusType;
  summary: {
    total_barber_commission: number;
    daily_production_commissions?: number;
    monthly_production_bonus?: number;
    total_assistant_commission: number;
    total_product_commission: number;
    total_commissions_earned: number;
    total_overtime: number;
    base_salary_allocated: number;
    total_gross_earnings: number;
    total_advances: number;
    total_commission_withdrawals: number;
    total_money_already_received: number;
    total_administrative_deductions: number;
    total_manual_deductions: number;
    total_manual_additions: number;
    total_deductions: number;
    carried_balance_applied: number;
    net_payable: number;
    total_paid: number;
    remaining_balance: number;
    effective_remaining_balance: number;
    is_absorbed: boolean;
    absorbed_by_settlement_id: number | null;
    absorbed_by_settlement_number: string | null;
    is_negative_balance: boolean;
  };
  absorbed_settlement_id: number | null;
  absorbed_settlement_ids?: number[];
  absorbed_by_settlement_id: number | null;
  absorbed_by_settlement_number: string | null;
  is_absorbed: boolean;
  notes: string | null;
  created_by: number;
  approved_by: number | null;
  cancelled_by: number | null;
  cancellation_reason: string | null;
  created_at: string;
  approved_at: string | null;
  cancelled_at: string | null;
  allocated_items_count: number;
  adjustments_count: number;
  payments_count: number;
  allocated_items?: SettlementAllocatedItemRecord[];
  adjustments?: SettlementAdjustmentRecord[];
  payments?: RecordedSettlementPayment[];
}

export interface RecordedSettlementPayment {
  id: number;
  settlement_id: number;
  receipt_employee_name?: string | null;
  receipt_remaining_balance?: number | null;
  payment_reference: string;
  idempotency_key: string;
  amount: number;
  payment_method: string;
  funding_source: 'MANAGEMENT_EXTERNAL' | 'BRANCH_DRAWER' | null;
  paying_branch_id: number | null;
  paid_at: string;
  is_reversed: boolean;
}

export interface SettlementListResponse {
  employee_id: number;
  employee_name: string;
  count: number;
  settlements: SettlementRecord[];
}
