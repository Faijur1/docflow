"""Application configuration.

All settings are loaded from environment variables (or a local .env file that is
never committed). Nothing sensitive is ever hardcoded here.
"""

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Sender domains that can never be a working production sender.
#
# resend.dev is the provider's own domain, offered so a new account can send
# something before verifying anything of its own. It cannot be verified by a
# customer, and it delivers only to the account owner.
_UNVERIFIABLE_SENDER_DOMAINS = frozenset({"resend.dev"})

# Reserved by RFC 2606 / RFC 6761 precisely so that they resolve to nothing.
_RESERVED_SENDER_TLDS = frozenset({"test", "example", "invalid", "localhost"})

# Substrings that mark a value as copied from .env.example rather than
# generated. Matched case-insensitively against every long-lived secret.
#
# Hyphenated forms only, plus "changeme". The unhyphenated "replaceme" was
# tried and removed: it is a substring of "replacement", so a real secret that
# happened to contain that word was refused as a placeholder. A guard that
# rejects valid values teaches people to work around it.
_PLACEHOLDER_MARKERS = frozenset({"replace-me", "change-me", "changeme"})


def _site_of(host: str) -> str:
    """The last two labels of a hostname, as a rough "same site" key.

    Not a public suffix list: this is only used to warn about a cookie that
    cannot be delivered, where a missed case is tolerable and a false alarm
    that refuses a valid deployment is not.
    """
    labels = host.strip().strip(".").lower().split(".")
    if len(labels) < 2:
        return host.strip().lower()
    return ".".join(labels[-2:])


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # --- Application ---
    APP_NAME: str = "DocFlow"
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    DEBUG: bool = False
    API_V1_PREFIX: str = "/api/v1"

    # --- Security ---
    SECRET_KEY: str = Field(min_length=32)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=30, ge=1, le=1440)
    CONSENT_TOKEN_EXPIRE_MINUTES: int = Field(default=60, ge=1, le=1440)

    # Pepper for blind-index HMACs (employee email/phone lookup hashes).
    # Rotating this invalidates every existing blind index, so treat it as
    # permanent for the life of the data.
    BLIND_INDEX_PEPPER: str = Field(min_length=32)

    # --- Email delivery ---
    # 'logging' writes to the application log and sends nothing - development
    # only. 'resend' delivers for real. Validated below so a production
    # deployment cannot start on the logging sender.
    EMAIL_PROVIDER: Literal["logging", "resend"] = "logging"
    RESEND_API_KEY: str | None = None
    # Resend's shared test sender works with no domain verification, but can
    # only deliver to the address that owns the Resend account. Replace with an
    # address on a verified domain before any real employee is involved.
    # ONE address that mail may be delivered to, which also permits the
    # provider's shared sender.
    #
    # WHAT THIS IS FOR
    # A deployment that has no verified domain yet cannot send mail at all:
    # the shared sender (onboarding@resend.dev) delivers only to the address
    # that owns the provider account, so EMAIL_FROM on that domain is refused
    # in production - every consent request to an employee would fail while
    # the platform looked healthy. Consent gates every transfer, so that is
    # the whole product down, reporting a glitch.
    #
    # Setting this to your own address says: this deployment is for me, mail
    # is expected to reach nobody else, and the shared sender is therefore
    # acceptable. It does not merely permit that - it ENFORCES it. Delivery
    # to any other address is refused by us, before the request is made, with
    # a reason in the log. The limitation that makes the shared sender safe
    # stops depending on the provider happening to reject the rest.
    #
    # WHY IT IS NOT A BOOLEAN
    # A flag reading `true` is one copied line away from a real deployment,
    # and the consequence there is silent. An address is a statement about a
    # specific person's inbox: nobody sets it by accident, and if it ever did
    # appear in a real deployment, mail would stop for everyone loudly and
    # immediately rather than quietly and later.
    #
    # Leave it EMPTY for any deployment that serves anybody but you.
    UNSAFE_STAGING_EMAIL_RECIPIENT: str = ""
    EMAIL_FROM: str = "onboarding@resend.dev"
    EMAIL_FROM_NAME: str = "DocFlow"
    EMAIL_TIMEOUT_SECONDS: float = Field(default=10.0, ge=1.0, le=60.0)
    # Retries apply only to transient failures (429, 5xx, network).
    EMAIL_MAX_RETRIES: int = Field(default=2, ge=0, le=5)

    # --- Consent and OTP ---
    # Pepper for OTP HMACs. Distinct from BLIND_INDEX_PEPPER so that rotating
    # one does not affect the other; unlike the blind index, this one CAN be
    # rotated freely (it only invalidates OTPs currently in flight).
    OTP_PEPPER: str = Field(min_length=32)
    OTP_LENGTH: int = Field(default=6, ge=6, le=10)
    OTP_EXPIRE_MINUTES: int = Field(default=10, ge=1, le=60)
    # After this many failed attempts the token is invalidated permanently.
    # A lockout that expires would let an attacker grind the 10^6 space.
    OTP_MAX_ATTEMPTS: int = Field(default=5, ge=3, le=10)
    OTP_MAX_SENDS: int = Field(default=3, ge=1, le=10)
    # How many consent requests one TRANSFER may generate in a window.
    #
    # OTP_MAX_SENDS caps resends per token, which sounds like it bounds the mail
    # an employee receives - it does not. Asking for consent again invalidates
    # the old token and mints a new one, and the new token starts with a fresh
    # allowance. The cap below is keyed to the transfer instead, so re-minting
    # cannot reset it. The employee is a third party who never asked to be
    # emailed at all, which is why this is bounded per person rather than only
    # per caller.
    CONSENT_REQUEST_MAX_PER_TRANSFER: int = Field(default=3, ge=1, le=20)
    CONSENT_REQUEST_WINDOW_MINUTES: int = Field(default=60, ge=5, le=1440)
    # How long a granted consent stays valid if no explicit expiry is given.
    CONSENT_VALIDITY_DAYS: int = Field(default=30, ge=1, le=365)
    # Base URL the employee's consent link points at (the frontend).
    CONSENT_PORTAL_URL: str = "http://localhost:3000/consent"

    # --- Document pass-through ---
    # Hard cap on how long the platform may hold uploaded document bytes for a
    # transfer nobody collects. Files are deleted as soon as the receiving
    # company has them; this is the backstop, and it is stated verbatim to the
    # employee in consent notice v2.0.0 - so it is a promise with a sweep behind
    # it rather than a configurable intention.
    UPLOAD_FILE_RETENTION_DAYS: int = Field(default=7, ge=1, le=30)
    # Largest document the platform will accept into custody, in bytes.
    #
    # Lower than the 100 MB the checksum columns permit, and deliberately so:
    # those describe a file someone else is storing, this one passes through a
    # small instance and rests in a free-tier bucket. A smaller ceiling is also
    # what makes the simple architecture safe - the API can hash and encrypt in
    # one pass instead of handing the browser a direct-to-storage URL it could
    # only fill with plaintext.
    #
    # The 0014 CHECK constraint permits up to 25 MB and is the outer bound; this
    # is the operational limit and is the one an uploader meets.
    UPLOAD_MAX_BYTES: int = Field(default=10485760, ge=1048576, le=26214400)
    # Private bucket holding encrypted document blobs in transit. Created on
    # first use; never public, and never handed to a browser as a URL.
    DOCUMENT_BUCKET: str = "documents"
    # Base64 of 32 random bytes; wraps the per-file data keys. Generate with
    # app.core.document_crypto.generate_master_key(). Absent means document
    # custody is unavailable, and uploads fail with a message naming this
    # setting rather than an error from inside a cipher.
    DOCUMENT_ENCRYPTION_KEY: str | None = None

    # --- Transfers ---
    # Delivery grants are bearer capabilities for real documents, so they are
    # deliberately short-lived. Long enough for a batch job to pick one up,
    # short enough that a leaked grant is near-worthless.

    # --- Company verification ---
    # Each send is an email to a company address. Bounded per company even
    # though the caller is authenticated, for the same reason consent requests
    # are - and low, because a registrant needs one code, not twenty.
    RATE_LIMIT_DOMAIN_VERIFY_PER_HOUR: int = Field(default=10, ge=1, le=100)

    # --- Invitations ---
    INVITE_EXPIRE_HOURS: int = Field(default=72, ge=1, le=336)
    # Where the invitee lands. Sent to a person who is not us, so production
    # refuses loopback and http for the same reason it does for consent and
    # password reset - see _require_reachable_url.
    INVITE_PORTAL_URL: str = "http://localhost:3000/invite"
    # Per company, per hour. An invite is an email to an arbitrary address,
    # which is the shape of harm H-2 was about; bounded even though the caller
    # is an authenticated admin.
    RATE_LIMIT_INVITE_PER_HOUR: int = Field(default=20, ge=1, le=200)

    # --- Locations ---
    # Nothing else bounds this: branches are created by an authenticated admin
    # and cannot be deleted, so a broken loop would leave every picker in the
    # product unusable and no way to undo it. Archived branches count, because
    # they still hold a name.
    MAX_LOCATIONS_PER_COMPANY: int = Field(default=200, ge=1, le=5000)

    # --- Bulk manifests ---
    # Small on purpose. The cap is what makes a batch processable in a single
    # background pass on a 512 MB instance, and it is the number the design was
    # measured against: create_transfer is ~5 round trips per row, so 50 rows
    # is roughly 36 seconds at the median round trip observed.
    BULK_MAX_ROWS: int = Field(default=50, ge=1, le=1000)
    # Batches per company per hour. Small, because it multiplies: this times
    # BULK_MAX_ROWS is the real ceiling on transfers created through manifests,
    # and the interactive transfer_create budget does not bound it.
    RATE_LIMIT_BULK_BATCH_PER_HOUR: int = Field(default=6, ge=1, le=100)
    # 50 rows of this shape is a few kilobytes. A quarter of a megabyte is
    # already far beyond anything legitimate, so the byte cap exists to stop a
    # parser being handed something enormous, not to bound real manifests.
    BULK_MAX_BYTES: int = Field(default=262144, ge=1024, le=5242880)

    DELIVERY_GRANT_TTL_MINUTES: int = Field(default=30, ge=5, le=240)
    MAX_DOCUMENTS_PER_TRANSFER: int = Field(default=10, ge=1, le=20)

    # --- Background sweeps and retention ---
    # Shared secret for the sweep trigger endpoint. Distinct from SECRET_KEY so
    # it can be rotated independently and given only to the scheduler.
    SWEEP_TRIGGER_TOKEN: str = Field(min_length=32)
    # Safety valve: a sweep never touches more than this many rows in one run.
    # A runaway sweep should be slow and obvious, not fast and total.
    SWEEP_BATCH_LIMIT: int = Field(default=500, ge=1, le=5000)
    # How long settled consent tokens are kept for debugging before deletion.
    # They are staging state, never evidence.
    CONSENT_TOKEN_RETENTION_DAYS: int = Field(default=90, ge=7, le=365)
    # How long after a transfer finishes an employee reference is retained
    # before erasure. Keep this defensible: it is the answer to "why do you
    # still have this person's data?".
    EMPLOYEE_RETENTION_DAYS: int = Field(default=365, ge=30, le=2555)

    # --- Sessions (company users and platform admins) ---
    SESSION_COOKIE_NAME: str = "docflow_session"
    ADMIN_COOKIE_NAME: str = "docflow_admin"
    SESSION_EXPIRE_MINUTES: int = Field(default=480, ge=5, le=1440)
    ADMIN_SESSION_EXPIRE_MINUTES: int = Field(default=60, ge=5, le=480)
    # Secure cookies require HTTPS. Off in local development only; the validator
    # below refuses to let it stay off in production.
    COOKIE_SECURE: bool = False
    # 'strict' | 'lax' | 'none'.
    #
    # Strict is right whenever the browser talks to the API on the same site
    # as the portal - which includes the portal proxying /api to the API, as
    # the deployment notes describe. A browser will NOT attach a Strict (or
    # Lax) cookie to a request aimed at a different site, so a portal on
    # one domain calling an API on another needs 'none' - and 'none' is
    # blocked outright by Safari and by Firefox's Total Cookie Protection, so
    # it is a last resort rather than the cross-domain answer.
    COOKIE_SAMESITE: Literal["strict", "lax", "none"] = "strict"
    # True when the portal serves this API on its own origin - a Vercel
    # rewrite of /api to this service, for instance.
    #
    # It changes what "cross-site" means. With the portal proxying, the
    # browser only ever talks to the portal, so the session cookie is
    # first-party and SameSite=Strict is correct even though the two services
    # are deployed to different domains. Without it, the browser calls this
    # API directly and a Strict cookie is never attached.
    #
    # There is no way to detect which arrangement is in use from inside the
    # process, and guessing wrong either refuses a working deployment or
    # permits a broken one - so it is declared.
    PORTAL_PROXIES_API: bool = False
    # Set when the API and the portal are on different subdomains of one site.
    # Empty unless the portal and API sit on different subdomains of one
    # registrable domain, in which case this is the shared parent
    # (".example.com"). Deliberately NOT guarded at startup: the right value
    # depends on a topology the process cannot observe, and a guess would be
    # worse than the documented default. See .env.example for the cases.
    #
    # Wrong values fail silently - sign-in succeeds, the browser discards the
    # cookie, and every later request is anonymous, which reads as sessions
    # expiring instantly rather than as misconfiguration.
    COOKIE_DOMAIN: str | None = None
    # Failed sign-ins before an account is temporarily locked.
    LOGIN_MAX_ATTEMPTS: int = Field(default=8, ge=3, le=20)
    LOGIN_LOCKOUT_MINUTES: int = Field(default=15, ge=1, le=1440)

    # --- Password reset ---
    # Short: a reset link is a full account takeover sitting in an inbox.
    PASSWORD_RESET_EXPIRE_MINUTES: int = Field(default=30, ge=5, le=240)
    # Where the emailed link points (the frontend reset page).
    PASSWORD_RESET_URL: str = "http://localhost:3000/reset-password"
    RATE_LIMIT_PASSWORD_RESET_PER_HOUR: int = Field(default=5, ge=1, le=50)

    # --- Audit oversight ---
    # Credential for the DPO / regulator view of the audit trail. Deliberately
    # NOT a company API key: no tenant can hold it, and a compromised company
    # credential cannot escalate into it. Read-only, and every use is audited.
    AUDIT_OVERSIGHT_TOKEN: str = Field(min_length=32)
    # Hard cap on any audit page, regardless of what a caller asks for.
    AUDIT_MAX_PAGE_SIZE: int = Field(default=100, ge=1, le=500)
    # How many of a company's transfers are considered when scoping its audit
    # view. Beyond this, the per-transfer endpoint gives complete history.
    AUDIT_TRANSFER_SCOPE_LIMIT: int = Field(default=1000, ge=100, le=5000)

    # --- API keys ---
    # 'live' or 'test' - becomes part of the key prefix so a test key is
    # visually impossible to mistake for a production one.
    API_KEY_ENVIRONMENT: Literal["live", "test"] = "test"
    # Argon2id parameters, at OWASP's recommended second-choice profile
    # (19 MiB, t=2, p=1). Raise memory before raising time if you tune these.
    ARGON2_TIME_COST: int = Field(default=2, ge=1, le=10)
    ARGON2_MEMORY_COST_KIB: int = Field(default=19456, ge=8192)
    ARGON2_PARALLELISM: int = Field(default=1, ge=1, le=8)

    # --- Supabase ---
    SUPABASE_URL: str
    SUPABASE_ANON_KEY: str
    SUPABASE_SERVICE_ROLE_KEY: str
    DATABASE_URL: str | None = None

    # --- Transport and host security ---
    #
    # Hosts this API will answer to. TrustedHostMiddleware rejects anything else,
    # which is what stops a Host header being forged to poison absolute URLs or
    # slip past routing rules. Deliberately empty by default: there is no safe
    # guess, and the previous value - "*.onrender.com" - accepted every other
    # Render customer's hostname, which validates approximately nothing.
    # Production refuses to start until this is set (see the validator below).
    ALLOWED_HOSTS: Annotated[list[str], NoDecode] = []
    # HSTS lifetime. Sent only in production: a browser that receives HSTS for
    # localhost pins localhost to HTTPS for this long, which breaks local
    # development for every project on that machine and is tedious to undo.
    HSTS_MAX_AGE_SECONDS: int = Field(default=31536000, ge=0, le=63072000)
    # 'preload' is intentionally NOT sent. It submits the domain to a list baked
    # into browser binaries, applies to every subdomain, and is slow and painful
    # to reverse - a deliberate decision rather than a default.
    HSTS_INCLUDE_SUBDOMAINS: bool = True

    # --- CORS ---
    # NoDecode: parsed by the validator below, not as JSON by pydantic-settings.
    BACKEND_CORS_ORIGINS: Annotated[list[str], NoDecode] = ["http://localhost:3000"]

    # --- Rate limiting ---
    RATE_LIMIT_PER_MINUTE: int = Field(default=60, ge=1)
    # Registration is expensive and abusable, so it gets a far tighter budget.
    RATE_LIMIT_REGISTER_PER_HOUR: int = Field(default=5, ge=1)
    RATE_LIMIT_AUTH_PER_MINUTE: int = Field(default=20, ge=1)
    # Consent requests across all of one company's transfers. The per-transfer
    # cap protects one employee; this stops a tenant spreading the same abuse
    # across many transfers to reach many employees.
    # Raised from 20 for bulk. One manifest of BULK_MAX_ROWS employees is one
    # email each, and 20 would have made a full batch take three hours.
    #
    # Bulk spends THIS budget, one unit per email, rather than a separate
    # allowance of its own - which would have made it a way around the limit
    # instead of a use of it. The durable per-transfer budget that protects an
    # individual employee from repeated requests is untouched.
    RATE_LIMIT_CONSENT_REQUEST_PER_HOUR: int = Field(default=60, ge=1, le=500)

    # --- Transfer endpoints, all keyed by the authenticated company ---
    #
    # The directory lookup gets the tightest budget of the four because it is
    # the only one that answers questions about companies the caller has no
    # relationship with. Prefix search returns up to twenty rows per call, so an
    # unbounded budget makes the customer list walkable - which tells an attacker
    # exactly who to register a lookalike against. A person creating a transfer
    # searches once or twice; sixty an hour is generous for that and useless for
    # enumeration.
    RATE_LIMIT_DIRECTORY_LOOKUP_PER_HOUR: int = Field(default=60, ge=1, le=1000)
    # Creating a transfer writes rows and can pull an employee reference into
    # existence, so it is bounded more tightly than acting on transfers that
    # already exist.
    RATE_LIMIT_TRANSFER_CREATE_PER_HOUR: int = Field(default=60, ge=1, le=1000)
    # Receipts are filed per document by both parties, so legitimate write
    # volume here is genuinely higher than creation.
    RATE_LIMIT_TRANSFER_WRITE_PER_HOUR: int = Field(default=240, ge=1, le=5000)
    # Ordinary dashboard traffic: polling a list and opening detail views.
    RATE_LIMIT_TRANSFER_READ_PER_HOUR: int = Field(default=600, ge=1, le=10000)
    # Trust X-Forwarded-For only behind a proxy that overwrites it (Render does).
    TRUST_PROXY_HEADERS: bool = False

    @field_validator("BACKEND_CORS_ORIGINS", "ALLOWED_HOSTS", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accept a comma-separated string from the environment."""
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @model_validator(mode="after")
    def _validate_email_delivery(self) -> "Settings":
        """Fail closed at startup rather than at the first send.

        A misconfigured mailer is not discovered until an employee is waiting on
        a consent link, so both of these are boot-time errors.
        """
        if self.ENVIRONMENT == "production" and self.EMAIL_PROVIDER != "resend":
            raise ValueError(
                "EMAIL_PROVIDER must be 'resend' in production; the logging "
                "sender delivers nothing and writes OTPs to the log."
            )
        if self.EMAIL_PROVIDER == "resend" and not self.RESEND_API_KEY:
            raise ValueError(
                "EMAIL_PROVIDER is 'resend' but RESEND_API_KEY is not set."
            )
        if self.ENVIRONMENT == "production" and self.EMAIL_PROVIDER == "resend":
            self._reject_unverifiable_sender()
        if self.ENVIRONMENT == "production" and not self.COOKIE_SECURE:
            # A session cookie without Secure can be sent over plain HTTP, which
            # is how session hijacking happens.
            raise ValueError("COOKIE_SECURE must be true in production.")
        return self

    def _reject_unverifiable_sender(self) -> None:
        """Refuse to start on a sender address that cannot deliver.

        Resend's shared sender, onboarding@resend.dev, works without verifying a
        domain - and delivers ONLY to the address that owns the Resend account.
        Every other recipient is refused with a 403, which this codebase
        correctly treats as permanent and surfaces as "The message could not be
        delivered."

        In development that is a mild nuisance. In production it is the worst
        shape a fault can take: every consent request to every employee fails,
        each failure looks like an isolated delivery problem, and the platform
        appears to be working. Consent is the one step nothing can proceed
        without, so the whole product is down while reporting a glitch.

        The check is by domain rather than by exact address. resend.dev is not a
        domain any customer can verify, so no address on it can be a working
        sender - rejecting only the default string would leave
        'noreply@resend.dev' to fail the same way. Reserved TLDs are refused for
        the same reason: they exist precisely so that they cannot receive mail.
        """
        address = self.EMAIL_FROM.strip()
        # Tolerate the "Display Name <addr@example.com>" form.
        if "<" in address and ">" in address:
            address = address[address.index("<") + 1 : address.index(">")].strip()

        if "@" not in address:
            raise ValueError(f"EMAIL_FROM is not an email address: {self.EMAIL_FROM!r}")

        domain = address.rsplit("@", 1)[1].lower().rstrip(".")

        if domain in _UNVERIFIABLE_SENDER_DOMAINS or domain.endswith(
            tuple(f".{d}" for d in _UNVERIFIABLE_SENDER_DOMAINS)
        ):
            if self.UNSAFE_STAGING_EMAIL_RECIPIENT:
                # Permitted, because delivery is restricted to the one
                # address that the shared sender can actually reach. The
                # fault this guard exists to prevent - mail silently failing
                # for everybody else - cannot occur when nobody else is a
                # recipient.
                return
            raise ValueError(
                f"EMAIL_FROM is {address!r}, which is a shared testing sender. "
                "It delivers only to the address that owns the provider account, "
                "so in production every consent request to an employee would "
                "fail. Verify your own domain and send from an address on it."
            )

        tld = domain.rsplit(".", 1)[-1] if "." in domain else domain
        if tld in _RESERVED_SENDER_TLDS:
            raise ValueError(
                f"EMAIL_FROM is {address!r}, on a reserved domain that cannot "
                "receive or send mail. Use an address on a domain you have "
                "verified with your email provider."
            )

    @model_validator(mode="after")
    def _validate_staging_recipient(self) -> "Settings":
        """Check the shape of the opt-in, and refuse it where it makes no sense.

        A malformed value would silently fail to match any recipient, turning
        "mail goes only to me" into "mail goes nowhere" - which is the failure
        this setting exists to avoid, arrived at from the other direction.
        """
        value = self.UNSAFE_STAGING_EMAIL_RECIPIENT.strip()
        if not value:
            return self

        if "@" not in value or value != value.strip() or " " in value:
            raise ValueError(
                "UNSAFE_STAGING_EMAIL_RECIPIENT must be a single email "
                f"address; got {value!r}. Leave it empty for any deployment "
                "that serves anybody but you."
            )

        if self.EMAIL_PROVIDER != "resend":
            raise ValueError(
                "UNSAFE_STAGING_EMAIL_RECIPIENT only means anything with "
                "EMAIL_PROVIDER='resend'. The logging sender delivers nothing "
                "and writes OTPs to the log, so restricting its recipient "
                "protects no one."
            )

        return self

    @model_validator(mode="after")
    def _validate_document_custody(self) -> "Settings":
        """Check the document master key at boot rather than at first upload.

        Two separate failures, both of which used to surface as a bare 500 on
        the first upload a real company attempted:

        A missing key in production. Uploads are not an optional extra - they
        are the only route a receiving company without an integration has, so a
        deployment without a key has a core path that fails every time while the
        service reports itself healthy. That is the same shape as the sender-
        address fault, and gets the same treatment.

        A malformed key in any environment. A truncated or mistyped value cannot
        be detected by reading it; it only fails when something tries to encrypt
        with it. Validating the shape here means a bad paste is a boot error
        naming the setting, rather than a 500 a week later.

        The base64 check is inline rather than imported from document_crypto,
        because that module reads this configuration - importing it here would
        be a cycle.
        """
        raw = self.DOCUMENT_ENCRYPTION_KEY

        if self.ENVIRONMENT == "production" and not raw:
            raise ValueError(
                "DOCUMENT_ENCRYPTION_KEY must be set in production. Without it "
                "every document upload fails, and the browser upload path is "
                "the only way a receiving company without its own integration "
                "can be sent anything."
            )

        if raw:
            import base64

            try:
                decoded = base64.b64decode(raw, validate=True)
            except (ValueError, TypeError) as exc:
                raise ValueError(
                    "DOCUMENT_ENCRYPTION_KEY is not valid base64."
                ) from exc
            if len(decoded) != 32:
                raise ValueError(
                    f"DOCUMENT_ENCRYPTION_KEY must decode to 32 bytes, got "
                    f"{len(decoded)}. Generate one with "
                    "app.core.document_crypto.generate_master_key()."
                )

        return self

    @model_validator(mode="after")
    def _validate_production_origins(self) -> "Settings":
        """Refuse to start in production with development-shaped settings.

        BACKEND_CORS_ORIGINS defaults to http://localhost:3000 and ALLOWED_HOSTS
        defaults to empty, because both are correct for a developer and neither
        can be guessed for a deployment. Left unchanged in production the first
        would allow a loopback origin to make credentialed requests while the
        real portal is refused, and the second would leave the Host header
        unvalidated. Both are silent: the service starts and looks healthy.

        A boot-time error is the only version of this that gets noticed.
        """
        if self.ENVIRONMENT != "production":
            return self

        if not self.ALLOWED_HOSTS:
            raise ValueError(
                "ALLOWED_HOSTS must list this API's real hostnames in production "
                "(e.g. 'docflow-api.onrender.com'). A wildcard across a shared "
                "platform domain accepts every other tenant's hostname."
            )

        for host in self.ALLOWED_HOSTS:
            if host == "*":
                raise ValueError(
                    "ALLOWED_HOSTS cannot be '*' in production; that disables "
                    "Host validation entirely."
                )

        if not self.BACKEND_CORS_ORIGINS:
            raise ValueError(
                "BACKEND_CORS_ORIGINS must name the portal's origin in production."
            )

        for origin in self.BACKEND_CORS_ORIGINS:
            if origin == "*":
                # Browsers already refuse a wildcard alongside credentials, so
                # this would not even work - it would just fail confusingly.
                raise ValueError(
                    "BACKEND_CORS_ORIGINS cannot be '*' with credentialed requests."
                )
            if not origin.startswith("https://"):
                raise ValueError(
                    f"BACKEND_CORS_ORIGINS must be https:// in production: {origin!r}"
                )
            host = origin.removeprefix("https://").split("/")[0].split(":")[0]
            if host in {"localhost", "127.0.0.1", "::1", "[::1]"}:
                raise ValueError(
                    f"BACKEND_CORS_ORIGINS names a loopback origin in production: "
                    f"{origin!r}"
                )

        return self

    @model_validator(mode="after")
    def _validate_secret_material(self) -> "Settings":
        """Refuse placeholders and reuse, in EVERY environment.

        WHY NOT PRODUCTION-ONLY
        -----------------------
        Every other guard here asks whether a development default would be
        wrong in production. These two are wrong everywhere, and they are the
        only checks in this file that a length requirement actively hides.

        `.env.example` ships each of these as 'replace-me-with-...', which is
        over 32 characters - so a deployment that copied the example and filled
        in only the database credentials would start, sign sessions with a value
        published in the repository, and report itself healthy. That is worse
        than leaving the variable unset, because unset fails loudly and this
        does not.

        Reuse is the same shape. The comment on SWEEP_TRIGGER_TOKEN says it is
        "distinct from SECRET_KEY so..." - an intent stated in prose and
        enforced nowhere. One value across SECRET_KEY, BLIND_INDEX_PEPPER and
        OTP_PEPPER means one disclosure breaks session signing AND the blind
        index over every employee email address, and the blind index is what
        stops the database revealing who is in it.
        """
        secrets_by_name = {
            "SECRET_KEY": self.SECRET_KEY,
            "BLIND_INDEX_PEPPER": self.BLIND_INDEX_PEPPER,
            "OTP_PEPPER": self.OTP_PEPPER,
            "SWEEP_TRIGGER_TOKEN": self.SWEEP_TRIGGER_TOKEN,
            "AUDIT_OVERSIGHT_TOKEN": self.AUDIT_OVERSIGHT_TOKEN,
        }

        for name, value in secrets_by_name.items():
            lowered = value.lower()
            if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
                raise ValueError(
                    f"{name} still contains a placeholder value. It is long "
                    "enough to pass the length check and is published in "
                    ".env.example, so it is public. Generate a real value, "
                    "e.g. `python -c \"import secrets; "
                    'print(secrets.token_urlsafe(48))"`.'
                )

        seen: dict[str, str] = {}
        for name, value in secrets_by_name.items():
            if value in seen:
                raise ValueError(
                    f"{name} has the same value as {seen[value]}. These must "
                    "differ: sharing one means a single disclosure breaks "
                    "everything derived from it, and the blind index over "
                    "employee emails is one of those things."
                )
            seen[value] = name

        return self

    @model_validator(mode="after")
    def _validate_cookie_delivery(self) -> "Settings":
        """Refuse a deployment whose session cookie cannot be delivered.

        THE FAILURE THIS CATCHES
        ------------------------
        Put the portal on one site and the API on another - a Vercel app
        calling a Render service, say - and the browser will not attach a
        SameSite=Strict cookie to the API request at all. Sign-in succeeds,
        the Set-Cookie is accepted, and every request after it is anonymous.
        What the user sees is a login that appears to work and a dashboard
        that bounces them back to the login page, with nothing wrong in any
        log. Nothing else here detects that, because each half is correctly
        configured on its own.

        So: if the portal's origin is on a different site from this API's
        hostnames, say so at boot and name the two ways out.

        HOW "DIFFERENT SITE" IS DECIDED
        -------------------------------
        By comparing the last two labels of each hostname, not a public
        suffix list. That is wrong for a registry like 'co.uk', where
        a.foo.co.uk and b.bar.co.uk would be read as the same site - so this
        can MISS a cross-site deployment. It never invents one, which is the
        direction a boot-time refusal has to err in.
        """
        # EVERY environment, not just production. A browser discards a
        # SameSite=None cookie that is not also Secure, so this combination
        # delivers nothing while looking configured - and a developer trying
        # it on http://localhost gets a sign-in that silently does nothing.
        if self.COOKIE_SAMESITE == "none" and not self.COOKIE_SECURE:
            raise ValueError(
                "COOKIE_SAMESITE='none' requires COOKIE_SECURE=true; a "
                "browser discards a SameSite=None cookie that is not Secure, "
                "so nothing would be delivered."
            )

        if self.ENVIRONMENT != "production":
            return self

        if self.COOKIE_SAMESITE == "none":
            # Deliberately chosen, and the operator owns the consequence:
            # Safari and Firefox block it as a third-party cookie.
            return self

        if self.PORTAL_PROXIES_API:
            # The browser talks only to the portal, so the cookie is
            # first-party however far apart the two deployments are. Declared
            # rather than detected: this process cannot see how requests
            # reach it.
            return self

        if not self.ALLOWED_HOSTS or not self.BACKEND_CORS_ORIGINS:
            # Those are required in production and reported by their own
            # validator; nothing useful can be said here without them.
            return self

        api_sites = {_site_of(host) for host in self.ALLOWED_HOSTS}
        api_sites.discard("")

        for origin in self.BACKEND_CORS_ORIGINS:
            portal_host = (
                origin.removeprefix("https://").removeprefix("http://")
                .split("/")[0].split(":")[0]
            )
            portal_site = _site_of(portal_host)
            if portal_site and api_sites and portal_site not in api_sites:
                raise ValueError(
                    f"The portal origin {origin!r} is on a different site "
                    f"({portal_site}) from this API ({', '.join(sorted(api_sites))}), "
                    f"so the browser will not send a SameSite="
                    f"{self.COOKIE_SAMESITE} session cookie to it. Sign-in "
                    "would appear to work and every request after it would be "
                    "anonymous. Either serve this API through the portal's "
                    "own origin - a rewrite of /api to this service keeps the "
                    "cookie first-party - and set PORTAL_PROXIES_API=true to "
                    "say so; or set COOKIE_SAMESITE=none with "
                    "COOKIE_SECURE=true, which Safari and Firefox block as a "
                    "third-party cookie."
                )

        return self

    @model_validator(mode="after")
    def _validate_production_deployment(self) -> "Settings":
        """Settings whose development default is silently wrong in production.

        Each of these boots cleanly, reports healthy, and breaks something that
        only somebody else ever sees - which is why none of them was found by
        using the product.
        """
        if self.ENVIRONMENT != "production":
            return self

        # These two URLs are sent to an EMPLOYEE, in an email. Nothing the
        # operator clicks reveals that they point at a developer's laptop: the
        # request succeeds, the mail is delivered, and the recipient is the
        # only one who sees a dead link. Consent gates every transfer, and
        # password reset is the only way back into a locked account.
        self._require_reachable_url("CONSENT_PORTAL_URL", self.CONSENT_PORTAL_URL)
        self._require_reachable_url("PASSWORD_RESET_URL", self.PASSWORD_RESET_URL)
        self._require_reachable_url("INVITE_PORTAL_URL", self.INVITE_PORTAL_URL)

        # Both values are dangerous in the wrong place, so neither default is
        # safe to inherit. Behind a proxy, leaving it false collapses every
        # anonymous rate limit into a single bucket keyed on the proxy's own
        # address - one attacker then locks out every user. Directly exposed,
        # setting it true lets any client spoof X-Forwarded-For and reset its
        # own budget at will. There is no correct guess, so require a choice.
        if "TRUST_PROXY_HEADERS" not in self.model_fields_set:
            raise ValueError(
                "TRUST_PROXY_HEADERS must be set explicitly in production. "
                "Set it to true when running behind a proxy that overwrites "
                "X-Forwarded-For (Render does), and false when the service is "
                "directly exposed. Both values are wrong in the other place, "
                "so there is no safe default to inherit."
            )

        if self.API_KEY_ENVIRONMENT != "live":
            # The prefix is how someone triages a leaked key. A production key
            # labelled dfk_test_ invites the conclusion that it does not matter.
            raise ValueError(
                "API_KEY_ENVIRONMENT must be 'live' in production; keys would "
                "otherwise be minted with a 'dfk_test_' prefix, which is what "
                "people read to decide whether a leaked key is serious."
            )

        if self.HSTS_MAX_AGE_SECONDS == 0:
            # Zero is a valid header value that tells browsers to forget the
            # policy, so the header is present and the protection is not.
            raise ValueError(
                "HSTS_MAX_AGE_SECONDS is 0 in production, which instructs "
                "browsers to stop enforcing HTTPS. The header would still be "
                "sent, so this looks configured while doing the opposite."
            )

        return self

    @staticmethod
    def _require_reachable_url(name: str, value: str) -> None:
        """A URL that must work from someone else's machine."""
        if not value.startswith("https://"):
            raise ValueError(
                f"{name} must be an https:// URL in production (got {value!r}). "
                "It is sent to an employee by email; http means their link is "
                "either refused or carries a single-use token in the clear."
            )

        host = value.removeprefix("https://").split("/")[0].split(":")[0].lower()
        if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"}:
            raise ValueError(
                f"{name} points at {host!r}, which in production means every "
                "recipient is sent a link to their own machine. Nothing fails "
                "on our side - the mail is delivered and the link is dead."
            )

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"


@lru_cache
def get_settings() -> Settings:
    """Cached accessor so the environment is parsed exactly once per process."""
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
