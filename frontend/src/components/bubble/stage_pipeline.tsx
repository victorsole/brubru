/**
 * Stage Pipeline Component
 *
 * Visual representation of legislative procedure stages.
 * Shows: Proposal → Committee → Plenary → Trilogue → Adopted
 */

import Icon from '@mdi/react';
import { useTranslation } from 'react-i18next';
import { mdiCheck, mdiCircle } from '@mdi/js';
import './stage_pipeline.css';

interface StagePipelineProps {
  currentStatus: string;
  procedureRef?: string | null;
  compact?: boolean;
}

// Map status to pipeline stage
const getStageFromStatus = (status: string): number => {
  const statusLower = status.toLowerCase().replace(/_/g, ' ');

  // Stage 0: Proposal/Announced
  if (statusLower.includes('announced') || statusLower.includes('proposal')) {
    return 0;
  }

  // Stage 1: Committee/Tabled/Legislative Initiative
  if (
    statusLower.includes('tabled') ||
    statusLower.includes('committee') ||
    statusLower.includes('legislative initiative')
  ) {
    return 1;
  }

  // Stage 2: Plenary vote (1st reading position adopted)
  if (
    statusLower.includes('plenary') ||
    statusLower.includes('1st reading') ||
    statusLower.includes('first reading') ||
    statusLower.includes('awaiting parliament')
  ) {
    return 2;
  }

  // Stage 3: Close to adoption/Trilogue
  if (statusLower.includes('close to adoption') || statusLower.includes('trilogue')) {
    return 3;
  }

  // Stage 4: Adopted/Completed/In Force
  if (
    statusLower.includes('adopted') ||
    statusLower.includes('completed') ||
    statusLower.includes('in force')
  ) {
    return 4;
  }

  // Blocked/Withdrawn - show at current perceived stage
  if (statusLower.includes('blocked')) {
    return 1; // Usually blocked at committee stage
  }

  if (statusLower.includes('withdrawn') || statusLower.includes('rejected')) {
    return -1; // Special case - ended without adoption
  }

  return 0; // Default to first stage
};

const stages = [
  { id: 0, labelKey: 'stagePipeline.proposal', label: 'Proposal', shortKey: 'stagePipeline.proposalShort', shortLabel: 'Prop' },
  { id: 1, labelKey: 'stagePipeline.committee', label: 'Committee', shortKey: 'stagePipeline.committeeShort', shortLabel: 'Comm' },
  { id: 2, labelKey: 'stagePipeline.plenary', label: 'Plenary', shortKey: 'stagePipeline.plenaryShort', shortLabel: 'Plen' },
  { id: 3, labelKey: 'stagePipeline.trilogue', label: 'Trilogue', shortKey: 'stagePipeline.trilogueShort', shortLabel: 'Tril' },
  { id: 4, labelKey: 'stagePipeline.adopted', label: 'Adopted', shortKey: 'stagePipeline.adoptedShort', shortLabel: 'Adpt' },
];

export const StagePipeline = ({ currentStatus, procedureRef, compact = false }: StagePipelineProps) => {
  const { t } = useTranslation();
  // Parliament's own texts have no trilogue: "close to adoption" means the plenary vote is next.
  const parliamentText = /\((INI|INL|RSP)\)/.test(procedureRef ?? '');
  const stage = getStageFromStatus(currentStatus);
  const currentStage = parliamentText && stage === 3 ? 2 : stage;
  const shownStages = parliamentText ? stages.filter((s) => s.id !== 3) : stages;
  const isWithdrawn = currentStatus.toLowerCase().includes('withdrawn');
  const isBlocked = currentStatus.toLowerCase().includes('blocked');

  const isRejected = currentStatus.toLowerCase().includes('rejected');

  if (isWithdrawn || isRejected) {
    return (
      <div className={`stage-pipeline ${compact ? 'stage-pipeline--compact' : ''}`}>
        <div className="stage-pipeline__withdrawn">
          <span className="stage-pipeline__withdrawn-label">{t(isRejected ? 'amendmentsTab.statusRejected' : 'amendmentsTab.statusWithdrawn')}</span>
        </div>
      </div>
    );
  }

  return (
    <div className={`stage-pipeline ${compact ? 'stage-pipeline--compact' : ''}`}>
      <div className="stage-pipeline__track">
        {shownStages.map((stage, idx) => {
          const isCompleted = stage.id < currentStage;
          const isCurrent = stage.id === currentStage;
          const isPending = stage.id > currentStage;

          return (
            <div key={stage.id} className="stage-pipeline__stage-wrapper">
              {/* Connector line (except for first stage) */}
              {idx > 0 && (
                <div
                  className={`stage-pipeline__connector ${
                    isCompleted || isCurrent ? 'stage-pipeline__connector--active' : ''
                  }`}
                />
              )}

              {/* Stage node */}
              <div
                className={`stage-pipeline__stage ${
                  isCompleted ? 'stage-pipeline__stage--completed' : ''
                } ${isCurrent ? 'stage-pipeline__stage--current' : ''} ${
                  isPending ? 'stage-pipeline__stage--pending' : ''
                } ${isCurrent && isBlocked ? 'stage-pipeline__stage--blocked' : ''}`}
              >
                <div className="stage-pipeline__node">
                  {isCompleted ? (
                    <Icon path={mdiCheck} size={compact ? 0.5 : 0.6} />
                  ) : (
                    <Icon path={mdiCircle} size={compact ? 0.3 : 0.4} />
                  )}
                </div>
                <span className="stage-pipeline__label">
                  {compact ? t(stage.shortKey, stage.shortLabel) : t(stage.labelKey, stage.label)}
                </span>
                {isCurrent && isBlocked && (
                  <span className="stage-pipeline__blocked-indicator">{t('myFilesTab.blocked')}</span>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};
