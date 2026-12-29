# Sign-in setup: email delivery and Continue with Google

Rafiq has two ways to sign in, both leading to the same doctor account:

1. **Email and password.** Registration asks for full name, email, a password just for Rafiq, and the password again.
   Rafiq emails a confirmation link (valid 24 hours). The doctor can sign in only after opening it. "Forgot
   password?" emails a reset link (valid 30 minutes, works once). A reset ends every session of the account.
2. **Continue with Google.** OAuth 2.0 / OpenID Connect, authorization code flow with PKCE, verified on the server
   (`api/google.py`). Only the scopes `openid email profile` are requested. Rafiq never asks for Gmail, Drive or any
   other Google data.

**Clinical access** (seeing patients and visits) depends on where Rafiq runs:

| Where | Policy | A new account |
|---|---|---|
| **Academic / testing version**: `RAFIQ_PUBLIC_URL` is `localhost` or `127.0.0.1` | approval not required (default) | opens the app as soon as its email is confirmed by the emailed link, or verified by Google. No waiting page. |
| **Any other address** (a real clinical deployment) | approval **always required** | sees "waiting for clinical access" until an administrator grants it (below). `RAFIQ_CLINICAL_APPROVAL=off` is refused at start-up. |

`RAFIQ_CLINICAL_APPROVAL=required` turns approval on for the local version too (to test that path). In both modes an
account must be verified before it can sign in at all. Consent, transcript review, the doctor's approval of the
documentation and the audit log apply in both. The policy is evaluated when an account is read, so switching it
changes no stored data: stored approvals keep their meaning for a deployment with required approval.

Granting access where approval is required:

```bash
RAFIQ_APP_DB="$PWD/data/encounters/rafiq_app.db" .venv/bin/python -m api.admin list
RAFIQ_APP_DB="$PWD/data/encounters/rafiq_app.db" .venv/bin/python -m api.admin approve doctor@example.org
RAFIQ_APP_DB="$PWD/data/encounters/rafiq_app.db" .venv/bin/python -m api.admin revoke  doctor@example.org
```

**Accounts from before email sign-in** (username only) keep their visits, documents and clinical access,
but have no email address yet. Give them one, after which the doctor signs in, chooses "send the confirmation email
again", and opens the link:

```bash
.venv/bin/python -m api.admin set-email dr.amal doctor@example.org
```

## Never commit credentials

Every credential is read from **environment variables only**. Nothing is stored in the repository or the database.

Keep the values in a file **outside the repository**, readable only by you:

```bash
touch ~/.rafiq-secrets.env && chmod 600 ~/.rafiq-secrets.env   # edit it with any editor
set -a; source ~/.rafiq-secrets.env; set +a                     # before starting the server
```

`.env` and `.env*` files inside the project are ignored by git, but a file outside the project cannot be added by
mistake at all. Don't paste these values into chats, issues or pull requests.

## 1. The public address

```bash
RAFIQ_PUBLIC_URL=http://localhost:8000      # exactly the address doctors open, no path, no trailing slash
```

This address is used in the emailed links and as the Google redirect URI
(`RAFIQ_PUBLIC_URL/api/auth/google/callback`). For Google, open Rafiq at this exact address: `127.0.0.1` and
`localhost` are different addresses to a browser, and the sign-in is tied to the one it started on. Behind HTTPS, use
`https://...`; the cookies then become `Secure` automatically.

With the Vite development server, use `RAFIQ_PUBLIC_URL=http://localhost:5173` and open that address. Vite forwards
`/api` to port 8000 and keeps the address.

## 2. Email delivery (SMTP)

Any SMTP service works: the university's or the organization's mail server, or a transactional email service
(Brevo, Mailgun, Amazon SES, Postmark, and others). Use a sender address for Rafiq, not a personal mailbox.

```bash
RAFIQ_SMTP_HOST=smtp.example.org
RAFIQ_SMTP_PORT=587                 # 587 with starttls (default), 465 with ssl
RAFIQ_SMTP_SECURITY=starttls        # starttls | ssl  (TLS certificates are verified)
RAFIQ_SMTP_USER=rafiq-sender@example.org
RAFIQ_SMTP_PASSWORD=...             # the SMTP password or API key from the provider
RAFIQ_MAIL_FROM="Rafiq <rafiq-sender@example.org>"
```

- **Gmail as the sender** works only with a dedicated Google account that has 2-step verification and an *App
  password* (Google Account → Security → App passwords). Never use the account's normal password:
  `RAFIQ_SMTP_HOST=smtp.gmail.com`, `RAFIQ_SMTP_PORT=587`, user = that address, password = the 16-character app
  password.
- For transactional services, the provider's dashboard gives the SMTP host, user and key. Verify the sender domain
  there (SPF/DKIM) so the messages are not marked as spam.
- Unencrypted SMTP (`RAFIQ_SMTP_SECURITY=none`) is refused unless the host is this computer.
- Without `RAFIQ_SMTP_HOST`, registration and password reset answer "email sending is not set up" and the sign-in page
  says so. No account is created that could never be confirmed.
- **Local trial without a mail provider:** run the capture server from the tests. It accepts SMTP on this computer
  and writes each message as a `.eml` file. It delivers nothing anywhere else.

  ```bash
  .venv/bin/python -m tests.smtp_sink --port 2525 --dir data/encounters/mail_outbox &
  RAFIQ_SMTP_HOST=127.0.0.1 RAFIQ_SMTP_PORT=2525 RAFIQ_SMTP_SECURITY=none \
  RAFIQ_MAIL_FROM="Rafiq <no-reply@localhost>" ...start the server...
  ```

  Open the newest file in `data/encounters/mail_outbox/` (ignored by git) to find the link.

## 3. Google Cloud OAuth client

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project (or choose one) for Rafiq.
2. **Google Auth Platform → Branding** (formerly the "OAuth consent screen"): app name "Rafiq", a support email, and
   the developer contact. **Audience**: *External*, publishing status *Testing*, and add the Google accounts that may
   sign in as **test users**. Testing mode needs no Google verification for these scopes.
3. **Data Access → Add or remove scopes**: choose only `openid`, `.../auth/userinfo.email` and
   `.../auth/userinfo.profile`. Add no Gmail or other scopes.
4. **Clients → Create client** → *Web application*:
   - Authorized JavaScript origins: not needed (the server does the exchange).
   - **Authorized redirect URIs**: `http://localhost:8000/api/auth/google/callback`. This must be exactly
     `RAFIQ_PUBLIC_URL` + `/api/auth/google/callback`. Add the `https://` address of a real deployment too.
5. Copy the **Client ID** and **Client secret** into your secrets file:

   ```bash
   RAFIQ_GOOGLE_CLIENT_ID=1234567890-abc.apps.googleusercontent.com
   RAFIQ_GOOGLE_CLIENT_SECRET=...
   ```

   Rafiq never prints the secret. Don't commit or share it. If it leaks, reset it in the console.

Without both variables, the "Continue with Google" button is shown disabled with "Google sign-in is not set up on this
server yet".

### What Rafiq checks on every Google sign-in

- `state` (single use, 10 minutes, tied to the browser by an HttpOnly cookie), `nonce`, and PKCE S256.
- The ID token's RS256 signature against Google's published keys. Other algorithms are refused.
- The issuer (`accounts.google.com`), the audience (= the client ID), the expiry, and `email_verified = true`.
- The account is found by Google's stable subject id, never by email alone. If a **confirmed** Rafiq account already
  uses that email, Google is **not** linked automatically. The doctor signs in with the Rafiq password, opens **My
  account → Link a Google account**, enters the password again, and chooses the Google account with the same email.
- If an **unconfirmed** registration uses that email (nobody proved they own it), the Google-verified owner takes the
  account over. Its password, sessions and confirmation links are removed, so whoever registered it first cannot get
  in.
- One Google account links to at most one Rafiq account, and one Rafiq account to at most one Google account.

### Check it with your own client

The automated tests use a local OpenID provider in place of Google (`tests/oidc_provider.py`). It issues real
RS256-signed tokens, with real codes and PKCE, so every check above runs. A round trip through Google itself needs
your client:

1. Put the variables above in your secrets file and `source` it.
2. Start the server, open `RAFIQ_PUBLIC_URL`, and choose "Continue with Google" with a test-user account.
3. Expected: Google's consent screen lists only name, email and profile picture. Back in Rafiq, a new account
   opens the app at once on localhost ("Your Rafiq account was created with Google"). Where approval is required it
   shows "waiting for clinical access" until `python -m api.admin approve <email>`.

## Account security, in short

- Passwords: scrypt with a random salt. Each password must have 10–128 characters and must not be the email or the
  name. 5 wrong passwords lock the account for 5 minutes. Attempts are limited per client.
- At most 3 emails per account and 10 per client address in 15 minutes. These limits are kept in memory, so a restart
  clears them. Behind a shared clinic address, the client limit is shared too.
- Registration, "forgot password" and "send again" give the same answer whether or not the address has an account.
  If the address already has one, the owner gets an email and nothing is created.
- Sessions: an HttpOnly, SameSite=Strict cookie, 12 hours. Only a SHA-256 hash of the token is stored. Changes need
  the `X-Rafiq-CSRF` header.
- `auth_events` (append-only) records account events (created, confirmed, signed in, locked, reset, linked, access
  granted or revoked). It stores no email, password, token or IP address.
