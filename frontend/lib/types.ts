/**
 * Shapes returned by the DocFlow consent API.
 *
 * These mirror app/schemas/consent.py. When that file changes, this one must
 * change with it - there is no generated client, so the two are kept in step by
 * hand and by the runtime guards in api.ts.
 */

export type DocumentType =
  | "experience_letter"
  | "relieving_letter"
  | "salary_slip"
  | "form_16"
  | "pf_uan_details"
  | "offer_letter";

/** Human labels. A consent notice that says "form_16" is not "clear and plain". */
export const DOCUMENT_LABELS: Record<DocumentType, string> = {
  experience_letter: "Experience letter",
  relieving_letter: "Relieving letter",
  salary_slip: "Salary slips",
  form_16: "Form 16 (tax deduction certificate)",
  pf_uan_details: "Provident Fund / UAN details",
  offer_letter: "Offer letter",
};

/** Short plain-language explanation shown under each document name. */
export const DOCUMENT_DESCRIPTIONS: Record<DocumentType, string> = {
  experience_letter: "Confirms the dates and title of your employment.",
  relieving_letter: "Confirms that you completed your notice period and left.",
  salary_slip: "Your monthly pay statements.",
  form_16: "Your annual statement of tax deducted from salary.",
  pf_uan_details: "Your provident fund account and UAN number.",
  offer_letter: "The original offer you accepted.",
};

export interface ConsentNotice {
  transfer_id: string;
  employee_name: string;
  from_company: string;
  to_company: string;
  requested_documents: DocumentType[];
  notice_text: string;
  notice_version: string;
  notice_language: string;
  expires_at: string;
  otp_destination: string;
  purpose: "grant" | "withdrawal";
}

export interface OtpSent {
  sent_to: string;
  expires_at: string;
  sends_remaining: number;
}

export interface ConsentRecord {
  consent_id: string;
  transfer_id: string;
  kind: "grant" | "withdrawal";
  scope_documents: DocumentType[];
  granted_at: string;
  expires_at: string | null;
  notice_version: string;
  record_hash: string;
}

export interface ConsentDeclined {
  transfer_id: string;
  status: string;
  message: string;
}

export interface WithdrawalRequested {
  transfer_id: string;
  consent_token_id: string;
  sent_to: string;
  expires_at: string;
}

/** True when the decision response is a recorded consent rather than a refusal. */
export function isConsentRecord(
  value: ConsentRecord | ConsentDeclined,
): value is ConsentRecord {
  return "consent_id" in value;
}
