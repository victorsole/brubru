// frontend/src/components/api/api_keys_list.tsx
//
// Renders the caller's API keys both as a desktop table (≥768px) and a stack
// of cards (<768px). CSS handles the switch via display: none / flex.

import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { ApiKeySummary } from '../../services/api_keys';
import './api_keys.css';

interface Props {
  keys: ApiKeySummary[];
  onRevoke: (k: ApiKeySummary) => void;
}

function formatDate(iso: string | null, neverLabel: string): string {
  if (!iso) return neverLabel;
  try {
    const d = new Date(iso);
    return d.toLocaleDateString(undefined, {
      year: 'numeric', month: 'short', day: 'numeric',
    });
  } catch {
    return iso;
  }
}

function statusFor(k: ApiKeySummary): 'active' | 'revoked' | 'expired' {
  if (k.revoked_at) return 'revoked';
  if (k.is_expired) return 'expired';
  return 'active';
}

// A key limited to bundles holds every read scope, and the bundles are the limit: those are what it shows.
function shownScopes(scopes: string[]): string[] {
  const bundles = scopes.filter((s) => s.startsWith('bundle:'));
  return bundles.length > 0 ? bundles : scopes;
}

function ScopeChip({ scope }: { scope: string }) {
  const { t } = useTranslation();
  const bundle = scope.startsWith('bundle:') ? scope.slice('bundle:'.length) : null;
  return (
    <span className={`api-keys-scope-chip${scope === '*' ? ' api-keys-scope-chip--wildcard' : ''}`}>
      {bundle ? t(`api.bundles.${bundle}.name`, { defaultValue: bundle }) : scope}
    </span>
  );
}

// A key with every read scope would make a row taller than the screen: show a few, count the rest.
const MAX_SCOPE_CHIPS = 6;

function ScopeChips({ scopes, className }: { scopes: string[]; className: string }) {
  const all = shownScopes(scopes);
  const [open, setOpen] = useState(false);
  const shown = open ? all : all.slice(0, MAX_SCOPE_CHIPS);
  const hidden = all.length - MAX_SCOPE_CHIPS;
  return (
    <div className={className}>
      {shown.map((s) => <ScopeChip key={s} scope={s} />)}
      {hidden > 0 && (
        <button
          type="button"
          className="api-keys-scope-chip api-keys-scope-chip--more"
          aria-expanded={open}
          title={all.slice(MAX_SCOPE_CHIPS).join(', ')}
          onClick={() => setOpen((v) => !v)}
        >
          {open ? '−' : `+${hidden}`}
        </button>
      )}
    </div>
  );
}

export const ApiKeysList = ({ keys, onRevoke }: Props) => {
  const { t } = useTranslation();
  const never = t('api.keys.list.never') as string;
  const noExpiry = t('api.keys.list.noExpiry') as string;

  return (
    <div className="api-keys-list">
      {/* ---- Desktop / tablet table ---- */}
      <table className="api-keys-table" role="table">
        <thead>
          <tr>
            <th>{t('api.keys.list.name')}</th>
            <th>{t('api.keys.list.prefix')}</th>
            <th className="api-keys-table__col-scopes">{t('api.keys.list.scopes')}</th>
            <th>{t('api.keys.list.lastUsed')}</th>
            <th>{t('api.keys.list.expires')}</th>
            <th>{t('api.keys.list.status')}</th>
            <th aria-label="Actions" />
          </tr>
        </thead>
        <tbody>
          {keys.map((k) => {
            const status = statusFor(k);
            return (
              <tr key={k.id}>
                <td className="api-keys-table__name">
                  {k.name}
                  {k.is_sandbox && <span className="api-keys-table__note">{t('api.keys.list.consoleKey')}</span>}
                </td>
                <td>
                  <span className="api-keys-table__prefix">brubru_live_…{k.key_prefix}</span>
                </td>
                <td className="api-keys-table__col-scopes">
                  <ScopeChips scopes={k.scopes} className="api-keys-table__scopes" />
                </td>
                <td>
                  <span className={`api-keys-table__${k.last_used_at ? 'date' : 'never'}`}>
                    {formatDate(k.last_used_at, never)}
                  </span>
                </td>
                <td>
                  <span className={`api-keys-table__${k.expires_at ? 'date' : 'never'}`}>
                    {formatDate(k.expires_at, noExpiry)}
                  </span>
                </td>
                <td>
                  <span className={`api-keys-table__status api-keys-table__status--${status}`}>
                    {t(`api.keys.list.statusLabels.${status}`)}
                  </span>
                </td>
                <td>
                  {status === 'active' && !k.is_sandbox && (
                    <button
                      type="button"
                      className="api-keys-btn api-keys-btn--danger"
                      onClick={() => onRevoke(k)}
                    >
                      {t('api.keys.list.revoke')}
                    </button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>

      {/* ---- Mobile cards ---- */}
      <div className="api-keys-cards">
        {keys.map((k) => {
          const status = statusFor(k);
          return (
            <div key={k.id} className="api-keys-card">
              <div className="api-keys-card__header">
                <h3 className="api-keys-card__name">
                  {k.name}
                  {k.is_sandbox && <span className="api-keys-table__note">{t('api.keys.list.consoleKey')}</span>}
                </h3>
                <span className={`api-keys-table__status api-keys-table__status--${status}`}>
                  {t(`api.keys.list.statusLabels.${status}`)}
                </span>
              </div>

              <div className="api-keys-card__row">
                <span className="api-keys-card__label">{t('api.keys.list.prefix')}</span>
                <span className="api-keys-card__value">
                  <span className="api-keys-table__prefix">brubru_live_…{k.key_prefix}</span>
                </span>
              </div>

              <div className="api-keys-card__row">
                <span className="api-keys-card__label">{t('api.keys.list.scopes')}</span>
                <ScopeChips scopes={k.scopes} className="api-keys-card__scopes" />
              </div>

              <div className="api-keys-card__row">
                <span className="api-keys-card__label">{t('api.keys.list.lastUsed')}</span>
                <span className="api-keys-card__value">{formatDate(k.last_used_at, never)}</span>
              </div>

              <div className="api-keys-card__row">
                <span className="api-keys-card__label">{t('api.keys.list.expires')}</span>
                <span className="api-keys-card__value">{formatDate(k.expires_at, noExpiry)}</span>
              </div>

              {status === 'active' && !k.is_sandbox && (
                <div className="api-keys-card__actions">
                  <button
                    type="button"
                    className="api-keys-btn api-keys-btn--danger"
                    onClick={() => onRevoke(k)}
                  >
                    {t('api.keys.list.revoke')}
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
};
