/**
 * Sovereign compliance-audit service.
 *
 * Backend endpoints (see agents/compliance_views.py):
 * - GET  /api/agents/compliance/frameworks/  — available frameworks
 * - POST /api/agents/compliance/audit/       — run an audit, returns findings + report
 *
 * The `provider` field is the product's centerpiece:
 *   ''         → configured default chain (amd → groq → openrouter-free)
 *   'amd'      → prefer the customer's own AMD Instinct GPUs
 *   'groq'     → fast managed cloud
 *   'openrouter-free' → free models, managed cloud
 *   'openrouter'      → strongest model, paid, managed cloud
 */

import { apiClient } from './api';

export type ComplianceStatus =
  | 'compliant'
  | 'partial'
  | 'not_addressed'
  | 'non_compliant'
  | 'not_checked';

export type Severity = 'critical' | 'high' | 'medium' | 'low';

export interface Framework {
  framework: string;
  name: string;
  description: string;
  num_rules: number;
}

export interface Finding {
  rule_id: string;
  title: string;
  requirement: string;
  reference: string;
  status: ComplianceStatus;
  severity: Severity;
  evidence: string;
  /** false = the quote is not in the document; null = there is no quote */
  evidence_verified: boolean | null;
  issue: string;
  recommendation: string;
}

export interface AuditSummary {
  total_rules: number;
  issues: number;
  not_checked: number;
  unverified_quotes: number;
  status_counts: Record<ComplianceStatus, number>;
  severity_counts: Record<Severity, number>;
  risk_score: number;
  risk_level: 'Critical' | 'High' | 'Medium' | 'Low' | 'Minimal' | 'Unknown';
}

export interface AuditResult {
  framework: string;
  framework_name: string;
  provider_used: string;
  model_used: string;
  document_name: string;
  coverage: { complete: boolean; parts: number; parts_read: number };
  summary: AuditSummary;
  findings: Finding[];
  report_markdown: string;
}

export interface AuditRequest {
  document_text: string;
  framework: string;
  provider: string;
  document_name?: string;
}

export const complianceService = {
  async getFrameworks(): Promise<Framework[]> {
    const res = await apiClient.get<{ frameworks: Framework[] }>(
      '/agents/compliance/frameworks/'
    );
    return res.frameworks;
  },

  async runAudit(req: AuditRequest): Promise<AuditResult> {
    return apiClient.post<AuditResult>('/agents/compliance/audit/', req);
  },
};
