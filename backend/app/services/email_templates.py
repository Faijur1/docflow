"""Email bodies for the consent flow.

Kept separate from transport so the wording can be reviewed - and translated -
without reading HTTP code. These messages go to an employee who may never have
heard of this platform, so they say who is asking, what for, and what happens if
the recipient does nothing.

WHAT THESE MESSAGES MUST NEVER CONTAIN
  * the consent token and the OTP in the SAME message - they are separate
    factors and are sent separately
  * any document content, or any personal data beyond what the recipient
    already knows about themselves
  * tracking pixels or click-tracking redirects: a consent notice must not
    quietly report the data principal's behaviour back to us
"""

from __future__ import annotations

import html
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class EmailContent:
    subject: str
    text: str
    html: str


def _wrap(body_html: str) -> str:
    """Minimal, inline-styled HTML. No external assets, no tracking."""
    return (
        '<!doctype html><html><body style="margin:0;padding:24px;'
        'font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
        'font-size:15px;line-height:1.55;color:#1a1a1a;background:#f6f7f9">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;'
        'border:1px solid #e3e5e8;border-radius:8px;padding:28px">'
        f"{body_html}"
        '<hr style="border:none;border-top:1px solid #e3e5e8;margin:24px 0">'
        '<p style="font-size:12px;color:#6b7280;margin:0">'
        "DocFlow transfers employment documents between employers only with the "
        "employee&rsquo;s consent. We never store the documents themselves."
        "</p></div></body></html>"
    )


def consent_request_email(
    *, employee_name: str, from_company: str, to_company: str, consent_url: str
) -> EmailContent:
    """The message carrying the consent link. Contains no OTP."""
    name = html.escape(employee_name)
    old = html.escape(from_company)
    new = html.escape(to_company)
    url = html.escape(consent_url, quote=True)

    text = f"""Hello {employee_name},

{to_company} has asked to receive some of your employment documents from
{from_company}.

Nothing will be shared unless you agree. To read exactly what is being
requested and decide, open this link:

{consent_url}

You will be asked for a one-time password, sent in a separate email, to
confirm it is really you.

If you do nothing, the request expires and no documents are transferred.
If you were not expecting this, you can safely ignore this email - or refuse
the request using the link above.

This link is personal to you. Please do not forward it.
"""

    body = (
        f"<p>Hello {name},</p>"
        f"<p><strong>{new}</strong> has asked to receive some of your "
        f"employment documents from <strong>{old}</strong>.</p>"
        "<p>Nothing will be shared unless you agree. To read exactly what is "
        "being requested and decide:</p>"
        f'<p style="margin:24px 0"><a href="{url}" '
        'style="background:#1f6feb;color:#ffffff;text-decoration:none;'
        'padding:11px 20px;border-radius:6px;display:inline-block">'
        "Review this request</a></p>"
        "<p>You will be asked for a one-time password, sent in a separate "
        "email, to confirm it is really you.</p>"
        "<p>If you do nothing, the request expires and no documents are "
        "transferred. If you were not expecting this, you can safely ignore "
        "this email &mdash; or refuse the request using the link above.</p>"
        '<p style="color:#6b7280;font-size:13px">This link is personal to you. '
        "Please do not forward it.</p>"
    )

    return EmailContent(
        subject=f"{to_company} has requested your employment documents",
        text=text,
        html=_wrap(body),
    )


def withdrawal_request_email(
    *, employee_name: str, from_company: str, to_company: str, consent_url: str
) -> EmailContent:
    """The message carrying the withdrawal link. Contains no OTP.

    Deliberately not the consent_request wording. Someone who is trying to stop
    a transfer must not receive a message asking them to approve one - at best
    it reads as a system that did not hear them, at worst as a second request
    they have to refuse again. Every sentence here is about stopping.

    It also states what withdrawal can and cannot do, because the consent notice
    does and the two must agree: it halts a transfer that has not finished and
    deletes documents still held, but it cannot recall what was already
    delivered. Promising a recall in an email would be a promise nothing can
    keep.
    """
    name = html.escape(employee_name)
    old = html.escape(from_company)
    new = html.escape(to_company)
    url = html.escape(consent_url, quote=True)

    text = f"""Hello {employee_name},

You asked to withdraw your consent for the transfer of your employment
documents from {from_company} to {to_company}.

To confirm, open this link:

{consent_url}

You will be asked for a one-time password, sent in a separate email, to
confirm it is really you. Withdrawing is as easy as giving consent was, and
you do not need to give a reason.

Once confirmed, we stop the transfer if it has not already finished, and delete
any of your documents we are still holding for it. We cannot recall documents
that have already been delivered to {to_company}.

If you did not ask for this, you can ignore this email. Nothing changes unless
you confirm using the link above.

This link is personal to you. Please do not forward it.
"""

    body = (
        f"<p>Hello {name},</p>"
        f"<p>You asked to withdraw your consent for the transfer of your "
        f"employment documents from <strong>{old}</strong> to "
        f"<strong>{new}</strong>.</p>"
        "<p>To confirm:</p>"
        f'<p style="margin:24px 0"><a href="{url}" '
        'style="background:#b42318;color:#ffffff;text-decoration:none;'
        'padding:11px 20px;border-radius:6px;display:inline-block">'
        "Confirm withdrawal</a></p>"
        "<p>You will be asked for a one-time password, sent in a separate "
        "email, to confirm it is really you. Withdrawing is as easy as giving "
        "consent was, and you do not need to give a reason.</p>"
        f"<p>Once confirmed, we stop the transfer if it has not already "
        f"finished, and delete any of your documents we are still holding for "
        f"it. We cannot recall documents that have already been delivered to "
        f"<strong>{new}</strong>.</p>"
        "<p>If you did not ask for this, you can ignore this email. Nothing "
        "changes unless you confirm using the link above.</p>"
        '<p style="color:#6b7280;font-size:13px">This link is personal to you. '
        "Please do not forward it.</p>"
    )

    return EmailContent(
        subject="Confirm withdrawing your consent",
        text=text,
        html=_wrap(body),
    )


def otp_email(*, otp: str, expires_in_minutes: int) -> EmailContent:
    """The message carrying the one-time password. Contains no link.

    Deliberately sparse: it names no company and no documents, so a code
    intercepted in isolation reveals nothing about the employee or the request.
    """
    text = f"""Your DocFlow one-time password is:

    {otp}

It expires in {expires_in_minutes} minutes and can be used once.

Enter it on the consent page you already have open. Nobody from DocFlow or
from either employer will ever ask you for this code. If you did not request
it, ignore this email - no action will be taken without it.
"""

    body = (
        "<p>Your DocFlow one-time password is:</p>"
        f'<p style="font-size:30px;font-weight:600;letter-spacing:5px;'
        f'margin:20px 0;font-family:ui-monospace,SFMono-Regular,Menlo,monospace">'
        f"{html.escape(otp)}</p>"
        f"<p>It expires in {expires_in_minutes} minutes and can be used once.</p>"
        "<p>Enter it on the consent page you already have open.</p>"
        '<p style="color:#6b7280;font-size:13px">Nobody from DocFlow or from '
        "either employer will ever ask you for this code. If you did not "
        "request it, ignore this email &mdash; no action will be taken "
        "without it.</p>"
    )

    return EmailContent(
        subject="Your DocFlow one-time password",
        text=text,
        html=_wrap(body),
    )


def password_reset_email(
    *, full_name: str, reset_url: str, expires_in_minutes: int
) -> EmailContent:
    """The message carrying a password reset link.

    Says plainly that ignoring it is safe. Most people who receive an
    unexpected reset email did not request one, and the useful instruction for
    them is "do nothing", not a support number.
    """
    name = html.escape(full_name)
    url = html.escape(reset_url, quote=True)

    text = f"""Hello {full_name},

Someone asked to reset the password for your DocFlow account. If that was
you, use this link to choose a new one:

{reset_url}

The link works once and expires in {expires_in_minutes} minutes.

Choosing a new password also signs you out everywhere else.

If you did not ask for this, you can ignore this email. Your password has not
changed and nothing happens unless the link above is used.
"""

    body = (
        f"<p>Hello {name},</p>"
        "<p>Someone asked to reset the password for your DocFlow account. "
        "If that was you, choose a new one here:</p>"
        f'<p style="margin:24px 0"><a href="{url}" '
        'style="background:#1f6feb;color:#ffffff;text-decoration:none;'
        'padding:11px 20px;border-radius:6px;display:inline-block">'
        "Choose a new password</a></p>"
        f"<p>The link works once and expires in {expires_in_minutes} minutes.</p>"
        "<p>Choosing a new password also signs you out everywhere else.</p>"
        '<p style="color:#6b7280;font-size:13px">If you did not ask for this, '
        "you can ignore this email. Your password has not changed, and nothing "
        "happens unless the link above is used.</p>"
    )

    return EmailContent(
        subject="Reset your DocFlow password",
        text=text,
        html=_wrap(body),
    )


def invite_email(
    *,
    full_name: str,
    company_name: str,
    inviter_name: str | None,
    invite_url: str,
    expires_in_hours: int,
) -> EmailContent:
    """An invitation to join a company's account.

    Names the company and, where known, the person who sent it. An invitation
    from nobody in particular to an unnamed organisation is indistinguishable
    from a phishing mail, and the recipient is about to be asked to set a
    password.

    Says plainly that a code follows. Someone who chooses a password and then
    receives six unexplained digits has been given two reasons to worry.

    EVERY INTERPOLATED VALUE IS ESCAPED
    -----------------------------------
    company_name is chosen by the company at registration and inviter_name by
    whoever holds the account, so both are attacker-controlled as far as this
    template is concerned. Dropping either into HTML unescaped would let a
    registered company send markup of its choosing to any address it names.
    """
    name = html.escape(full_name)
    company = html.escape(company_name)
    url = html.escape(invite_url, quote=True)
    by = f" by {html.escape(inviter_name)}" if inviter_name else ""

    body = (
        f"<p>Hello {name},</p>"
        f"<p>You have been invited{by} to join <strong>{company}</strong> on "
        "DocFlow, which handles the transfer of employment documents between "
        "employers.</p>"
        "<p>Setting up your account takes two steps: choose a password, then "
        "enter a short code we will email you, to confirm this address is "
        "yours.</p>"
        f'<p style="margin:24px 0"><a href="{url}" '
        'style="background:#1f6feb;color:#ffffff;text-decoration:none;'
        'padding:12px 20px;border-radius:6px;display:inline-block">'
        "Set up your account</a></p>"
        f'<p style="color:#6b7280;font-size:13px">This invitation expires in '
        f"{expires_in_hours} hours. If you were not expecting it, ignore this "
        "email and no account will be created.</p>"
    )

    text = (
        f"Hello {full_name},\n\n"
        f"You have been invited{f' by {inviter_name}' if inviter_name else ''} "
        f"to join {company_name} on DocFlow.\n\n"
        "Setting up your account takes two steps: choose a password, then "
        "enter a short code we will email you, to confirm this address is "
        "yours.\n\n"
        f"{invite_url}\n\n"
        f"This invitation expires in {expires_in_hours} hours. If you were "
        "not expecting it, ignore this email and no account will be "
        "created.\n"
    )

    return EmailContent(
        subject=f"You have been invited to join {company_name} on DocFlow",
        html=_wrap(body),
        text=text,
    )
