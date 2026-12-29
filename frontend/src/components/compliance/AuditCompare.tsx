import { useEffect, useState } from 'react';
import { toast } from 'react-hot-toast';
import { AuditResult, complianceService, ComplianceStatus, SavedAudit } from '../../services/compliance';
import { formatDate } from './AuditHistory';

interface Props {
  current: AuditResult;
  audits: SavedAudit[];
  labels: Record<ComplianceStatus, { label: string; cls: string }>;
}

/** Shows which rules changed between the open audit and another saved one. */
export default function AuditCompare({ current, audits, labels }: Props) {
  const [otherId, setOtherId] = useState('');
  const [other, setOther] = useState<AuditResult | null>(null);

  useEffect(() => {
    setOther(null);
    if (!otherId) return;
    let active = true;
    complianceService
      .getAudit(otherId)
      .then((audit) => active && setOther(audit))
      .catch(() => {
        if (!active) return;
        toast.error('That audit could not be opened.');
        setOtherId('');
      });
    return () => { active = false; };
  }, [otherId]);

  // Only audits against the same rules can be compared.
  const choices = audits.filter((a) => a.framework === current.framework && a.id !== current.id);
  if (choices.length === 0) return null;

  const before = new Map(other?.findings.map((f) => [f.rule_id, f.status]));
  const changes = current.findings.filter((f) => before.has(f.rule_id) && before.get(f.rule_id) !== f.status);

  return (
    <div className="rounded-2xl border border-gray-200 bg-white p-5 dark:border-gray-700 dark:bg-gray-800">
      <label htmlFor="compare" className="block text-sm font-semibold text-gray-900 dark:text-white">Compare with</label>
      <select
        id="compare"
        value={otherId}
        onChange={(e) => setOtherId(e.target.value)}
        className="mt-2 w-full rounded-lg border border-gray-300 bg-white p-2 text-sm text-gray-900 dark:border-gray-600 dark:bg-gray-900 dark:text-gray-100"
      >
        <option value="">Choose a saved audit</option>
        {choices.map((a) => (
          <option key={a.id} value={a.id}>{a.document_name}, {formatDate(a.created_at)}</option>
        ))}
      </select>
      {other && (
        <div className="mt-3 text-sm text-gray-700 dark:text-gray-300">
          <p>
            Risk score: {other.summary.risk_score} in the chosen audit, {current.summary.risk_score} in this one.{' '}
            {changes.length === 0 && 'Every rule has the same result.'}
          </p>
          <ul className="mt-2 space-y-2">
            {changes.map((f) => {
              const old = labels[before.get(f.rule_id)!];
              const now = labels[f.status];
              return (
                <li key={f.rule_id} className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-gray-900 dark:text-white">{f.title}</span>
                  <span>was</span>
                  <span className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${old.cls}`}>{old.label}</span>
                  <span>now</span>
                  <span className={`rounded-full px-2.5 py-0.5 text-xs font-medium ${now.cls}`}>{now.label}</span>
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}
