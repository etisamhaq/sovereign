import { useState } from 'react';
import { TrashIcon } from '@heroicons/react/24/outline';
import ConfirmModal from '../ConfirmModal';
import { SavedAudit } from '../../services/compliance';

interface Props {
  audits: SavedAudit[];
  openId: string | null;
  failed: boolean;
  onOpen: (id: string) => void;
  onDelete: (id: string) => Promise<void>;
}

export const formatDate = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' });

/** The user's saved audits, newest first. */
export default function AuditHistory({ audits, openId, failed, onOpen, onDelete }: Props) {
  const [toDelete, setToDelete] = useState<SavedAudit | null>(null);
  const [deleting, setDeleting] = useState(false);

  const confirmDelete = async () => {
    if (!toDelete) return;
    setDeleting(true);
    await onDelete(toDelete.id);
    setDeleting(false);
    setToDelete(null);
  };

  return (
    <section className="rounded-2xl border border-gray-200 bg-white p-5 dark:border-gray-700 dark:bg-gray-800">
      <h2 className="text-sm font-semibold text-gray-900 dark:text-white">Saved audits</h2>
      <p className="mt-1 text-xs text-gray-500 dark:text-gray-400">
        Results and short quotes are saved. Your full document is not.
      </p>
      {failed ? (
        <p className="mt-3 text-sm text-red-600 dark:text-red-400">Saved audits could not be loaded. Refresh the page to try again.</p>
      ) : audits.length === 0 ? (
        <p className="mt-3 text-sm text-gray-500 dark:text-gray-400">Your finished audits will appear here.</p>
      ) : (
        <ul className="mt-3 max-h-80 divide-y divide-gray-100 overflow-y-auto dark:divide-gray-700">
          {audits.map((a) => (
            <li key={a.id} className="flex items-center gap-2 py-1">
              <button
                onClick={() => onOpen(a.id)}
                aria-current={a.id === openId}
                className={`min-w-0 flex-1 rounded-lg px-2 py-1.5 text-left hover:bg-gray-50 dark:hover:bg-gray-700 ${
                  a.id === openId ? 'bg-primary-50 dark:bg-primary-900/20' : ''
                }`}
              >
                <span className="block truncate text-sm font-medium text-gray-900 dark:text-white">{a.document_name}</span>
                <span className="block text-xs text-gray-500 dark:text-gray-400">
                  {a.framework.toUpperCase()}, {a.risk_level} risk, {a.issues} {a.issues === 1 ? 'gap' : 'gaps'}, {formatDate(a.created_at)}
                </span>
              </button>
              <button
                onClick={() => setToDelete(a)}
                aria-label={`Delete the audit of ${a.document_name}`}
                className="rounded-lg p-2 text-gray-400 hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-900/20"
              >
                <TrashIcon className="h-4 w-4" />
              </button>
            </li>
          ))}
        </ul>
      )}
      <ConfirmModal
        open={toDelete !== null}
        onClose={() => setToDelete(null)}
        onConfirm={confirmDelete}
        title="Delete this audit?"
        message={`The saved audit of "${toDelete?.document_name ?? ''}" will be deleted for good.`}
        confirmText="Delete audit"
        variant="danger"
        loading={deleting}
      />
    </section>
  );
}
