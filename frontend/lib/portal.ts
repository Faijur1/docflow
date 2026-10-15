/**
 * Authenticated client for the company portal and the admin console.
 *
 * TWO THINGS EVERY REQUEST HERE MUST DO
 * -------------------------------------
 * 1. credentials: "include" - the session lives in an HttpOnly cookie, which
 *    the browser will not attach to a cross-origin request unless asked. The
 *    API must also name this exact origin in its CORS allowlist; a wildcard is
 *    rejected by browsers when credentials are included, which is a useful
 *    accident.
 *
 * 2. The CSRF header on writes. The backend refuses a cookie-authenticated
 *    POST, PUT, PATCH or DELETE without it. That is what makes a cross-site
 *    form post useless even if SameSite were somehow bypassed.
 *
 * No token is ever read or stored by this code. There is nothing here for an
 * XSS to steal, which is the whole reason for using a cookie.
 */

const API_BASE = (process.env.NEXT_PUBLIC_API_URL ?? "").replace(/\/+$/, "");

const CSRF_HEADER = "X-Requested-With";
const CSRF_VALUE = "DocFlowPortal";

export class PortalError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "PortalError";
    this.status = status;
  }

  /** True when the caller should be sent back to sign in. */
  get isUnauthenticated(): boolean {
    return this.status === 401;
  }
}

async function call<T>(
  path: string,
  init: RequestInit & { method?: string } = {},
): Promise<T> {
  if (!API_BASE) {
    throw new PortalError("This portal is not configured correctly.", 0);
  }

  const method = init.method ?? "GET";
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(init.headers as Record<string, string> | undefined),
  };

  // Only writes need it, but sending it always is harmless and removes a way
  // to forget it on a new endpoint.
  headers[CSRF_HEADER] = CSRF_VALUE;

  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      method,
      headers,
      // Send and accept the session cookie.
      credentials: "include",
      cache: "no-store",
    });
  } catch {
    throw new PortalError(
      "We couldn't reach the service. Check your connection and try again.",
      0,
    );
  }

  if (response.status === 204) return undefined as T;

  const body = await response.json().catch(() => null);

  if (!response.ok) throw errorFrom(body, response.status);

  return body as T;
}

/**
 * The API's error shape, in one place.
 *
 * Shared by all three transports below. The JSON helper, the upload and the
 * download fail in exactly the same way as far as a caller is concerned, and
 * the alternative is three copies of this that drift apart.
 */
function errorFrom(body: unknown, status: number): PortalError {
  const error = (body as {
    error?: { message?: string; details?: { field?: string; reason?: string }[] };
  } | null)?.error;

  const message = error?.message ?? "Something went wrong.";

  // A 422 names the field and the reason, and dropping them left the user
  // with "Invalid request payload." and no way to tell WHICH field. The API
  // deliberately returns reasons but never the submitted values, so this is
  // safe to show: it is the difference between an unactionable error and one
  // that says the phone number needs a country code.
  const details = error?.details;
  if (details?.length) {
    const reasons = details
      .map((detail) =>
        detail.reason
          ? // Pydantic prefixes these; the user does not need the machinery.
            detail.reason.replace(/^Value error,\s*/, "")
          : null,
      )
      .filter((reason): reason is string => Boolean(reason));

    if (reasons.length) return new PortalError(reasons.join(" "), status);
  }

  return new PortalError(message, status);
}

/** An error response always carries JSON, even when success would not. */
async function errorFromResponse(response: Response): Promise<PortalError> {
  const body = await response.json().catch(() => null);
  return errorFrom(body, response.status);
}

function unreachable(): PortalError {
  return new PortalError(
    "We couldn't reach the service. Check your connection and try again.",
    0,
  );
}

// -----------------------------------------------------------------------------
// Types
// -----------------------------------------------------------------------------

export interface SessionUser {
  id: string | null;
  email: string;
  full_name: string;
  role: string;
  /**
   * The branch this person belongs to, when their company uses branches.
   *
   * The portal needs it for more than a label. A member assigned to a branch
   * sees only that branch's releases, so a short list has to be explained; an
   * unexplained empty table reads as a broken product rather than a policy.
   */
  location_id: string | null;
  location_name: string | null;
}

export interface Session {
  user: SessionUser | null;
  company_id: string;
  company_name: string;
  company_status: string;
  expires_at: string | null;
}

export interface AdminSession {
  id: string;
  email: string;
  full_name: string;
  expires_at: string | null;
}

export interface VerificationDecision {
  id: string;
  decision: string;
  reason: string | null;
  evidence: Record<string, unknown>;
  decided_at: string;
  admin_id: string;
}

export interface CompanyReview {
  id: string;
  legal_name: string;
  cin: string | null;
  pan: string | null;
  gstin: string | null;
  contact_email: string;
  contact_phone: string | null;
  verified_domain: string | null;
  status: string;
  status_reason: string | null;
  verified_at: string | null;
  created_at: string;
  decisions: VerificationDecision[];
}

export interface CompanyReviewPage {
  companies: CompanyReview[];
  total: number;
  limit: number;
  offset: number;
}

// -----------------------------------------------------------------------------
// Company portal
// -----------------------------------------------------------------------------

export function login(email: string, password: string): Promise<Session> {
  return call<Session>("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export function logout(): Promise<void> {
  return call<void>("/api/v1/auth/logout", { method: "POST" });
}

export function currentSession(): Promise<Session> {
  return call<Session>("/api/v1/auth/session");
}

// -----------------------------------------------------------------------------
// Admin console
// -----------------------------------------------------------------------------

export function adminLogin(email: string, password: string): Promise<AdminSession> {
  return call<AdminSession>("/api/v1/admin/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export function adminLogout(): Promise<void> {
  return call<void>("/api/v1/admin/logout", { method: "POST" });
}

export function adminSession(): Promise<AdminSession> {
  return call<AdminSession>("/api/v1/admin/session");
}

export function listCompanies(
  status = "pending_verification",
): Promise<CompanyReviewPage> {
  return call<CompanyReviewPage>(
    `/api/v1/admin/companies?status=${encodeURIComponent(status)}`,
  );
}

export function reviewCompany(companyId: string): Promise<CompanyReview> {
  return call<CompanyReview>(
    `/api/v1/admin/companies/${encodeURIComponent(companyId)}`,
  );
}

export function decideCompany(
  companyId: string,
  input: {
    decision: "approved" | "rejected" | "suspended" | "reinstated";
    reason?: string;
    evidence?: Record<string, unknown>;
  },
): Promise<{ company_id: string; decision: string; status: string }> {
  return call(`/api/v1/admin/companies/${encodeURIComponent(companyId)}/decision`, {
    method: "POST",
    body: JSON.stringify({
      decision: input.decision,
      ...(input.reason ? { reason: input.reason } : {}),
      evidence: input.evidence ?? {},
    }),
  });
}

// -----------------------------------------------------------------------------
// Password reset
// -----------------------------------------------------------------------------
// Shared by company users and platform admins: one flow, so the form cannot
// reveal which kind of account an address belongs to.

export interface ResetTokenStatus {
  valid: boolean;
  account_type: "company_user" | "platform_admin";
}

/**
 * Ask for a reset link.
 *
 * Resolves the same way whether or not the address has an account - the API
 * answers identically on purpose, and this must not add a difference.
 */
export function requestPasswordReset(email: string): Promise<{ message: string }> {
  return call<{ message: string }>("/api/v1/auth/password-reset/request", {
    method: "POST",
    body: JSON.stringify({ email }),
  });
}

/** Check a link before showing the form, so an expired one says so up front. */
export function checkResetToken(token: string): Promise<ResetTokenStatus> {
  return call<ResetTokenStatus>(
    `/api/v1/auth/password-reset/${encodeURIComponent(token)}`,
  );
}

export function completePasswordReset(
  token: string,
  password: string,
): Promise<void> {
  return call<void>(`/api/v1/auth/password-reset/${encodeURIComponent(token)}`, {
    method: "POST",
    body: JSON.stringify({ password }),
  });
}

// -----------------------------------------------------------------------------
// Transfers
// -----------------------------------------------------------------------------
// Every call below is tenant-scoped by the backend from the session cookie.
// Nothing here sends a company id for the caller's own side, and nothing here
// should start doing so: a transfer the API declines to show must stay unseen,
// and a client-supplied tenant id is how that guarantee gets lost.

export type DocumentType =
  | "experience_letter"
  | "relieving_letter"
  | "salary_slip"
  | "form_16"
  | "pf_uan_details"
  | "offer_letter";

export type TransferStatus =
  | "requested"
  | "consent_pending"
  | "consented"
  | "in_progress"
  | "completed"
  | "failed"
  | "cancelled"
  | "expired";

export interface EmployeeReference {
  id: string;
  full_name: string;
  employee_code: string | null;
  employment_start: string | null;
  employment_end: string | null;
}

export interface TransferDocument {
  document_type: DocumentType;
  status: string;
  sender_checksum: string | null;
  receiver_checksum: string | null;
  sender_size_bytes: number | null;
  sent_at: string | null;
  received_at: string | null;
  failure_code: string | null;

  /** What kind of file is held, established by the magic-byte check at upload. */
  media_type: string | null;

  /**
   * When the receiving company took delivery. Both parties see this: it is the
   * handover record, and the sender seeing it is the point.
   */
  collected_at: string | null;

  /**
   * Whether DocFlow is holding bytes for this document right now.
   *
   * Drives both halves of the interface: the sender offers an upload while
   * this is false, and the receiver offers a download while it is true.
   * Collection clears it, because collection destroys the bytes.
   */
  in_custody: boolean;
}

export interface Assignment {
  id: string;
  transfer_id: string;
  claimed_by: string;
  /** Resolved within the holding company only, which is who may read this. */
  claimed_by_name: string | null;
  claimed_at: string;
  released_at: string | null;
}

export interface Transfer {
  id: string;
  from_company_id: string;
  to_company_id: string;
  from_company_name: string | null;
  to_company_name: string | null;
  employee: EmployeeReference | null;
  requested_documents: DocumentType[];
  status: TransferStatus;
  has_active_consent: boolean;
  consented_scope: DocumentType[];
  requested_at: string;
  consent_requested_at: string | null;
  consented_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  failure_code: string | null;
  failure_detail: string | null;

  /**
   * "webhook" when the receiving company has a delivery endpoint, "upload"
   * when documents pass through DocFlow. Webhook always wins, so an upload
   * control must never appear on a "webhook" transfer - the API would refuse
   * it, and a control that always fails is worse than no control.
   */
  fulfilment: "webhook" | "upload" | null;

  documents: TransferDocument[];
  /**
   * THIS company's claim on the transfer, or null if nobody here holds it.
   *
   * Never the counterparty's. Who handles a request is internal staffing, and
   * the API resolves this only for the company asking - so a page can show it
   * without deciding anything about who may see it.
   */
  assignment: Assignment | null;
}

export interface TransferPage {
  transfers: Transfer[];
  total: number;
  limit: number;
  offset: number;
}

export interface DirectoryCompany {
  id: string;
  legal_name: string;
  verified_domain: string | null;
}

/**
 * The one response that carries a delivery grant.
 *
 * It is returned once, to the releasing company, and is never retrievable
 * again. Anything holding it must treat it as a credential.
 */
export interface TransferStart {
  transfer_id: string;
  status: TransferStatus;
  /**
   * Which route this transfer takes, stated rather than inferred.
   *
   * "webhook" - the receiving company runs something that accepts delivery, and
   *             a grant is carried here once.
   * "upload"  - it does not, so there is nowhere for a grant to authorise
   *             delivery to and none is minted. The releasing company hands the
   *             documents to the platform instead.
   *
   * Branch on this, never on whether delivery_grant happens to be null.
   */
  fulfilment: "webhook" | "upload";
  authorised_documents: DocumentType[];
  delivery_endpoint: string | null;
  delivery_grant: string | null;
  grant_expires_at: string | null;
}

export interface ConsentRequestCreated {
  transfer_id: string;
  consent_token_id: string;
  /** Masked by the API - it will not re-disclose an address in full. */
  sent_to: string;
  expires_at: string;
}

export function lookupCompanies(query: {
  domain?: string;
  name?: string;
}): Promise<DirectoryCompany[]> {
  const params = new URLSearchParams();
  if (query.domain) params.set("domain", query.domain);
  if (query.name) params.set("name", query.name);
  return call<DirectoryCompany[]>(
    `/api/v1/transfers/companies/lookup?${params.toString()}`,
  );
}

/** Which claims to include. Omitted means every transfer, claimed or not. */
export type AssignedFilter = "mine" | "unclaimed";

export function listTransfers(options: {
  status?: string;
  assigned?: AssignedFilter;
  limit?: number;
  offset?: number;
} = {}): Promise<TransferPage> {
  const params = new URLSearchParams();
  if (options.status) params.set("status", options.status);
  // Sent only when filtering. The parameter has three meanings and one of
  // them is "no filter", which is the absence of the parameter rather than a
  // value - the same distinction the branch field makes.
  if (options.assigned) params.set("assigned", options.assigned);
  params.set("limit", String(options.limit ?? 50));
  params.set("offset", String(options.offset ?? 0));
  return call<TransferPage>(`/api/v1/transfers?${params.toString()}`);
}

export function getTransfer(transferId: string): Promise<Transfer> {
  return call<Transfer>(`/api/v1/transfers/${encodeURIComponent(transferId)}`);
}

export function createTransfer(input: {
  from_company_id: string;
  employee: {
    full_name: string;
    email: string;
    phone?: string;
    employee_code?: string;
    employment_start?: string;
    employment_end?: string;
  };
  requested_documents: DocumentType[];
  // Omitted when this company has no system to deliver into: it will collect
  // the documents from the portal instead.
  delivery_endpoint?: string;
  idempotency_key?: string;
}): Promise<Transfer> {
  return call<Transfer>("/api/v1/transfers", {
    method: "POST",
    body: JSON.stringify(input),
  });
}

/** Ask the employee for consent. The token goes to them, never to us. */
export function requestConsent(
  transferId: string,
): Promise<ConsentRequestCreated> {
  return call<ConsentRequestCreated>("/api/v1/consent/requests", {
    method: "POST",
    body: JSON.stringify({ transfer_id: transferId, channel: "email" }),
  });
}

export function startTransfer(transferId: string): Promise<TransferStart> {
  return call<TransferStart>(
    `/api/v1/transfers/${encodeURIComponent(transferId)}/start`,
    { method: "POST" },
  );
}

export function fileReceipts(
  transferId: string,
  receipts: { document_type: DocumentType; checksum: string; size_bytes: number }[],
): Promise<Transfer> {
  return call<Transfer>(
    `/api/v1/transfers/${encodeURIComponent(transferId)}/receipts`,
    { method: "POST", body: JSON.stringify({ receipts }) },
  );
}

export function completeTransfer(transferId: string): Promise<Transfer> {
  return call<Transfer>(
    `/api/v1/transfers/${encodeURIComponent(transferId)}/complete`,
    { method: "POST" },
  );
}

export function failTransfer(
  transferId: string,
  failure: { failure_code: string; failure_detail?: string },
): Promise<Transfer> {
  return call<Transfer>(
    `/api/v1/transfers/${encodeURIComponent(transferId)}/fail`,
    { method: "POST", body: JSON.stringify(failure) },
  );
}

export function cancelTransfer(transferId: string): Promise<Transfer> {
  return call<Transfer>(
    `/api/v1/transfers/${encodeURIComponent(transferId)}/cancel`,
    { method: "POST" },
  );
}

// -----------------------------------------------------------------------------
// Documents
// -----------------------------------------------------------------------------
//
// These cannot go through call(). It sets Content-Type: application/json on
// every request and ends with response.json(), and both are wrong here:
//
//   * An upload must NOT set Content-Type at all. The browser has to write it,
//     because only the browser knows the multipart boundary it generated.
//     Setting it by hand produces a body the server cannot parse.
//   * A download returns a PDF, so response.json() would throw on success.
//
// What they keep from call() is everything that matters for auth: the session
// cookie, the CSRF header, and one error shape.

/**
 * The document endpoint's URL.
 *
 * Built in one place because these two transports do not go through call(),
 * which is where every other request picks up the /api/v1 prefix. Writing the
 * path by hand in each of them is how one of them ends up missing it - which
 * is exactly what happened: the prefix was omitted, the browser requested a
 * path matching no route, and the interface showed Starlette's bare "Not
 * Found" on an endpoint that was working perfectly.
 */
function documentPath(transferId: string, documentType: DocumentType): string {
  return `${API_BASE}/api/v1/transfers/${transferId}/documents/${documentType}`;
}

export interface DocumentUpload {
  transfer_id: string;
  document_type: DocumentType;
  status: string;
  sender_checksum: string;
  size_bytes: number;
  uploaded_at: string;
  /** Consented documents this transfer is still waiting on. */
  awaiting_upload: DocumentType[];
}

/**
 * Hand one document to the platform, for the releasing company.
 *
 * Only documents the employee consented to are accepted, and the server is the
 * authority on that - any check in the interface is a courtesy that saves a
 * round trip, never the control.
 */
export async function uploadDocument(
  transferId: string,
  documentType: DocumentType,
  file: File,
): Promise<DocumentUpload> {
  if (!API_BASE) throw new PortalError("This portal is not configured correctly.", 0);

  const form = new FormData();
  form.append("file", file);

  let response: Response;
  try {
    response = await fetch(
      documentPath(transferId, documentType),
      {
        method: "POST",
        body: form,
        // Deliberately only the CSRF header. Adding Content-Type here would
        // override the multipart boundary and break the request.
        headers: { [CSRF_HEADER]: CSRF_VALUE },
        credentials: "include",
        cache: "no-store",
      },
    );
  } catch {
    throw unreachable();
  }

  if (!response.ok) throw await errorFromResponse(response);

  return (await response.json()) as DocumentUpload;
}

export interface CollectedDocument {
  blob: Blob;
  /** Named by the SERVER, from the document type - never the uploaded name. */
  filename: string;
  mediaType: string;
}

/**
 * Collect one held document, for the receiving company.
 *
 * THIS IS DESTRUCTIVE. The server releases the bytes once the response has
 * been delivered, so a successful call is the only chance to keep the file;
 * after it, the document is gone from DocFlow and the only recovery is asking
 * the releasing company to upload it again. Callers must confirm with the user
 * before calling this, not after.
 */
export async function collectDocument(
  transferId: string,
  documentType: DocumentType,
): Promise<CollectedDocument> {
  if (!API_BASE) throw new PortalError("This portal is not configured correctly.", 0);

  let response: Response;
  try {
    response = await fetch(
      documentPath(transferId, documentType),
      {
        method: "GET",
        headers: { [CSRF_HEADER]: CSRF_VALUE },
        credentials: "include",
        cache: "no-store",
      },
    );
  } catch {
    throw unreachable();
  }

  if (!response.ok) throw await errorFromResponse(response);

  const blob = await response.blob();

  return {
    blob,
    filename: filenameFrom(response) ?? documentType,
    mediaType: blob.type || "application/octet-stream",
  };
}

/**
 * Read the server's chosen filename.
 *
 * Requires the API to list Content-Disposition in Access-Control-Expose-Headers;
 * it is not CORS-safelisted, so a browser hides it otherwise. Returns null when
 * it cannot be read, and the caller falls back to the document type rather than
 * reconstructing the server's naming rule here - one place decides what a
 * downloaded document is called.
 */
function filenameFrom(response: Response): string | null {
  const header = response.headers.get("Content-Disposition");
  if (!header) return null;

  const match = /filename="([^"]+)"/.exec(header);
  if (!match) return null;

  // Never trust a path out of a header. A filename is a leaf name, and one
  // containing separators has no legitimate reading.
  const name = match[1].split(/[/\\]/).pop() ?? "";
  return name && name !== "." && name !== ".." ? name : null;
}

// -----------------------------------------------------------------------------
// Bulk manifests
// -----------------------------------------------------------------------------

export interface BatchRow {
  row_number: number;
  status: string;
  transfer_id: string | null;
  /** How far the created transfer has got. Null if the row never became one. */
  transfer_status: string | null;
  error_code: string | null;
  error_detail: string | null;
}

export interface BatchAccepted {
  id: string;
  status: string;
  row_count: number;
  /** Lines that will be attempted. Not a promise that they will succeed. */
  accepted: number;
  /** Lines already refused, with a reason each. Final on arrival. */
  rejected: BatchRow[];
}

export interface Batch {
  id: string;
  status: string;
  row_count: number;
  created_count: number;
  failed_count: number;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  rows: BatchRow[];
}

export interface BatchConsentResult {
  requested: number;
  skipped: number;
  failed: number;
  /** Left for later because the hourly consent budget ran out mid-pass. */
  deferred: number;
}

/**
 * Upload a manifest.
 *
 * Multipart, so it cannot go through call() for the same reason the document
 * upload cannot: the browser must write the Content-Type itself, because only
 * it knows the boundary it generated.
 *
 * Answers 202 rather than 201. The rows are persisted; the transfers are
 * created afterwards, so the caller polls getBatch to watch it finish.
 */
export async function uploadManifest(file: File): Promise<BatchAccepted> {
  if (!API_BASE) throw new PortalError("This portal is not configured correctly.", 0);

  const form = new FormData();
  form.append("file", file);

  let response: Response;
  try {
    response = await fetch(`${API_BASE}/api/v1/transfers/batches`, {
      method: "POST",
      body: form,
      // Only the CSRF header. Content-Type is the browser's to set.
      headers: { [CSRF_HEADER]: CSRF_VALUE },
      credentials: "include",
      cache: "no-store",
    });
  } catch {
    throw unreachable();
  }

  if (!response.ok) throw await errorFromResponse(response);

  return (await response.json()) as BatchAccepted;
}

export function getBatch(batchId: string): Promise<Batch> {
  return call<Batch>(`/api/v1/transfers/batches/${batchId}`);
}

/**
 * Ask every employee on the batch for consent.
 *
 * THIS SENDS EMAIL AND CANNOT BE TAKEN BACK. One message per employee, to
 * people who have not been asked before. Callers confirm first.
 */
export function requestBatchConsents(
  batchId: string,
): Promise<BatchConsentResult> {
  return call<BatchConsentResult>(
    `/api/v1/transfers/batches/${batchId}/consent-requests`,
    { method: "POST" },
  );
}

// -----------------------------------------------------------------------------
// Invitations
// -----------------------------------------------------------------------------
//
// The invitee has no account yet, so none of these carry a session. What they
// carry is a token from an email, which the API treats as identifying an
// invitation and nothing more - accepting one creates an account but does not
// sign anybody in.

export interface InviteDetails {
  /** Their own address. Shown so they can see the invite was meant for them. */
  email: string;
  full_name: string;
  company_name: string;
  role: string;
  expires_at: string;
  /** True once a password is set and a code sent, so a reload resumes here. */
  awaiting_code: boolean;
}

export interface InviteAccepted {
  email: string;
  full_name: string;
  role: string;
}

export function describeInvite(token: string): Promise<InviteDetails> {
  return call<InviteDetails>(`/api/v1/auth/invites/${token}`);
}

export function setInvitePassword(
  token: string,
  password: string,
): Promise<{ expires_in_minutes: number }> {
  return call<{ expires_in_minutes: number }>(
    `/api/v1/auth/invites/${token}/password`,
    { method: "POST", body: JSON.stringify({ password }) },
  );
}

export function confirmInvite(
  token: string,
  otp: string,
): Promise<InviteAccepted> {
  return call<InviteAccepted>(`/api/v1/auth/invites/${token}/confirm`, {
    method: "POST",
    body: JSON.stringify({ otp }),
  });
}


// -----------------------------------------------------------------------------
// Branches
// -----------------------------------------------------------------------------
// Owner/admin only, enforced by `locations:manage` on the API. The portal hides
// the page from a member to avoid an unexplained 403, which is a courtesy and
// not a control.

export interface Branch {
  id: string;
  name: string;
  code: string | null;
  /**
   * When the branch was retired from pickers, or null while it is in use.
   *
   * A timestamp rather than a boolean, matching the API: the branch is never
   * deleted, because users and employees reference it and those references
   * describe how past transfers were handled.
   */
  archived_at: string | null;
  created_at: string;
}

export interface BranchList {
  locations: Branch[];
  total: number;
}

/**
 * Every branch, including archived ones.
 *
 * Archived branches are returned deliberately: they still appear on employees
 * and users tagged before the branch closed, so hiding them would leave those
 * references looking broken.
 */
export function listBranches(): Promise<BranchList> {
  return call<BranchList>("/api/v1/companies/locations");
}

export function createBranch(input: {
  name: string;
  code?: string | null;
}): Promise<Branch> {
  return call<Branch>("/api/v1/companies/locations", {
    method: "POST",
    body: JSON.stringify({
      name: input.name,
      // Omitted rather than null when blank: the API treats a missing code as
      // "no code" and a null as the same, but sending the field only when it
      // has a value keeps the request honest about what was asked for.
      ...(input.code ? { code: input.code } : {}),
    }),
  });
}

/**
 * Rename, recode, archive or restore. Never delete.
 *
 * Only the fields given are changed, so this is also how a branch is archived
 * (`archived: true`) and restored (`archived: false`) without touching its
 * name.
 */
export function updateBranch(
  branchId: string,
  changes: { name?: string; code?: string | null; archived?: boolean },
): Promise<Branch> {
  return call<Branch>(
    `/api/v1/companies/locations/${encodeURIComponent(branchId)}`,
    { method: "PATCH", body: JSON.stringify(changes) },
  );
}


// -----------------------------------------------------------------------------
// The team: invitations and colleagues
// -----------------------------------------------------------------------------
// Every route here needs `users:manage`, which only owner and admin carry - so
// unlike branches, a member cannot READ any of it either. A page that fetched
// anyway would show them a 403 under an explanation they had already read.

export interface Invitation {
  id: string;
  email: string;
  full_name: string;
  role: string;
  location_id: string | null;
  location_name: string | null;
  /** pending | awaiting_code | accepted | expired | cancelled */
  status: string;
  expires_at: string;
  created_at: string;
}

export interface InvitationList {
  invites: Invitation[];
}

export interface Colleague {
  id: string;
  email: string;
  full_name: string;
  role: string;
  location_id: string | null;
  location_name: string | null;
  /** Cannot sign in. Takes effect on their next request, not their next login. */
  disabled: boolean;
  email_verified: boolean;
  last_login_at: string | null;
}

export interface ColleagueList {
  users: Colleague[];
}

export function listInvitations(): Promise<InvitationList> {
  return call<InvitationList>("/api/v1/auth/invites");
}

export function listColleagues(): Promise<ColleagueList> {
  return call<ColleagueList>("/api/v1/auth/users");
}

/**
 * Invite somebody.
 *
 * The response deliberately says nothing about whether an invitation was
 * actually created: an address that already has an account produces the same
 * answer, because emails are unique platform-wide and saying otherwise would
 * let one company discover where a person works. So the caller gets a message
 * to show and nothing to assert on - and the interface must not promise more
 * than the API did.
 */
export function inviteColleague(input: {
  email: string;
  full_name: string;
  role: "admin" | "member";
  location_id?: string | null;
}): Promise<{ message: string }> {
  return call<{ message: string }>("/api/v1/auth/invites", {
    method: "POST",
    body: JSON.stringify({
      email: input.email,
      full_name: input.full_name,
      role: input.role,
      // Omitted rather than null when no branch was chosen, so the request
      // says "none was given" rather than "set it to nothing".
      ...(input.location_id ? { location_id: input.location_id } : {}),
    }),
  });
}

/** Withdraw an outstanding invitation. Invalidates it; never deletes. */
export function revokeInvitation(inviteId: string): Promise<Invitation> {
  return call<Invitation>(
    `/api/v1/auth/invites/${encodeURIComponent(inviteId)}/revoke`,
    { method: "POST", body: JSON.stringify({}) },
  );
}

/**
 * Change a colleague's role, their branch, or both.
 *
 * Send `location_id` only when it should change. Omitting it means "leave the
 * branch alone"; sending null means "clear it". The two are different requests
 * and the API distinguishes them by whether the field is present, so a caller
 * that always sent it would unroute somebody on every role edit.
 */
export function updateColleague(
  userId: string,
  changes: { role?: "admin" | "member"; location_id?: string | null },
): Promise<Colleague> {
  return call<Colleague>(`/api/v1/auth/users/${encodeURIComponent(userId)}`, {
    method: "PATCH",
    body: JSON.stringify(changes),
  });
}

/** Stop or restore access. Effective on their next request. */
export function setColleagueDisabled(
  userId: string,
  disabled: boolean,
  reason?: string | null,
): Promise<Colleague> {
  return call<Colleague>(
    `/api/v1/auth/users/${encodeURIComponent(userId)}/disabled`,
    {
      method: "PUT",
      body: JSON.stringify({
        disabled,
        ...(reason ? { reason } : {}),
      }),
    },
  );
}


// -----------------------------------------------------------------------------
// Routing former employees to a branch
// -----------------------------------------------------------------------------
// Owner/admin only, via `locations:manage` - reading included. A list of every
// former employee and their branch IS the cross-branch view that transfer
// routing withholds from a member.

export interface RoutableEmployee {
  id: string;
  full_name: string;
  /**
   * Their work address at the former employer.
   *
   * Here to tell two people of the same name apart: tagging the wrong one
   * shows their documents to a branch that should not see them. It is this
   * company's own former employee, whose address they already hold.
   */
  email: string;
  employee_code: string | null;
  employment_end: string | null;
  location_id: string | null;
  location_name: string | null;
}

export interface RoutableEmployeePage {
  employees: RoutableEmployee[];
  total: number;
  limit: number;
  offset: number;
}

/**
 * Former employees of this company, as the source of transfers.
 *
 * `untagged` is the admin's work queue. A transfer for an untagged employee is
 * invisible to every branch-assigned member, so without this list those
 * requests sit unseen with nobody aware of them.
 */
export function listRoutableEmployees(options: {
  untagged?: boolean;
  limit?: number;
  offset?: number;
} = {}): Promise<RoutableEmployeePage> {
  const params = new URLSearchParams();
  if (options.untagged) params.set("untagged", "true");
  params.set("limit", String(options.limit ?? 50));
  params.set("offset", String(options.offset ?? 0));
  return call<RoutableEmployeePage>(`/api/v1/employees?${params.toString()}`);
}

/**
 * Tag an employee to a branch, or clear the tag with null.
 *
 * Required-but-nullable deliberately: the API distinguishes the two, and an
 * omitted field would silently unroute somebody.
 */
export function setEmployeeBranch(
  employeeId: string,
  locationId: string | null,
): Promise<RoutableEmployee> {
  return call<RoutableEmployee>(
    `/api/v1/employees/${encodeURIComponent(employeeId)}/location`,
    { method: "PUT", body: JSON.stringify({ location_id: locationId }) },
  );
}

// -----------------------------------------------------------------------------
// The claim queue
// -----------------------------------------------------------------------------
// Claiming records which PERSON is handling a request, so an API key cannot do
// it - the API refuses, because there would be nobody to name. Nothing here
// touches the transfer's own status: who is doing the work is one company's
// internal business, not a stage of the transfer.

/**
 * Take responsibility for a transfer.
 *
 * Two people claiming at the same moment is the normal case, and the database
 * decides: the loser gets a refusal naming whoever holds it.
 */
export function claimTransfer(transferId: string): Promise<Assignment> {
  return call<Assignment>(
    `/api/v1/transfers/${encodeURIComponent(transferId)}/claim`,
    { method: "POST", body: JSON.stringify({}) },
  );
}

/**
 * Hand a transfer back to the queue.
 *
 * A reason is worth sending when taking work off a colleague - "on leave
 * until the 20th" is the difference between a record and a mystery - and is
 * pointless when releasing your own, so it is optional.
 */
export function releaseTransfer(
  transferId: string,
  reason?: string | null,
): Promise<Assignment> {
  return call<Assignment>(
    `/api/v1/transfers/${encodeURIComponent(transferId)}/release`,
    {
      method: "POST",
      body: JSON.stringify(reason ? { reason } : {}),
    },
  );
}

/** Move a transfer to a named colleague. Owner/admin only, per the API. */
export function reassignTransfer(
  transferId: string,
  toUserId: string,
  reason?: string | null,
): Promise<Assignment> {
  return call<Assignment>(
    `/api/v1/transfers/${encodeURIComponent(transferId)}/reassign`,
    {
      method: "POST",
      body: JSON.stringify({
        to_user_id: toUserId,
        ...(reason ? { reason } : {}),
      }),
    },
  );
}
