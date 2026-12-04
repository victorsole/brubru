/**
 * Quick start for an account without policy interests (4 Dec 2026).
 *
 * Every tile of the cockpit needs at least one policy interest, so a sign-up
 * that skipped them met six empty boxes. This panel lets the user pick areas
 * on that first screen. Saving them also fills My Tracked Files (the backend
 * does it on every change of policy_interests) and the cockpit reloads by
 * itself, because its effect watches the user's interests.
 *
 * `name` is the canonical policy area of backend/knowledge_base/policy_taxonomy.json:
 * it is what gets stored, so it is never translated. Only the label is.
 */
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { useAuth } from '../../hooks/use_auth';

export const QUICK_START_AREAS: { key: string; name: string }[] = [
  { key: 'digital', name: 'Digital Policy and Digital Economy' },
  { key: 'energy', name: 'Energy' },
  { key: 'climate', name: 'Climate Action' },
  { key: 'environment', name: 'Environment' },
  { key: 'health', name: 'Health' },
  { key: 'agriculture', name: 'Agriculture' },
  { key: 'transport', name: 'Transport' },
  { key: 'economy', name: 'Economic and Financial Affairs' },
  { key: 'trade', name: 'Trade and Economic Security' },
  { key: 'employment', name: 'Employment and Social Affairs' },
  { key: 'research', name: 'Research and Innovation' },
  { key: 'defence', name: 'Defence and Security' },
];

export const QuickStartInterests = () => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { updateProfile } = useAuth();
  const [chosen, setChosen] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);

  const toggle = (name: string) =>
    setChosen((prev) => (prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name]));

  const save = async () => {
    if (!chosen.length || saving) return;
    setSaving(true);
    setFailed(false);
    try {
      await updateProfile({ policy_interests: JSON.stringify(chosen) });
    } catch {
      setFailed(true);
      setSaving(false);
    }
  };

  return (
    <section className="quick-start" aria-labelledby="quick-start-title">
      <h3 id="quick-start-title" className="quick-start__title">
        {t('cockpit.quickStart.title', 'What do you follow in Brussels?')}
      </h3>
      <p className="quick-start__text">
        {t('cockpit.quickStart.text', 'Choose one or more areas. Brubru then fills this page and My Tracked Files with the EU files being worked on now.')}
      </p>
      <div className="quick-start__areas">
        {QUICK_START_AREAS.map(({ key, name }) => (
          <button
            key={key}
            type="button"
            className={`quick-start__area${chosen.includes(name) ? ' quick-start__area--on' : ''}`}
            aria-pressed={chosen.includes(name)}
            onClick={() => toggle(name)}
            disabled={saving}
          >
            {t(`cockpit.quickStart.areas.${key}`, name)}
          </button>
        ))}
      </div>
      <div className="quick-start__actions">
        <button
          type="button"
          className="dashboard-cockpit__banner-cta"
          onClick={() => void save()}
          disabled={!chosen.length || saving}
        >
          {saving
            ? t('cockpit.quickStart.saving', 'One moment...')
            : t('cockpit.quickStart.save', 'Show me my files')}
        </button>
        <button
          type="button"
          className="quick-start__all"
          onClick={() => navigate('/my-eu-bubble?tab=policy_interests')}
        >
          {t('cockpit.quickStart.all', 'See all policy areas')}
        </button>
      </div>
      {failed && (
        <p className="quick-start__error" role="alert">
          {t('cockpit.quickStart.error', 'We could not save your choice. Please try again.')}
        </p>
      )}
    </section>
  );
};
