// frontend/src/components/tenders/tender_status.ts
// The one mapping from a stored tender status to the words shown for it.
import type { TFunction } from 'i18next';

const STATUS_KEYS: Record<string, string> = {
  open: 'tenderator.feed.status.open',
  forthcoming: 'tenderator.unifiedFeed.statusForthcoming',
  closed: 'tenderator.feed.status.closed',
  awarded: 'tenderator.feed.status.awarded',
  cancelled: 'tenderator.feed.status.cancelled',
  unknown: 'tenderator.feed.status.unknown',
};

export const tenderStatusLabel = (t: TFunction, status: string): string => {
  const key = STATUS_KEYS[status.toLowerCase()];
  return key ? t(key) : status;
};
