import { Badge } from "@/components/ui/feedback";
import {
  BALANCE_STATUS_LABELS,
  PO_STATUS_LABELS,
  PRODUCTION_STATUS_LABELS,
  QUOTATION_STATUS_LABELS,
  REQUISITION_STATUS_LABELS,
  type BalanceStatus,
  type DataSource,
  type POStatus,
  type ProductionStatus,
  type QuotationStatus,
  type RequisitionStatus,
} from "@/lib/api/types";

type Tone = "neutral" | "indigo" | "success" | "warning" | "danger";

/** Provenance label (Phase 1 §6.6): synthetic and imported records are always marked. */
export function SourceBadge({ source }: { source: DataSource | undefined }) {
  if (source === "synthetic")
    return (
      <Badge tone="warning" className="uppercase tracking-wide">
        Synthetic
      </Badge>
    );
  if (source === "import") return <Badge tone="neutral">Imported</Badge>;
  return null;
}

const BALANCE_TONE: Record<BalanceStatus, Tone> = {
  OK: "success",
  LOW: "warning",
  BELOW_SAFETY: "danger",
  OUT: "danger",
  EMPTY: "neutral",
};

export function BalanceStatusBadge({ status }: { status: BalanceStatus }) {
  return <Badge tone={BALANCE_TONE[status]}>{BALANCE_STATUS_LABELS[status]}</Badge>;
}

const PO_TONE: Record<POStatus, Tone> = {
  draft: "neutral",
  pending_approval: "warning",
  approved: "indigo",
  ordered: "indigo",
  partially_received: "indigo",
  received: "success",
  cancelled: "neutral",
};

export function POStatusBadge({ status }: { status: POStatus }) {
  return <Badge tone={PO_TONE[status]}>{PO_STATUS_LABELS[status]}</Badge>;
}

const REQ_TONE: Record<RequisitionStatus, Tone> = {
  draft: "neutral",
  submitted: "warning",
  approved: "indigo",
  rejected: "danger",
  converted: "success",
  cancelled: "neutral",
};

export function RequisitionStatusBadge({ status }: { status: RequisitionStatus }) {
  return <Badge tone={REQ_TONE[status]}>{REQUISITION_STATUS_LABELS[status]}</Badge>;
}

const QUOTE_TONE: Record<QuotationStatus, Tone> = {
  received: "indigo",
  accepted: "success",
  rejected: "neutral",
};

export function QuotationStatusBadge({ status, expired }: { status: QuotationStatus; expired?: boolean }) {
  if (expired && status === "received") return <Badge tone="neutral">Expired</Badge>;
  return <Badge tone={QUOTE_TONE[status]}>{QUOTATION_STATUS_LABELS[status]}</Badge>;
}

const PROD_TONE: Record<ProductionStatus, Tone> = {
  draft: "neutral",
  planned: "neutral",
  released: "indigo",
  in_progress: "warning",
  completed: "success",
  cancelled: "neutral",
};

export function ProductionStatusBadge({ status }: { status: ProductionStatus }) {
  return <Badge tone={PROD_TONE[status]}>{PRODUCTION_STATUS_LABELS[status]}</Badge>;
}
