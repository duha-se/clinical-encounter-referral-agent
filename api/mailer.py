"""Email for account verification and password reset (SMTP, Python standard library).

Configuration comes from the environment only; nothing here is stored in the repository:

    RAFIQ_SMTP_HOST, RAFIQ_SMTP_PORT (587), RAFIQ_SMTP_SECURITY (starttls | ssl | none),
    RAFIQ_SMTP_USER, RAFIQ_SMTP_PASSWORD, RAFIQ_MAIL_FROM ("Rafiq <no-reply@example.org>")

TLS certificates are verified (ssl.create_default_context). `none` (no encryption) is refused unless the host is this
computer (a local capture server for tests). Messages are plain text only: no HTML, so nothing in a name can become
markup. A failed delivery is logged with its exception type only - never the address, the link or the token.
Sending runs on one background thread, so an answer takes the same time whether or not an email was sent (the API
must not reveal which addresses have accounts).
"""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

log = logging.getLogger("rafiq.mail")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

TEMPLATES: dict[str, dict[str, tuple[str, str]]] = {
    "verify_email": {
        "en": ("Confirm your Rafiq email address",
               "Hello {name},\n\nConfirm this email address for your Rafiq account by opening this link within "
               "24 hours:\n\n{link}\n\nIf you did not create a Rafiq account, ignore this email. Nobody can use it "
               "without this link.\n\nRafiq (synthetic data only, not clinically validated)"),
        "ar": ("تأكيد بريدك الإلكتروني في رفيق",
               "مرحباً {name}،\n\nأكّد عنوان البريد هذا لحسابك في رفيق بفتح الرابط التالي خلال 24 ساعة:\n\n{link}\n\n"
               "إن لم تنشئ حساباً في رفيق فتجاهل هذه الرسالة؛ لا يمكن لأحد استخدامه دون هذا الرابط.\n\n"
               "رفيق (بيانات اصطناعية فقط، غير مُعتمد سريرياً)"),
        "he": ("אישור כתובת הדוא״ל שלך ברפיק",
               "שלום {name},\n\nיש לאשר את כתובת הדוא״ל הזו לחשבון רפיק שלך על ידי פתיחת הקישור בתוך 24 שעות:\n\n"
               "{link}\n\nאם לא יצרת חשבון ברפיק, אפשר להתעלם מהודעה זו; אי אפשר להשתמש בו בלי הקישור.\n\n"
               "רפיק (נתונים סינתטיים בלבד, לא מאומת קלינית)"),
    },
    "reset_password": {
        "en": ("Reset your Rafiq password",
               "Hello {name},\n\nSomeone asked to reset the password of your Rafiq account. To choose a new "
               "password, open this link within 30 minutes:\n\n{link}\n\nThe link works once. If you did not ask "
               "for this, ignore this email: your password stays the same.\n\nRafiq"),
        "ar": ("إعادة تعيين كلمة مرور رفيق",
               "مرحباً {name}،\n\nطُلبت إعادة تعيين كلمة مرور حسابك في رفيق. لاختيار كلمة مرور جديدة افتح الرابط "
               "التالي خلال 30 دقيقة:\n\n{link}\n\nيعمل الرابط مرة واحدة. إن لم تطلب ذلك فتجاهل الرسالة؛ تبقى "
               "كلمة مرورك كما هي.\n\nرفيق"),
        "he": ("איפוס הסיסמה שלך ברפיק",
               "שלום {name},\n\nהתבקש איפוס סיסמה לחשבון רפיק שלך. לבחירת סיסמה חדשה יש לפתוח את הקישור בתוך "
               "30 דקות:\n\n{link}\n\nהקישור פועל פעם אחת. אם לא ביקשת זאת, אפשר להתעלם; הסיסמה לא תשתנה.\n\nרפיק"),
    },
    "already_registered": {
        "en": ("Your Rafiq account",
               "Hello {name},\n\nSomeone tried to create a Rafiq account with this email address, which already "
               "has one. No second account was created. To sign in, use your password or Continue with Google. "
               "If you forgot your password, use \"Forgot password\":\n\n{link}\n\nRafiq"),
        "ar": ("حسابك في رفيق",
               "مرحباً {name}،\n\nحاول أحدهم إنشاء حساب في رفيق بعنوان البريد هذا، وله حساب من قبل. لم يُنشأ حساب "
               "ثانٍ. لتسجيل الدخول استخدم كلمة مرورك أو «المتابعة باستخدام Google». إن نسيت كلمة المرور فاستخدم "
               "«نسيت كلمة المرور»:\n\n{link}\n\nرفيق"),
        "he": ("החשבון שלך ברפיק",
               "שלום {name},\n\nמישהו ניסה ליצור חשבון רפיק עם כתובת הדוא״ל הזו, שכבר יש לה חשבון. לא נוצר חשבון "
               "שני. לכניסה יש להשתמש בסיסמה או ב״המשך עם Google״. אם שכחת את הסיסמה, יש להשתמש ב״שכחתי "
               "סיסמה״:\n\n{link}\n\nרפיק"),
    },
}


# First line of every message: which account the email is about. Several Rafiq emails can share a subject (Gmail
# then shows them as one conversation), so the recipient is named where the preview line shows it.
FOR_LINE = {"en": "For the Rafiq account {email}", "ar": "لحساب رفيق {email}", "he": "עבור חשבון רפיק {email}"}


class MailError(Exception):
    pass


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    security: str  # starttls | ssl | none
    user: str | None
    password: str | None
    sender: str

    @classmethod
    def from_env(cls, env: dict | None = None) -> "SmtpConfig | None":
        env = os.environ if env is None else env
        host = (env.get("RAFIQ_SMTP_HOST") or "").strip()
        if not host:
            return None
        security = (env.get("RAFIQ_SMTP_SECURITY") or "starttls").strip().lower()
        if security not in ("starttls", "ssl", "none"):
            raise MailError("RAFIQ_SMTP_SECURITY must be starttls, ssl or none")
        if security == "none" and host not in LOCAL_HOSTS:
            raise MailError("unencrypted SMTP is only allowed to this computer")
        port = int(env.get("RAFIQ_SMTP_PORT") or (465 if security == "ssl" else 587))
        sender = (env.get("RAFIQ_MAIL_FROM") or "").strip()
        if "@" not in parseaddr(sender)[1]:
            raise MailError("RAFIQ_MAIL_FROM must be an email address")
        return cls(host, port, security, env.get("RAFIQ_SMTP_USER") or None, env.get("RAFIQ_SMTP_PASSWORD") or None,
                   sender)


class Mailer:
    def __init__(self, config: SmtpConfig | None) -> None:
        self.config = config
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rafiq-mail")

    @property
    def enabled(self) -> bool:
        return self.config is not None

    def compose(self, kind: str, lang: str, to: str, name: str, link: str) -> EmailMessage:
        subject, body = TEMPLATES[kind].get(lang) or TEMPLATES[kind]["en"]
        msg = EmailMessage()  # raises on CR/LF in a header value: no header injection
        msg["From"] = self.config.sender
        msg["To"] = formataddr(("", to))
        msg["Subject"] = subject
        msg["Message-ID"] = make_msgid(domain=parseaddr(self.config.sender)[1].split("@")[-1])
        msg["Auto-Submitted"] = "auto-generated"
        first = (FOR_LINE.get(lang) or FOR_LINE["en"]).format(email=to)
        msg.set_content(first + "\n\n" + body.format(name=" ".join(name.split())[:80], link=link))
        return msg

    def deliver(self, msg: EmailMessage) -> None:
        c = self.config
        context = ssl.create_default_context()
        try:
            if c.security == "ssl":
                server: smtplib.SMTP = smtplib.SMTP_SSL(c.host, c.port, timeout=20, context=context)
            else:
                server = smtplib.SMTP(c.host, c.port, timeout=20)
            with server:
                server.ehlo()
                if c.security == "starttls":
                    server.starttls(context=context)
                    server.ehlo()
                if c.user:
                    server.login(c.user, c.password or "")
                server.send_message(msg)
        except (OSError, smtplib.SMTPException) as exc:
            raise MailError(type(exc).__name__) from None

    def send(self, kind: str, lang: str, to: str, name: str, link: str) -> Future | None:
        """Queue one email. Returns the Future (tests wait on it); errors are logged by type only."""
        if not self.enabled:
            return None
        msg = self.compose(kind, lang, to, name, link)

        def job() -> None:
            try:
                self.deliver(msg)
            except MailError as exc:
                log.error("email (%s) not delivered: %s", kind, exc)

        return self._pool.submit(job)
