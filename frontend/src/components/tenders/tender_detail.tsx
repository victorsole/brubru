// frontend/src/components/tenders/tender_detail.tsx
import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import type { Tender, TenderMatch } from '../../pages/tenderator_page';
import { useAuth } from '../../hooks/use_auth';
import './tender_detail.css';
import { uiDateLocale } from '../../i18n/config';
import { tenderStatusLabel } from './tender_status';

const API_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000';

// CPV sector mapping (keys reference i18n lookups)
const CPV_SECTORS_I18N_KEYS: Record<string, string> = {
  '03': 'tenderator.detail.cpvSectors.agricultureFood',
  '09': 'tenderator.detail.cpvSectors.petroleumFuel',
  '14': 'tenderator.detail.cpvSectors.miningMinerals',
  '15': 'tenderator.detail.cpvSectors.foodProducts',
  '18': 'tenderator.detail.cpvSectors.clothingTextiles',
  '22': 'tenderator.detail.cpvSectors.printedMatter',
  '24': 'tenderator.detail.cpvSectors.chemicalProducts',
  '30': 'tenderator.detail.cpvSectors.officeEquipment',
  '31': 'tenderator.detail.cpvSectors.electricalEquipment',
  '32': 'tenderator.detail.cpvSectors.radioTvEquipment',
  '33': 'tenderator.detail.cpvSectors.medicalEquipment',
  '34': 'tenderator.detail.cpvSectors.transportEquipment',
  '35': 'tenderator.detail.cpvSectors.securityEquipment',
  '37': 'tenderator.detail.cpvSectors.musicalInstruments',
  '38': 'tenderator.detail.cpvSectors.laboratoryEquipment',
  '39': 'tenderator.detail.cpvSectors.furniture',
  '42': 'tenderator.detail.cpvSectors.industrialMachinery',
  '43': 'tenderator.detail.cpvSectors.forestryMachinery',
  '44': 'tenderator.detail.cpvSectors.constructionMaterials',
  '45': 'tenderator.detail.cpvSectors.constructionWorks',
  '48': 'tenderator.detail.cpvSectors.softwareProducts',
  '50': 'tenderator.detail.cpvSectors.repairServices',
  '51': 'tenderator.detail.cpvSectors.installationServices',
  '55': 'tenderator.detail.cpvSectors.hotelServices',
  '60': 'tenderator.detail.cpvSectors.transportServices',
  '63': 'tenderator.detail.cpvSectors.supportingServices',
  '64': 'tenderator.detail.cpvSectors.postalServices',
  '65': 'tenderator.detail.cpvSectors.utilities',
  '66': 'tenderator.detail.cpvSectors.financialServices',
  '70': 'tenderator.detail.cpvSectors.realEstate',
  '71': 'tenderator.detail.cpvSectors.architectureEngineering',
  '72': 'tenderator.detail.cpvSectors.itServices',
  '73': 'tenderator.detail.cpvSectors.rdServices',
  '75': 'tenderator.detail.cpvSectors.publicAdmin',
  '76': 'tenderator.detail.cpvSectors.oilGasServices',
  '77': 'tenderator.detail.cpvSectors.agricultureServices',
  '79': 'tenderator.detail.cpvSectors.businessServices',
  '80': 'tenderator.detail.cpvSectors.educationServices',
  '85': 'tenderator.detail.cpvSectors.healthServices',
  '90': 'tenderator.detail.cpvSectors.environmentalServices',
  '92': 'tenderator.detail.cpvSectors.recreationServices',
  '98': 'tenderator.detail.cpvSectors.otherServices',
};

const PROCEDURE_LABELS_I18N_KEYS: Record<string, string> = {
  'open': 'tenderator.detail.procedureTypes.open',
  'restricted': 'tenderator.detail.procedureTypes.restricted',
  'comp-dial': 'tenderator.detail.procedureTypes.competitiveDialogue',
  'comp-tend': 'tenderator.detail.procedureTypes.competitiveWithNegotiation',
  'innovation': 'tenderator.detail.procedureTypes.innovationPartnership',
  'neg-w-call': 'tenderator.detail.procedureTypes.negotiatedWithPriorCall',
  'neg-wo-call': 'tenderator.detail.procedureTypes.negotiatedWithoutPriorCall',
  'exp-int': 'tenderator.detail.procedureTypes.expressionOfInterest',
  'des-cont': 'tenderator.detail.procedureTypes.designContest',
  'oth-mult': 'tenderator.detail.procedureTypes.otherMultistage',
  'oth-single': 'tenderator.detail.procedureTypes.otherSingleStage',
  'open-1step': 'tenderator.detail.procedureTypes.openSingleStage',
  'open-2step': 'tenderator.detail.procedureTypes.openTwoStage',
};

// Award-criteria codes (Directive 2014/24/EU Art. 67). These rendered raw --
// the detail page showed "best-value" and "cost" verbatim while the procedure
// beside them was fully decoded.
const AWARD_CRITERIA_I18N_KEYS: Record<string, string> = {
  'price': 'tenderator.detail.awardCriteriaTypes.price',
  'cost': 'tenderator.detail.awardCriteriaTypes.cost',
  'quality': 'tenderator.detail.awardCriteriaTypes.quality',
  'best-value': 'tenderator.detail.awardCriteriaTypes.bestValue',
};

// Notice subtypes where procedure_type is legitimately absent.
const NO_PROCEDURE_SUBTYPES = new Set([
  'pin-only', 'pin-buyer', 'pin-rtl', 'pin-cf',
  'can-modif', 'can-soc', 'can-tran',
]);

// Helper to get translated procedure type label
// Note: actual translation happens in JSX via t() hook
const getProcedureTypeI18nKey = (
  procedureType: string | null | undefined,
  noticeSubtype?: string | null,
): string => {
  if (procedureType && PROCEDURE_LABELS_I18N_KEYS[procedureType]) {
    return PROCEDURE_LABELS_I18N_KEYS[procedureType];
  }
  if (noticeSubtype && NO_PROCEDURE_SUBTYPES.has(noticeSubtype)) {
    return noticeSubtype.startsWith('pin')
      ? 'tenderator.detail.procedureTypes.notYetDeclaredPriorInfo'
      : 'tenderator.detail.procedureTypes.inheritsFromOriginal';
  }
  return 'tenderator.detail.procedureTypes.notDeclaredInNotice';
};

interface TenderSummary {
  en_title?: string | null;
  one_liner: string;
  what: string;
  who: string;
  value: string;
  deadline: string;
  key_requirements: string[];
  award_focus: string;
}

interface SMEAnalysis {
  sme_friendly_score: number;
  barriers: string[];
  opportunities: string[];
  recommendation: string;
  consortium_suggestion: boolean;
  score_breakdown?: Record<string, number>;
  confidence?: number;
}

// Transform backend SME response to frontend format
interface BackendSMEResponse {
  sme_suitability_score?: number;
  risk_factors?: string[];
  recommendations?: string[];
  score_breakdown?: Record<string, number>;
  confidence?: number;
}

const transformSmeResponse = (data: BackendSMEResponse): SMEAnalysis => {
  const score = data.sme_suitability_score ?? 0;
  const risks = data.risk_factors ?? [];
  const recommendations = data.recommendations ?? [];

  // Generate a recommendation string based on score
  let recommendation = '';
  if (score >= 80) {
    recommendation = 'This tender is highly suitable for SMEs. The requirements and scale align well with typical SME capabilities.';
  } else if (score >= 60) {
    recommendation = 'This tender has moderate SME suitability. Consider the barriers carefully and prepare a strong bid.';
  } else if (score >= 40) {
    recommendation = 'This tender presents some challenges for SMEs. Consortium formation or subcontracting may help.';
  } else {
    recommendation = 'This tender may be challenging for SMEs due to scale or complexity. Careful evaluation is advised.';
  }

  // Determine if consortium is suggested (score below 50 or high value)
  const consortiumSuggestion = score < 50 || risks.some(r =>
    r.toLowerCase().includes('value') ||
    r.toLowerCase().includes('turnover') ||
    r.toLowerCase().includes('capacity')
  );

  return {
    sme_friendly_score: score,
    barriers: risks,
    opportunities: recommendations,
    recommendation,
    consortium_suggestion: consortiumSuggestion,
    score_breakdown: data.score_breakdown,
    confidence: data.confidence
  };
};

interface TenderDetailProps {
  tender: Tender;
  match?: TenderMatch | null;
  onBack: () => void;
  onSave?: () => void;
  onDismiss?: () => void;
  onViewChecklist: () => void;
  onAskChatbot: (question?: string) => void;
}

interface RegulatoryRisk {
  risk_level: string;
  technical_regulations: Array<{
    notification_number: number;
    reference?: string;
    title: string;
    country: string;
    status: string;
    source_url?: string;
  }>;
  trade_barriers: Array<{
    notification_id: string;
    title: string;
    country: string;
    product_area?: string;
    source_url?: string;
  }>;
}

export const TenderDetail = ({
  tender,
  match,
  onBack,
  onSave,
  onDismiss,
  onViewChecklist,
  onAskChatbot,
}: TenderDetailProps) => {
  const { token } = useAuth();
  const { t } = useTranslation();
  const [summary, setSummary] = useState<TenderSummary | null>(null);
  const [smeAnalysis, setSmeAnalysis] = useState<SMEAnalysis | null>(null);
  const [regulatoryRisk, setRegulatoryRisk] = useState<RegulatoryRisk | null>(null);
  const [isLoadingSummary, setIsLoadingSummary] = useState(false);
  const [isLoadingSme, setIsLoadingSme] = useState(false);
  const [activeTab, setActiveTab] = useState<'overview' | 'analysis' | 'criteria'>('overview');

  // Fetch AI summary
  useEffect(() => {
    const fetchSummary = async () => {
      setIsLoadingSummary(true);
      try {
        const response = await fetch(`${API_URL}/api/tenders/${tender.id}/summary`, {
          headers: { 'Authorization': `Bearer ${token}` },
        });

        if (response.ok) {
          const data = await response.json();
          setSummary(data);
        }
      } catch (err) {
        console.error('Failed to fetch summary:', err);
      } finally {
        setIsLoadingSummary(false);
      }
    };

    fetchSummary();
  }, [tender.id]);

  // Fetch SME analysis
  useEffect(() => {
    const fetchSmeAnalysis = async () => {
      setIsLoadingSme(true);
      try {
        const response = await fetch(`${API_URL}/api/tenders/${tender.id}/sme-score`, {
          headers: { 'Authorization': `Bearer ${token}` },
        });

        if (response.ok) {
          const data = await response.json();
          // Transform backend response to frontend format
          setSmeAnalysis(transformSmeResponse(data));
        }
      } catch (err) {
        console.error('Failed to fetch SME analysis:', err);
      } finally {
        setIsLoadingSme(false);
      }
    };

    fetchSmeAnalysis();
  }, [tender.id, token]);

  // Fetch regulatory risk data from DG GROW
  useEffect(() => {
    if (!tender.cpv_main) return;
    const fetchRegulatoryRisk = async () => {
      try {
        const params = new URLSearchParams();
        if (tender.buyer_country) params.set('country', tender.buyer_country);
        const response = await fetch(
          `${API_URL}/api/dg-grow/regulatory-risks/${encodeURIComponent(tender.cpv_main)}${params.toString() ? '?' + params.toString() : ''}`,
          { headers: { 'Authorization': `Bearer ${token}` } },
        );
        if (response.ok) {
          const data = await response.json();
          setRegulatoryRisk(data);
        }
      } catch (err) {
        console.error('Failed to fetch regulatory risk:', err);
      }
    };
    fetchRegulatoryRisk();
  }, [tender.cpv_main, tender.buyer_country, token]);

  const getRiskBadgeClass = (level: string): string => {
    if (level === 'high') return 'tender-detail__badge--risk-high';
    if (level === 'medium') return 'tender-detail__badge--risk-medium';
    return 'tender-detail__badge--risk-low';
  };

  const getSectorName = (cpvCode: string): string => {
    if (!cpvCode) return t('tenderator.detail.unknown');
    const prefix = cpvCode.substring(0, 2);
    const key = CPV_SECTORS_I18N_KEYS[prefix] || 'tenderator.detail.cpvSectors.otherServices';
    return t(key);
  };

  const formatValue = (value: number | null, currency: string): string => {
    if (!value) return t('tenderator.detail.notSpecified');
    return new Intl.NumberFormat(uiDateLocale(), {
      style: 'currency',
      currency: currency || 'EUR',
      minimumFractionDigits: 0,
      maximumFractionDigits: 0,
    }).format(value);
  };

  const formatDate = (dateStr: string | null): string => {
    if (!dateStr) return t('tenderator.detail.notSpecified');
    return new Date(dateStr).toLocaleDateString(uiDateLocale(), {
      day: 'numeric',
      month: 'long',
      year: 'numeric',
    });
  };

  const getDaysUntilDeadline = (deadline: string | null): number | null => {
    if (!deadline) return null;
    const now = new Date();
    const deadlineDate = new Date(deadline);
    const diffTime = deadlineDate.getTime() - now.getTime();
    return Math.ceil(diffTime / (1000 * 60 * 60 * 24));
  };

  // Convert publication number to TED URL
  // Handles formats:
  // - "00869174-2025" (TED SPARQL format) -> direct use
  // - "2025/S 023-000023" (OJ format) -> convert to "000023-2025"
  const getTedUrl = (pubNumber: string | null, tedUrl: string | null): string => {
    // If we have a direct TED URL, use it
    if (tedUrl) return tedUrl;

    if (!pubNumber) return 'https://ted.europa.eu';

    // Format 1: TED SPARQL format "NNNNNNNN-YYYY" (e.g., "00869174-2025")
    const tedSparqlMatch = pubNumber.match(/^(\d{8})-(\d{4})$/);
    if (tedSparqlMatch) {
      return `https://ted.europa.eu/en/notice/-/detail/${pubNumber}`;
    }

    // Format 2: OJ format "YYYY/S NNN-NNNNNN" (e.g., "2025/S 023-000023")
    const ojMatch = pubNumber.match(/(\d{4})\/S\s*\d+-(\d+)/);
    if (ojMatch) {
      const year = ojMatch[1];
      const noticeNum = ojMatch[2].padStart(8, '0');
      return `https://ted.europa.eu/en/notice/-/detail/${noticeNum}-${year}`;
    }

    // Format 3: Simple format with any digit count "N+-YYYY"
    const simpleMatch = pubNumber.match(/^(\d+)-(\d{4})$/);
    if (simpleMatch) {
      return `https://ted.europa.eu/en/notice/-/detail/${pubNumber}`;
    }

    // Fallback to search
    return `https://ted.europa.eu/en/search/result?q=${encodeURIComponent(pubNumber)}`;
  };

  const daysLeft = getDaysUntilDeadline(tender.submission_deadline);

  const getScoreClass = (score: number): string => {
    if (score >= 70) return 'tender-detail__score--high';
    if (score >= 40) return 'tender-detail__score--medium';
    return 'tender-detail__score--low';
  };

  return (
    <div className="tender-detail">
      {/* Back Button */}
      <button className="tender-detail__back" onClick={onBack}>
        <span className="mdi mdi-arrow-left"></span>
        {t('tenderator.detail.backToList')}
      </button>

      {/* Header */}
      <div className="tender-detail__header">
        <div className="tender-detail__header-main">
          <div className="tender-detail__badges">
            <span className="tender-detail__badge tender-detail__badge--country">
              {tender.buyer_country}
            </span>
            <span className="tender-detail__badge tender-detail__badge--sector">
              {getSectorName(tender.cpv_main)}
            </span>
            <span className={`tender-detail__badge tender-detail__badge--status tender-detail__badge--${tender.status}`}>
              {tenderStatusLabel(t, tender.status)}
            </span>
            {regulatoryRisk && regulatoryRisk.risk_level !== 'low' && (
              <span className={`tender-detail__badge ${getRiskBadgeClass(regulatoryRisk.risk_level)}`}>
                <span className="mdi mdi-shield-alert-outline"></span>
                {t(regulatoryRisk.risk_level === 'high' ? 'tenderator.detail.riskLevelHigh' : 'tenderator.detail.riskLevelMedium')} {t('tenderator.detail.regulatoryRisk')}
              </span>
            )}
          </div>
          {/* Show the English-translated title when summary.en_title is
              present AND differs from the raw title (i.e. the source was
              not English). The raw title is preserved below as the
              "Original" line so users can still see the source text. */}
          {summary?.en_title && summary.en_title !== tender.title ? (
            <>
              <h1 className="tender-detail__title">{summary.en_title}</h1>
              <p className="tender-detail__title-original">
                <span className="mdi mdi-translate" aria-hidden="true"></span>
                {t('tenderator.detail.originalTitle')}: {tender.title}
              </p>
            </>
          ) : (
            <h1 className="tender-detail__title">{tender.title}</h1>
          )}
          <p className="tender-detail__publication">
            <span className="mdi mdi-identifier"></span>
            {tender.publication_number}
          </p>
        </div>

        {/* Quick Stats */}
        <div className="tender-detail__quick-stats">
          {match && match.match_score != null && (
            <div className={`tender-detail__stat tender-detail__match-score ${getScoreClass(match.match_score)}`}>
              <span className="mdi mdi-target"></span>
              <span className="tender-detail__stat-value">{Math.round(match.match_score) || 0}%</span>
              <span className="tender-detail__stat-label">{t('tenderator.detail.match')}</span>
            </div>
          )}
          {tender.sme_suitability_score != null && !isNaN(tender.sme_suitability_score) && (
            <div className="tender-detail__stat tender-detail__sme-score">
              <span className="mdi mdi-account-check"></span>
              <span className="tender-detail__stat-value">{Math.round(tender.sme_suitability_score) || 0}</span>
              <span className="tender-detail__stat-label">{t('tenderator.detail.smeScore')}</span>
            </div>
          )}
        </div>
      </div>

      {/* Key Info Grid */}
      <div className="tender-detail__key-info">
        <div className="tender-detail__info-card">
          <span className="mdi mdi-domain"></span>
          <div>
            <span className="tender-detail__info-label">{t('tenderator.detail.contractingAuthority')}</span>
            <span className="tender-detail__info-value">{tender.buyer_name}</span>
          </div>
        </div>
        <div className="tender-detail__info-card">
          <span className="mdi mdi-currency-eur"></span>
          <div>
            <span className="tender-detail__info-label">{t('tenderator.detail.estimatedValue')}</span>
            <span className="tender-detail__info-value">{formatValue(tender.estimated_value, tender.currency)}</span>
          </div>
        </div>
        <div className={`tender-detail__info-card ${daysLeft !== null && daysLeft <= 14 ? 'tender-detail__info-card--urgent' : ''}`}>
          <span className="mdi mdi-calendar-clock"></span>
          <div>
            <span className="tender-detail__info-label">{t('tenderator.detail.submissionDeadline')}</span>
            <span className="tender-detail__info-value">
              {formatDate(tender.submission_deadline)}
              {daysLeft !== null && (
                <span className="tender-detail__days-left">
                  ({daysLeft > 0 ? t('tenderator.detail.daysLeft', { count: daysLeft }) : daysLeft === 0 ? t('tenderator.detail.dueToday') : t('tenderator.detail.expired')})
                </span>
              )}
            </span>
          </div>
        </div>
        {tender.questions_deadline && (
          <div className="tender-detail__info-card">
            <span className="mdi mdi-comment-question-outline"></span>
            <div>
              <span className="tender-detail__info-label">{t('tenderator.detail.questionsDeadline')}</span>
              <span className="tender-detail__info-value">{formatDate(tender.questions_deadline)}</span>
            </div>
          </div>
        )}
        <div className="tender-detail__info-card">
          <span className="mdi mdi-file-document"></span>
          <div>
            <span className="tender-detail__info-label">{t('tenderator.detail.procedureType')}</span>
            <span className="tender-detail__info-value">
              {t(getProcedureTypeI18nKey(tender.procedure_type, tender.notice_subtype))}
            </span>
          </div>
        </div>
      </div>

      {/* Action Buttons */}
      <div className="tender-detail__actions">
        {onSave && (
          <button
            className={`tender-detail__action-btn ${match?.is_saved ? 'tender-detail__action-btn--saved' : ''}`}
            onClick={onSave}
          >
            <span className={`mdi ${match?.is_saved ? 'mdi-bookmark' : 'mdi-bookmark-outline'}`}></span>
            {t(match?.is_saved ? 'tenderator.detail.saved' : 'tenderator.detail.save')}
          </button>
        )}
        <button className="tender-detail__action-btn tender-detail__action-btn--primary" onClick={onViewChecklist}>
          <span className="mdi mdi-clipboard-check"></span>
          {t('tenderator.detail.viewChecklist')}
        </button>
        <button className="tender-detail__action-btn" onClick={() => onAskChatbot()}>
          <span className="mdi mdi-chat-question"></span>
          {t('tenderator.detail.askAI')}
        </button>
        <a
          href={getTedUrl(tender.publication_number, tender.ted_url ?? null)}
          target="_blank"
          rel="noopener noreferrer"
          className="tender-detail__action-btn"
        >
          <span className="mdi mdi-open-in-new"></span>
          {t('tenderator.detail.viewOnTED')}
        </a>
        {onDismiss && (
          <button className="tender-detail__action-btn tender-detail__action-btn--dismiss" onClick={onDismiss}>
            <span className="mdi mdi-eye-off"></span>
            {t('tenderator.detail.dismiss')}
          </button>
        )}
      </div>

      {/* Tabs */}
      <div className="tender-detail__tabs">
        <button
          className={`tender-detail__tab ${activeTab === 'overview' ? 'tender-detail__tab--active' : ''}`}
          onClick={() => setActiveTab('overview')}
        >
          {t('tenderator.detail.tabs.overview')}
        </button>
        <button
          className={`tender-detail__tab ${activeTab === 'analysis' ? 'tender-detail__tab--active' : ''}`}
          onClick={() => setActiveTab('analysis')}
        >
          {t('tenderator.detail.tabs.smeAnalysis')}
        </button>
        <button
          className={`tender-detail__tab ${activeTab === 'criteria' ? 'tender-detail__tab--active' : ''}`}
          onClick={() => setActiveTab('criteria')}
        >
          {t('tenderator.detail.tabs.awardCriteria')}
        </button>
      </div>

      {/* Tab Content */}
      <div className="tender-detail__content">
        {activeTab === 'overview' && (
          <div className="tender-detail__overview">
            {/* AI Summary */}
            <div className="tender-detail__section">
              <h3><span className="mdi mdi-robot"></span> {t('tenderator.detail.aiSummary')}</h3>
              {isLoadingSummary ? (
                <div className="tender-detail__loading">
                  <span className="mdi mdi-loading mdi-spin"></span>
                  {t('tenderator.detail.generatingSummary')}
                </div>
              ) : summary ? (
                <div className="tender-detail__summary">
                  <p className="tender-detail__one-liner">{summary.one_liner}</p>
                  <div className="tender-detail__summary-grid">
                    <div className="tender-detail__summary-item">
                      <span className="tender-detail__summary-label" title={t('tenderator.detail.tooltip.what')}>{t('tenderator.detail.what')}</span>
                      <span className="tender-detail__summary-value">{summary.what}</span>
                    </div>
                    <div className="tender-detail__summary-item">
                      <span className="tender-detail__summary-label" title={t('tenderator.detail.tooltip.who')}>{t('tenderator.detail.who')}</span>
                      <span className="tender-detail__summary-value">{summary.who}</span>
                    </div>
                    <div className="tender-detail__summary-item">
                      <span className="tender-detail__summary-label" title={t('tenderator.detail.tooltip.value')}>{t('tenderator.detail.value')}</span>
                      <span className="tender-detail__summary-value">{summary.value}</span>
                    </div>
                    <div className="tender-detail__summary-item">
                      <span className="tender-detail__summary-label" title={t('tenderator.detail.tooltip.deadline')}>{t('tenderator.detail.deadline')}</span>
                      <span className="tender-detail__summary-value">{summary.deadline}</span>
                    </div>
                  </div>
                  {(() => {
                    const reqs = (summary.key_requirements || [])
                      .map((r) => (typeof r === 'string' ? r.trim() : ''))
                      .filter((r) => r && r !== 'requirement 1' && r !== 'requirement 2' && r !== 'requirement 3');
                    return reqs.length > 0 ? (
                      <div className="tender-detail__requirements">
                        <span className="tender-detail__summary-label" title={t('tenderator.detail.tooltip.keyRequirements')}>{t('tenderator.detail.keyRequirements')}</span>
                        <ul>
                          {reqs.map((req, idx) => (
                            <li key={idx}>{req}</li>
                          ))}
                        </ul>
                      </div>
                    ) : null;
                  })()}
                  {summary.award_focus && (
                    <div className="tender-detail__award-focus">
                      <span className="mdi mdi-lightbulb"></span>
                      {summary.award_focus}
                    </div>
                  )}
                </div>
              ) : (
                <p className="tender-detail__no-data">{t('tenderator.detail.summaryNotAvailable')}</p>
              )}
            </div>

            {/* Description */}
            {tender.description && (
              <div className="tender-detail__section">
                <h3><span className="mdi mdi-text"></span> {t('tenderator.detail.description')}</h3>
                <p className="tender-detail__description">{tender.description}</p>
              </div>
            )}

            {/* CPV Codes — hide entirely when neither main nor secondary
                codes are present (TED parser sometimes returns notices
                without CPV; an empty section reads as broken). */}
            {(tender.cpv_main || (tender.cpv_codes && tender.cpv_codes.length > 0)) && (
              <div className="tender-detail__section">
                <h3 title={t('tenderator.detail.tooltip.cpvCodes')}><span className="mdi mdi-tag-multiple"></span> {t('tenderator.detail.cpvCodes')} <span className="mdi mdi-help-circle-outline" style={{opacity:0.4, fontSize:'0.85em', marginLeft:'0.3rem', verticalAlign:'middle'}} aria-hidden="true"></span></h3>
                <div className="tender-detail__cpv-list">
                  {tender.cpv_main && (
                    <div className="tender-detail__cpv-item tender-detail__cpv-item--main">
                      <span className="tender-detail__cpv-code">{tender.cpv_main}</span>
                      <span className="tender-detail__cpv-name">{getSectorName(tender.cpv_main)} ({t('tenderator.detail.main')})</span>
                    </div>
                  )}
                  {tender.cpv_codes && tender.cpv_codes.filter(c => c !== tender.cpv_main).map((code, idx) => (
                    <div key={idx} className="tender-detail__cpv-item">
                      <span className="tender-detail__cpv-code">{code}</span>
                      <span className="tender-detail__cpv-name">{getSectorName(code)}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* DG GROW Regulatory Alerts */}
            {regulatoryRisk && (regulatoryRisk.technical_regulations.length > 0 || regulatoryRisk.trade_barriers.length > 0) && (
              <div className="tender-detail__section">
                <h3>
                  <span className="mdi mdi-shield-alert"></span>
                  {t('tenderator.detail.regulatoryAlerts')}
                  <span className={`tender-detail__risk-badge tender-detail__risk-badge--${regulatoryRisk.risk_level}`}>
                    {t(`tenderator.detail.riskLevel${regulatoryRisk.risk_level.charAt(0).toUpperCase() + regulatoryRisk.risk_level.slice(1)}`)}
                  </span>
                </h3>

                {regulatoryRisk.technical_regulations.length > 0 && (
                  <div className="tender-detail__reg-group">
                    <h4 className="tender-detail__reg-group-title">
                      <span className="mdi mdi-file-document-alert"></span>
                      {t('tenderator.detail.trisRegulations', { count: regulatoryRisk.technical_regulations.length })}
                    </h4>
                    <div className="tender-detail__reg-list">
                      {regulatoryRisk.technical_regulations.map((reg, idx) => (
                        <div key={idx} className="tender-detail__reg-item">
                          <div className="tender-detail__reg-header">
                            <span className="tender-detail__reg-id">{reg.reference || `#${reg.notification_number}`}</span>
                            <span className={`tender-detail__reg-status tender-detail__reg-status--${reg.status}`}>
                              {reg.status}
                            </span>
                            <span className="tender-detail__reg-country">{reg.country}</span>
                          </div>
                          <p className="tender-detail__reg-title">{reg.title || t('tenderator.detail.untiledRegulation')}</p>
                          {reg.source_url && (
                            <a href={reg.source_url} target="_blank" rel="noopener noreferrer" className="tender-detail__reg-link">
                              {t('tenderator.detail.viewOnTRIS')} <span className="mdi mdi-open-in-new"></span>
                            </a>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {regulatoryRisk.trade_barriers.length > 0 && (
                  <div className="tender-detail__reg-group">
                    <h4 className="tender-detail__reg-group-title">
                      <span className="mdi mdi-earth-off"></span>
                      {t('tenderator.detail.tbtBarriers', { count: regulatoryRisk.trade_barriers.length })}
                    </h4>
                    <div className="tender-detail__reg-list">
                      {regulatoryRisk.trade_barriers.map((tbt, idx) => (
                        <div key={idx} className="tender-detail__reg-item">
                          <div className="tender-detail__reg-header">
                            <span className="tender-detail__reg-id">{tbt.notification_id}</span>
                            <span className="tender-detail__reg-country">{tbt.country}</span>
                            {tbt.product_area && (
                              <span className="tender-detail__reg-sector">{tbt.product_area}</span>
                            )}
                          </div>
                          <p className="tender-detail__reg-title">{tbt.title || t('tenderator.detail.tradeBarrierNotification')}</p>
                          {tbt.source_url && (
                            <a href={tbt.source_url} target="_blank" rel="noopener noreferrer" className="tender-detail__reg-link">
                              {t('tenderator.detail.viewDetails')} <span className="mdi mdi-open-in-new"></span>
                            </a>
                          )}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                <button
                  className="tender-detail__ask-btn"
                  onClick={() => onAskChatbot(t('tenderator.detail.askAboutRegulatoryRisks', { techRegs: regulatoryRisk.technical_regulations.length, tbtBarriers: regulatoryRisk.trade_barriers.length }))}
                >
                  <span className="mdi mdi-chat-question"></span>
                  {t('tenderator.detail.askAboutRegRisks')}
                </button>
              </div>
            )}
          </div>
        )}

        {activeTab === 'analysis' && (
          <div className="tender-detail__analysis">
            {isLoadingSme ? (
              <div className="tender-detail__loading">
                <span className="mdi mdi-loading mdi-spin"></span>
                {t('tenderator.detail.analyzingSME')}
              </div>
            ) : smeAnalysis ? (
              <>
                {/* SME Score Card */}
                <div className="tender-detail__sme-card">
                  <div className={`tender-detail__sme-score-circle ${getScoreClass(smeAnalysis.sme_friendly_score ?? 0)}`}>
                    <span className="tender-detail__sme-score-value">{Math.round(smeAnalysis.sme_friendly_score ?? 0) || 0}</span>
                    <span className="tender-detail__sme-score-label">{t('tenderator.detail.smeScore')}</span>
                  </div>
                  <p className="tender-detail__sme-recommendation">{smeAnalysis.recommendation}</p>
                  {smeAnalysis.consortium_suggestion && (
                    <div className="tender-detail__consortium-tip">
                      <span className="mdi mdi-account-group"></span>
                      {t('tenderator.detail.considerConsortium')}
                    </div>
                  )}
                </div>

                {/* Score Breakdown */}
                {smeAnalysis.score_breakdown && Object.keys(smeAnalysis.score_breakdown).length > 0 && (
                  <div className="tender-detail__section">
                    <h3><span className="mdi mdi-chart-bar"></span> {t('tenderator.detail.scoreBreakdown')}</h3>
                    <div className="tender-detail__score-breakdown">
                      {Object.entries(smeAnalysis.score_breakdown).map(([category, score]) => (
                        <div key={category} className="tender-detail__breakdown-item">
                          <div className="tender-detail__breakdown-header">
                            <span className="tender-detail__breakdown-category">{category}</span>
                            <span className="tender-detail__breakdown-score">{score}/100</span>
                          </div>
                          <div className="tender-detail__breakdown-bar">
                            <div
                              className={`tender-detail__breakdown-fill ${score >= 70 ? 'high' : score >= 40 ? 'medium' : 'low'}`}
                              style={{ width: `${score}%` }}
                            ></div>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Barriers */}
                {smeAnalysis.barriers && smeAnalysis.barriers.length > 0 && (
                  <div className="tender-detail__section">
                    <h3><span className="mdi mdi-alert-circle-outline"></span> {t('tenderator.detail.potentialBarriers')}</h3>
                    <ul className="tender-detail__barrier-list">
                      {smeAnalysis.barriers.map((barrier, idx) => (
                        <li key={idx}>{barrier}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {/* Opportunities */}
                {smeAnalysis.opportunities && smeAnalysis.opportunities.length > 0 && (
                  <div className="tender-detail__section">
                    <h3><span className="mdi mdi-check-circle-outline"></span> {t('tenderator.detail.opportunities')}</h3>
                    <ul className="tender-detail__opportunity-list">
                      {smeAnalysis.opportunities.map((opp, idx) => (
                        <li key={idx}>{opp}</li>
                      ))}
                    </ul>
                  </div>
                )}

                <button
                  className="tender-detail__ask-btn"
                  onClick={() => onAskChatbot(t('tenderator.detail.askAboutSMESuitability'))}
                >
                  <span className="mdi mdi-chat-question"></span>
                  {t('tenderator.detail.askMoreDetails')}
                </button>
              </>
            ) : (
              <p className="tender-detail__no-data">{t('tenderator.detail.smeAnalysisNotAvailable')}</p>
            )}
          </div>
        )}

        {activeTab === 'criteria' && (
          <div className="tender-detail__criteria">
            {(() => {
              // Handle both array format (new) and object format (legacy)
              const criteriaArray = Array.isArray(tender.award_criteria)
                ? tender.award_criteria
                : tender.award_criteria && typeof tender.award_criteria === 'object' && Object.keys(tender.award_criteria).length > 0
                  ? Object.entries(tender.award_criteria).map(([type, weight]) => ({ type, weight: weight as number }))
                  : null;

              if (!criteriaArray || criteriaArray.length === 0) {
                // Subtype-aware fallback. The buyer's XML can omit criteria for
                // many legitimate reasons (PIN, contract modification, social
                // services, simplified concession notices). We surface the
                // primary criterion type when known, and a TED deep link.
                const subtype = tender.notice_subtype || '';
                let introKey = 'tenderator.detail.noCriteriaPublished';
                if (subtype.startsWith('pin')) {
                  introKey = 'tenderator.detail.pinNoCriteria';
                } else if (subtype === 'can-modif') {
                  introKey = 'tenderator.detail.contractModificationCriteria';
                } else if (subtype === 'cn-social') {
                  introKey = 'tenderator.detail.socialServicesCriteria';
                }
                const typeHint = tender.award_criteria_type && tender.award_criteria_type !== 'best-value'
                  ? ` ${t('tenderator.detail.primaryCriterionType')}: ${AWARD_CRITERIA_I18N_KEYS[tender.award_criteria_type] ? t(AWARD_CRITERIA_I18N_KEYS[tender.award_criteria_type]) : tender.award_criteria_type}.`
                  : '';
                return (
                  <div className="tender-detail__no-data">
                    <p>{t(introKey)}{typeHint}</p>
                    {tender.ted_url && (
                      <p>
                        <a href={tender.ted_url} target="_blank" rel="noreferrer">
                          {t('tenderator.detail.viewFullNoticeTED')} <span className="mdi mdi-open-in-new" aria-hidden="true" />
                        </a>
                      </p>
                    )}
                  </div>
                );
              }

              // Calculate aggregate weights by type
              const typeWeights: Record<string, number> = {};
              criteriaArray.forEach((c: { type?: string; weight?: number }) => {
                const type = (c.type || 'other').toLowerCase();
                typeWeights[type] = (typeWeights[type] || 0) + (c.weight || 0);
              });
              const qualityWeight = typeWeights['quality'] || 0;
              const priceWeight = typeWeights['price'] || 0;

              return (
                <>
                  <div className="tender-detail__criteria-chart">
                    {criteriaArray.map((criterion: { type?: string; name?: string; description?: string; weight?: number }, idx: number) => {
                      const weight = criterion.weight || 0;
                      const label = criterion.name || criterion.description || criterion.type || `Criterion ${idx + 1}`;
                      const displayLabel = label.length > 80 ? `${label.substring(0, 80)}...` : label;

                      return (
                        <div key={idx} className="tender-detail__criterion">
                          <div className="tender-detail__criterion-header">
                            <span className="tender-detail__criterion-type">{criterion.type || 'other'}</span>
                            <span className="tender-detail__criterion-name" title={label}>{displayLabel}</span>
                            {weight > 0 && <span className="tender-detail__criterion-weight">{weight}%</span>}
                          </div>
                          {weight > 0 && (
                            <div className="tender-detail__criterion-bar">
                              <div
                                className="tender-detail__criterion-fill"
                                style={{ width: `${Math.min(weight, 100)}%` }}
                              ></div>
                            </div>
                          )}
                          {criterion.description && criterion.description !== criterion.name && (
                            <p className="tender-detail__criterion-description">{criterion.description.substring(0, 200)}{criterion.description.length > 200 ? '...' : ''}</p>
                          )}
                        </div>
                      );
                    })}
                  </div>

                  <div className="tender-detail__criteria-advice">
                    <h4><span className="mdi mdi-lightbulb-on"></span> {t('tenderator.detail.biddingStrategy')}</h4>
                    {qualityWeight > 0 && priceWeight > 0 ? (
                      qualityWeight > priceWeight ? (
                        <p>
                          {t('tenderator.detail.prioritizesQuality', { quality: qualityWeight, price: priceWeight })}
                        </p>
                      ) : (
                        <p>
                          {t('tenderator.detail.prioritizesPrice', { price: priceWeight, quality: qualityWeight })}
                        </p>
                      )
                    ) : (
                      <p>
                        {t('tenderator.detail.reviewCriteriaStrategy')}
                        {tender.award_criteria_type && (
                          <> {t('tenderator.detail.primaryCriterionType')}: <strong>{AWARD_CRITERIA_I18N_KEYS[tender.award_criteria_type] ? t(AWARD_CRITERIA_I18N_KEYS[tender.award_criteria_type]) : tender.award_criteria_type}</strong>.</>
                        )}
                      </p>
                    )}
                  </div>

                  <button
                    className="tender-detail__ask-btn"
                    onClick={() => onAskChatbot(t('tenderator.detail.askBiddingAdvice', { criteria: criteriaArray.map((c: { type?: string; name?: string; weight?: number }) => `${c.type || 'other'}: ${c.name || 'unnamed'} (${c.weight || 0}%)`).join(', ') }))}
                  >
                    <span className="mdi mdi-chat-question"></span>
                    {t('tenderator.detail.getBiddingAdvice')}
                  </button>
                </>
              );
            })()}
          </div>
        )}
      </div>

      {/* Match Reasons */}
      {match?.match_reasons && match.match_reasons.length > 0 && (
        <div className="tender-detail__match-reasons">
          <h3><span className="mdi mdi-target"></span> {t('tenderator.detail.whyMatched')}</h3>
          <div className="tender-detail__reason-list">
            {match.match_reasons.map((reason, idx) => (
              <div key={idx} className="tender-detail__reason-item">
                <span className="mdi mdi-check-circle"></span>
                {reason}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
