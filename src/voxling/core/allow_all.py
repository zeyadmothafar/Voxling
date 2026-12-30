"""Allow everything (expert): Voxling stops asking before ordinary risky actions, never before protected ones.

The switch is ``Settings.allow_all``: "off", "session" (only until Voxling closes: the settings file never keeps
it) or "always". Only the warning dialog turns it on (``voxling.ui.allow_all_dialog``, from Settings > Safety or
the tray menu), after a tick box and a short wait. Saying "allow everything" or "stop asking me" only *offers*
it (``match_phrase``): the dialog opens, and the user still has to confirm there. Settings, the tray menu and
"ask me first again" turn it off.

What it skips, while it is on (``SafetyGate.check`` and ``SkillRunner``): the confirmations of ordinary risky
actions (mouse and keyboard use, clicks and typing, commands, the Run dialog and shells, deletes that go to the
Recycle Bin, closing apps, system settings, ordinary messages and emails, Office edits) and the "may Voxling use
your mouse?" question. Each step done that way is marked "Done without asking (Allow everything)" in its
receipt and in History.

What still asks (``PROTECTED``), whatever else is on. "Ask before risky actions" off (``Settings.confirmations``)
uses the same areas: it skips ordinary questions only, and these still ask (``OFF_NOTES`` says why):

* ``money``: paying, ordering, checkout and payment pages, card and bank numbers, bank transfers, wallets
  and crypto, gift cards, subscriptions, billing and invoices, banking apps;
* ``credentials``: passwords and password resets, PINs, one-time codes and second factors, passkeys, keys,
  tokens and recovery phrases, password managers, sign-in pages, network shares (opening one sends your
  Windows sign-in);

Captions and titles are read in English, Arabic (MSA, Gulf, Egyptian and Levantine), Spanish, French, Dutch
and German. Page addresses count too (``url_category``): an opened address, a link's address and a browser
title that shows one; a whole path segment such as /checkout, /pay, /billing, /wallet, /signin, /login,
/password, /2fa or /verify, or a host such as pay.* or login.*, is protected.
* ``sensitive``: personal data or files leaving the PC (ID, passport, health and financial details in a
  message or a form, uploads and attachments, sharing, data sent to an online service);
* ``security``: Windows Security, antivirus and the firewall, user accounts and administrator rights, erasing
  for good (beyond the Recycle Bin), formatting and encrypting drives;
* ``events``: deleting an event from the user's calendar (other people may be told, and there is no Recycle Bin);
* ``unclear``: anything Voxling cannot place; it asks.

What always stands: every refusal of the gate, Settings > Apps (Blocked, Hidden and Ask first), sharing one
window, Practice, spending limits, windows running as administrator, Esc twice and the user's own mouse or
keyboard taking over. Pure Python, no Qt.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any
from urllib.parse import unquote, urlsplit

from .text import N_, join

OFF, SESSION, ALWAYS = "off", "session", "always"
CHOICES: tuple[str, ...] = (OFF, SESSION, ALWAYS)

MONEY, CREDENTIALS, SENSITIVE, SECURITY, UNCLEAR = "money", "credentials", "sensitive", "security", "unclear"
EVENTS, INSTALLS, POWER = "events", "installs", "power"
PROTECTED: tuple[str, ...] = (MONEY, CREDENTIALS, SENSITIVE, SECURITY, EVENTS, INSTALLS, POWER, UNCLEAR)

# Added to the reason of a question Allow everything did not skip.
NOTES: dict[str, str] = {
    MONEY: N_("Even with Allow everything on, Voxling asks before anything to do with money."),  # tr: said under a question Voxling still asks; "Allow everything" is the name of a setting
    CREDENTIALS: N_("Even with Allow everything on, Voxling asks before anything to do with passwords, codes or "
                    "keys."),  # tr: said under a question Voxling still asks; "Allow everything" is the name of a setting
    SENSITIVE: N_("Even with Allow everything on, Voxling asks before personal data or files leave this PC."),  # tr: said under a question Voxling still asks; "Allow everything" is the name of a setting
    SECURITY: N_("Even with Allow everything on, Voxling asks before changes to security, accounts or drives."),  # tr: said under a question Voxling still asks; "Allow everything" is the name of a setting
    EVENTS: N_("Even with Allow everything on, Voxling asks before it deletes an event from your calendar."),  # tr: said under a question Voxling still asks; "Allow everything" is the name of a setting
    INSTALLS: N_("Even with Allow everything on, Voxling asks before it installs, updates or removes a program."),  # tr: said under a question Voxling still asks; "Allow everything" is the name of a setting
    POWER: N_("Even with Allow everything on, Voxling asks before it shuts down or restarts the PC or signs you out."),  # tr: said under a question Voxling still asks; "Allow everything" is the name of a setting
    UNCLEAR: N_("Even with Allow everything on, Voxling asks when it cannot tell how risky a step is."),  # tr: said under a question Voxling still asks; "Allow everything" is the name of a setting
}
# The same notes when "Ask before risky actions" is off (``Settings.confirmations``): that switch skips only
# ordinary questions, never the protected ones.
OFF_NOTES: dict[str, str] = {
    MONEY: N_("Even with \"Ask before risky actions\" off, Voxling asks before anything to do with money."),  # tr: said under a question Voxling still asks; "Ask before risky actions" is the name of a setting
    CREDENTIALS: N_("Even with \"Ask before risky actions\" off, Voxling asks before anything to do with passwords, "
                    "codes or keys."),  # tr: said under a question Voxling still asks; "Ask before risky actions" is the name of a setting
    SENSITIVE: N_("Even with \"Ask before risky actions\" off, Voxling asks before personal data or files leave "
                  "this PC."),  # tr: said under a question Voxling still asks; "Ask before risky actions" is the name of a setting
    SECURITY: N_("Even with \"Ask before risky actions\" off, Voxling asks before changes to security, accounts or "
                 "drives."),  # tr: said under a question Voxling still asks; "Ask before risky actions" is the name of a setting
    EVENTS: N_("Even with \"Ask before risky actions\" off, Voxling asks before it deletes an event from your "
               "calendar."),  # tr: said under a question Voxling still asks; "Ask before risky actions" is the name of a setting
    INSTALLS: N_("Even with \"Ask before risky actions\" off, Voxling asks before it installs, updates or removes a "
                 "program."),  # tr: said under a question Voxling still asks; "Ask before risky actions" is the name of a setting
    POWER: N_("Even with \"Ask before risky actions\" off, Voxling asks before it shuts down or restarts the PC or "
              "signs you out."),  # tr: said under a question Voxling still asks; "Ask before risky actions" is the name of a setting
    UNCLEAR: N_("Even with \"Ask before risky actions\" off, Voxling asks when it cannot tell how risky a step "
                "is."),  # tr: said under a question Voxling still asks; "Ask before risky actions" is the name of a setting
}
UNASKED = N_("Done without asking (Allow everything)")  # tr: beside a step in a receipt or History: Voxling did it without the usual question because the setting "Allow everything" was on
NAME = N_("Allow everything (expert)")  # tr: the name of a setting: Voxling stops asking before risky actions, except money, passwords, personal data and security


def active(settings: Any) -> bool:
    """Allow everything is on (for this session or always)."""
    return getattr(settings, "allow_all", OFF) in (SESSION, ALWAYS)


def note(category: str, reason: str = "", *, confirmations_off: bool = False) -> str:
    """The reason of a protected question: the step's own reason, then why Allow everything (or, with
    ``confirmations_off``, "Ask before risky actions" off) still asks."""
    notes = OFF_NOTES if confirmations_off else NOTES
    extra = notes.get(category, notes[UNCLEAR])
    return join(reason, extra) if reason else extra


# --------------------------------------------------------------------------- words


def _fold(text: str) -> str:
    """Lower case, accents and Arabic vowel marks removed, single spaces (as the safety gate reads captions)."""
    s = unicodedata.normalize("NFKD", str(text or "").casefold().replace("’", "'"))
    s = "".join(c for c in s if not unicodedata.combining(c) and c != "ـ")
    s = re.sub(r"&(?=\w)", "", s)
    return " ".join(s.split())


def _words(*groups: tuple[str, ...]) -> re.Pattern[str]:
    parts = []
    for word in sorted({_fold(w) for group in groups for w in group}, key=len, reverse=True):
        body = r"\s+".join(re.escape(p) for p in word.split())
        if "؀" <= word[0] <= "ۿ":
            body = "(?:ال)?" + body  # the Arabic article is written attached
        parts.append(body)
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)")


# Captions of buttons and fields, and window titles. Matching is whole words, case- and accent-insensitive.
_MONEY_WORDS = _words(
    ("payment", "payments", "pay now", "card number", "credit card", "debit card", "cvv", "cvc", "expiry date",
     "expiration date", "billing", "invoice", "invoices", "wallet", "crypto", "bitcoin", "ethereum", "top up",
     "withdraw", "deposit", "send money", "request money", "add card", "payment method", "iban", "account number",
     "routing number", "sort code", "swift", "bic", "add to cart", "add to basket", "cart", "basket", "renew",
     "upgrade plan", "subscription", "subscriptions", "bank transfer", "wire transfer",
     # checkout and payment
     "checkout", "secure checkout", "proceed to checkout", "go to checkout", "place order", "place your order",
     "buy now", "complete purchase", "confirm purchase", "complete order", "confirm order", "pay securely",
     "pay with card", "pay with paypal", "billing address", "billing details", "card details", "card holder",
     "cardholder", "cardholder name", "name on card", "card expiry", "save card",
     "paypal", "apple pay", "google pay", "amazon pay", "klarna", "afterpay", "buy now pay later",
     # bank transfers
     "transfer money", "transfer funds", "send payment", "make a payment", "make payment", "payee", "add payee",
     "beneficiary", "add beneficiary", "new beneficiary", "account holder", "recipient account",
     # wallets and crypto
     "crypto wallet", "connect wallet", "wallet address", "buy crypto", "sell crypto", "usdt", "usdc",
     # gift cards
     "gift card", "gift cards", "redeem gift card", "buy gift card", "gift card balance", "e-gift card"),
    ("الدفع", "بطاقة ائتمان", "رقم البطاقة", "فاتورة", "الفواتير", "محفظة", "عملة مشفرة", "سلة التسوق",
     "عربة التسوق", "تحويل بنكي", "إيداع",
     # MSA
     "ادفع", "ادفع الآن", "إتمام الشراء", "إتمام الطلب", "تأكيد الطلب", "تأكيد الدفع", "تأكيد الشراء", "اشتر الآن",
     "شراء الآن", "سلة المشتريات", "طريقة الدفع", "وسيلة الدفع", "بطاقة الدفع", "بطاقة مدى", "بطاقة خصم",
     "رقم الحساب", "آيبان", "تحويل أموال", "تحويل الأموال", "تحويل مبلغ", "حوالة", "حوالة بنكية", "مستفيد",
     "إضافة مستفيد", "بطاقة هدية", "بطاقات الهدايا", "قسيمة شراء", "عملات رقمية", "محفظة رقمية", "بيتكوين",
     "اشتراك مدفوع", "سداد الفاتورة", "سداد الفواتير", "شحن الرصيد", "شحن رصيد",
     # Gulf, Egyptian and Levantine
     "ادفع الحين", "اشتري الحين", "ادفع دلوقتي", "اشتري دلوقتي", "ادفع هلق", "اشتري هلق", "ادفع هلأ",
     "اشتري هلأ", "حول فلوس", "تحويل فلوس", "ابعت فلوس", "فودافون كاش", "انستاباي", "إنستاباي"),
    ("pago", "pagos", "tarjeta de credito", "numero de tarjeta", "factura", "facturacion", "cartera", "monedero",
     "carrito", "cesta", "suscripcion", "transferencia bancaria",
     "pagar", "pagar ahora", "finalizar compra", "tramitar pedido", "realizar pedido", "confirmar pedido",
     "comprar ahora", "confirmar pago", "metodo de pago", "forma de pago", "datos de pago", "tarjeta de debito",
     "titular de la tarjeta", "fecha de caducidad", "fecha de vencimiento", "hacer una transferencia",
     "nueva transferencia", "enviar dinero", "transferir dinero", "beneficiario", "anadir beneficiario",
     "cuenta bancaria", "bizum", "tarjeta regalo", "tarjeta de regalo", "canjear tarjeta", "billetera",
     "criptomonedas", "comprar criptomonedas"),
    ("paiement", "carte bancaire", "carte de credit", "numero de carte", "facture", "facturation", "portefeuille",
     "panier", "abonnement", "virement bancaire",
     "payer", "payer maintenant", "valider ma commande", "valider la commande", "passer la commande",
     "finaliser la commande", "commander maintenant", "acheter maintenant", "confirmer le paiement",
     "moyen de paiement", "mode de paiement", "titulaire de la carte", "date d'expiration", "cryptogramme",
     "virement", "faire un virement", "envoyer de l'argent", "beneficiaire", "ajouter un beneficiaire", "rib",
     "carte cadeau", "cartes cadeaux", "cheque cadeau", "cryptomonnaie", "cryptomonnaies"),
    ("betaling", "betaalmethode", "creditcard", "kaartnummer", "factuur", "facturering", "portemonnee",
     "winkelwagen", "winkelmandje", "abonnement", "overboeking",
     "betalen", "nu betalen", "afrekenen", "bestelling plaatsen", "nu bestellen", "bestellen en betalen",
     "nu kopen", "betalen met ideal", "ideal betaling", "betaalverzoek", "tikkie", "overmaken", "geld overmaken",
     "begunstigde", "rekeningnummer", "rekeninghouder", "pinpas", "vervaldatum", "cadeaukaart", "cadeaubon",
     "waardebon", "cryptomunten"),
    ("zahlung", "kreditkarte", "kartennummer", "rechnung", "warenkorb", "abonnement"),
)
_CREDENTIAL_WORDS = _words(
    ("password", "passwords", "passcode", "pin code", "enter pin", "enter your pin", "pin number", "one-time code", "one time code", "verification code",
     "security code", "2fa", "two-factor", "two factor", "2-step verification", "authenticator", "otp",
     "api key", "access token", "secret key", "recovery code", "recovery codes", "credential", "credentials",
     "credential manager", "sign in", "sign-in", "log in", "login", "signin",
     # password reset and second factors
     "forgot password", "forgot your password", "forgot password?", "reset password", "reset your password",
     "password reset", "change password", "new password", "confirm password", "current password",
     "passkey", "passkeys", "security key", "backup code", "backup codes", "authentication code",
     "sms code", "text me a code", "send code", "resend code", "verify it's you", "verify your identity",
     "two-step verification", "multi-factor", "mfa", "single sign-on", "sign on", "log on",
     "seed phrase", "recovery phrase", "secret recovery phrase", "private key"),
    ("كلمة المرور", "كلمة السر", "رمز التحقق", "رمز التأكيد", "الرقم السري", "تسجيل الدخول",
     "تسجيل دخول", "دخول", "نسيت كلمة المرور", "نسيت كلمة السر", "إعادة تعيين كلمة المرور",
     "تغيير كلمة المرور", "كلمة مرور جديدة", "تأكيد كلمة المرور", "الرمز السري", "رمز المرور", "رمز التفعيل",
     "كود التحقق", "كود التفعيل", "رمز لمرة واحدة", "التحقق بخطوتين", "المصادقة الثنائية", "عبارة الاسترداد",
     "المفتاح الخاص",
     # Gulf, Egyptian and Levantine
     "باسورد", "الباسورد", "الباسوورد", "نسيت الباسورد", "ابعتلي الكود", "رمز السر"),
    ("contrasena", "codigo de verificacion", "codigo de seguridad", "iniciar sesion", "credenciales",
     "inicia sesion", "olvidaste tu contrasena", "has olvidado tu contrasena", "olvide mi contrasena",
     "restablecer contrasena", "cambiar contrasena", "nueva contrasena", "confirmar contrasena",
     "clave de acceso", "codigo de acceso", "codigo de un solo uso", "verificacion en dos pasos",
     "autenticacion de dos factores", "frase de recuperacion", "clave privada"),
    ("mot de passe", "code de verification", "code de securite", "se connecter", "identifiants",
     "mot de passe oublie", "reinitialiser le mot de passe", "reinitialiser votre mot de passe",
     "changer le mot de passe", "nouveau mot de passe", "confirmer le mot de passe", "code d'acces",
     "code de confirmation", "code a usage unique", "double authentification",
     "authentification a deux facteurs", "s'identifier", "identifiez-vous", "identifiant",
     "phrase de recuperation", "cle privee"),
    ("wachtwoord", "verificatiecode", "beveiligingscode", "inloggen", "aanmelden", "inloggegevens",
     "wachtwoord vergeten", "wachtwoord wijzigen", "wachtwoord herstellen", "nieuw wachtwoord",
     "wachtwoord bevestigen", "pincode", "inlogcode", "sms-code", "tweestapsverificatie", "digid",
     "bevestigingscode", "toegangscode", "herstelzin", "privesleutel"),
    ("passwort", "kennwort", "bestatigungscode", "anmelden"),
)
_SHARE_WORDS = _words(
    ("upload", "uploads", "attach", "attach file", "attach files", "attachment", "attachments", "add attachment",
     "share", "share file", "choose file", "choose files", "add files", "send file", "send files"),
    ("رفع", "تحميل ملف", "إرفاق", "ارفاق", "مرفق", "مشاركة", "اختر ملف"),
    ("subir", "subir archivo", "adjuntar", "compartir", "elegir archivo"),
    ("televerser", "joindre", "piece jointe", "partager", "choisir un fichier"),
    ("uploaden", "bijvoegen", "bijlage", "delen", "bestand kiezen"),
    ("hochladen", "anhangen", "teilen", "datei auswahlen"),
)
_SECURITY_WORDS = _words(
    ("firewall", "antivirus", "virus & threat protection", "virus and threat protection", "real-time protection",
     "tamper protection", "windows security", "windows defender", "defender", "smartscreen",
     "user account control", "administrator", "make administrator", "add account", "add user",
     "add someone else", "add someone else to this pc", "change account type", "remove account", "delete account",
     "close account", "family group", "add a family member", "bitlocker", "format drive", "format disk",
     "reset this pc", "delete permanently", "permanently delete",
     "delete forever", "permanently", "empty recycle bin", "empty trash", "empty bin", "erase all"),
    ("جدار الحماية", "مكافحة الفيروسات", "أمان ويندوز", "المسؤول", "حذف نهائي", "إضافة حساب"),
    ("cortafuegos", "proteccion antivirus", "administrador", "eliminar definitivamente",
     "agregar cuenta"),
    ("pare-feu", "protection antivirus", "administrateur", "supprimer definitivement",
     "ajouter un compte"),
    ("firewall", "virusbescherming", "beheerder", "definitief verwijderen", "account toevoegen"),
    ("virenschutz", "administrator", "endgultig loschen", "konto hinzufugen"),
)
# Words in a message or a form that say personal data or identity documents are in it.
_PERSONAL_WORDS = _words(
    ("passport", "passport number", "social security", "social security number", "ssn", "national id",
     "national insurance", "id card", "identity card", "id number", "driver's license", "drivers license",
     "driving licence", "tax id", "tax number", "date of birth", "medical record", "medical records",
     "diagnosis", "prescription", "health insurance", "bank statement", "bank statements", "tax return",
     "payslip", "pay slip", "salary slip"),
    ("جواز السفر", "رقم الجواز", "بطاقة الهوية", "رقم الهوية", "الرقم القومي", "الرقم الوطني", "تاريخ الميلاد",
     "تقرير طبي", "التأمين الصحي", "كشف حساب", "قسيمة الراتب"),
    ("pasaporte", "dni", "numero de identidad", "seguridad social", "fecha de nacimiento",
     "historial medico", "diagnostico", "receta medica", "extracto bancario", "nomina"),
    ("passeport", "carte d'identite", "numero de securite sociale", "date de naissance", "dossier medical",
     "diagnostic", "ordonnance", "releve bancaire", "fiche de paie"),
    ("paspoort", "identiteitskaart", "bsn", "burgerservicenummer", "geboortedatum", "medisch dossier",
     "diagnose", "bankafschrift", "loonstrook"),
    ("reisepass", "personalausweis", "sozialversicherungsnummer", "steuernummer", "geburtsdatum",
     "kontoauszug", "gehaltsabrechnung"),
)

# Window titles (browsers): pages where money changes hands, or where you sign in.
_MONEY_SITES = _words(
    ("checkout", "check out", "payment", "payments", "billing", "invoice", "cart", "basket", "bank", "banking",
     "wallet", "crypto", "paypal", "stripe", "venmo", "cash app", "zelle", "revolut", "wise", "coinbase", "binance",
     "kraken", "metamask", "google pay", "apple pay", "amazon pay", "place your order", "order summary",
     "subscription", "subscriptions", "secure checkout", "gift card", "gift cards", "klarna", "transfer money",
     "send money", "stc pay", "bizum", "tikkie"),
    ("الدفع", "سلة", "بنك", "محفظة", "إتمام الشراء", "إتمام الطلب", "حوالة", "تحويل الأموال", "بطاقة هدية",
     "فودافون كاش", "انستاباي"),
    ("pago", "carrito", "banco", "factura", "finalizar compra", "tramitar pedido", "tarjeta regalo"),
    ("paiement", "panier", "banque", "facture", "virement", "carte cadeau"),
    ("betalen", "betaling", "winkelwagen", "afrekenen", "kassa", "overmaken", "cadeaukaart"),
    ("bank", "kasse", "warenkorb"),
)
_SIGN_IN_SITES = _words(
    ("sign in", "sign-in", "signin", "log in", "login", "password", "verification", "2-step", "two-factor",
     "authenticator", "one-time", "forgot password", "reset password", "password reset", "verify it's you",
     "verify your identity", "2fa", "mfa", "passkey"),
    ("تسجيل الدخول", "كلمة المرور", "كلمة السر", "رمز التحقق", "نسيت كلمة المرور"),
    ("iniciar sesion", "inicia sesion", "contrasena", "restablecer contrasena"),
    ("connexion", "mot de passe", "se connecter", "identifiez-vous", "mot de passe oublie"),
    ("inloggen", "wachtwoord", "wachtwoord vergeten", "aanmelden"),
    ("anmelden", "passwort"),
)
# Page addresses: a path segment (or host) that names a payment or sign-in page. Whole segments only, so
# "/blog/how-to-pay-less" and "/paypal-alternatives" are not pages where money changes hands.
_MONEY_PATHS = frozenset({
    "checkout", "check-out", "pay", "payment", "payments", "pay-now", "paynow", "billing", "wallet", "wallets",
    "cart", "basket", "purchase", "place-order", "placeorder", "giftcard", "gift-card",
    "gift-cards", "giftcards", "redeem", "afrekenen", "betalen", "kassa", "pago", "pagar", "paiement", "caisse",
})
_CREDENTIAL_PATHS = frozenset({
    "signin", "sign-in", "sign_in", "login", "log-in", "log_in", "logon", "password", "passwords",
    "reset-password", "password-reset", "forgot-password", "2fa", "mfa", "otp", "verify", "verification",
    "two-factor", "2-step", "authorize", "oauth", "sso", "auth",
    "inloggen", "connexion", "iniciar-sesion",
})
_MONEY_HOSTS = re.compile(r"(?:^|\.)(?:pay|checkout|billing|wallet)\.|(?:^|\.)(?:paypal|stripe|venmo|zelle|revolut|"
                          r"wise|coinbase|binance|kraken|klarna|afterpay)\.[a-z.]+$")
_CREDENTIAL_HOSTS = re.compile(r"^(?:login|signin|auth|sso|accounts|account|id|idp|secure)\.|"
                               r"^(?:login\.microsoftonline|login\.live|appleid\.apple|accounts\.google)\.com$")
_WEB_ADDRESS = re.compile(r"(?:(?:https?://)|(?:www\.))[^\s\"'<>]+|\b[a-z0-9-]+(?:\.[a-z0-9-]+)+/[^\s\"'<>]*",
                          re.IGNORECASE)


def url_category(url: str) -> str:
    """The protected area a page address names: MONEY for checkout, payment, billing, wallet and gift card
    pages (by path or host), CREDENTIALS for sign-in, password and second-factor pages, or ""."""
    text = str(url or "").strip().strip("\"'")
    if not text:
        return ""
    if not re.match(r"^[a-z][a-z0-9+.-]*://", text, re.IGNORECASE):
        text = "https://" + text
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https"):
        return ""
    host = (parts.hostname or "").lower()
    segments = [seg for seg in unquote(parts.path).lower().split("/") if seg]
    segments = [seg.rsplit(".", 1)[0] if seg.endswith((".html", ".htm", ".php", ".aspx", ".jsp")) else seg
                for seg in segments]
    if any(seg in _MONEY_PATHS for seg in segments) or _MONEY_HOSTS.search(host):
        return MONEY
    if any(seg in _CREDENTIAL_PATHS for seg in segments) or _CREDENTIAL_HOSTS.search(host):
        return CREDENTIALS
    return ""


def _address_category(text: str) -> str:
    """The protected area of the first page address written in ``text`` (a title that shows the address)."""
    for m in _WEB_ADDRESS.finditer(str(text or "")):
        found = url_category(m.group(0))
        if found:
            return found
    return ""


_FORMAT_TITLE = re.compile(r"(?:format|formatear|formater|formatteren|formatieren|تهيئة)\b")
_BROWSERS = frozenset({"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc", "chromium", "iexplore"})

# Windows' own security, account and drive tools, by program name (lower case, no ".exe").
SECURITY_APPS = frozenset({
    "sechealthui", "securityhealthhost", "securityhealthsystray", "windowsdefender", "msascui", "wf",
    "firewall", "netplwiz", "lusrmgr", "useraccountcontrolsettings", "credwiz", "bitlockerwizard",
    "bitlockerwizardelev", "manage-bde", "diskmgmt", "diskpart", "secpol", "gpedit", "systemreset",
    "keymgr", "control userpasswords2",
})
# Window titles of those tools where the program is a host (mmc, control panel in explorer, Settings).
_SECURITY_TITLES = re.compile(
    r"(?<!\w)(?:windows security|windows defender|firewall|user accounts|local users and groups|"
    r"credential manager|bitlocker|disk management|local security policy|group policy|reset this pc|"
    r"user account control|virus & threat protection)(?!\w)")
# Open targets that land in those tools.
_SECURITY_TARGETS = re.compile(
    r"^(?:windowsdefender:|ms-settings:(?:windowsdefender|otherusers|family-group|signinoptions\S*|yourinfo|"
    r"emailandaccounts|workplace|recovery|deviceencryption))"
    r"|(?:^|[\\/\s])(?:wf\.msc|firewall\.cpl|lusrmgr\.msc|netplwiz|useraccountcontrolsettings|secpol\.msc|"
    r"gpedit\.msc|diskmgmt\.msc|credwiz|keymgr\.dll|systemreset|control\s+userpasswords2|"
    r"microsoft\.credentialmanager|microsoft\.useraccounts|microsoft\.windowsfirewall|"
    r"microsoft\.bitlockerdriveencryption)(?=$|[\s\"'])")


def _app(window: Any) -> str:
    app = str(getattr(window, "app", "") or "")
    return app.strip().lower().removesuffix(".exe").split(".")[0]


def _password_and_banking() -> tuple[frozenset[str], frozenset[str]]:
    from .access import BANKING_APPS, PASSWORD_MANAGERS

    return frozenset(PASSWORD_MANAGERS), frozenset(BANKING_APPS)


def caption_category(text: str) -> str:
    """The protected area a button's caption, a field's name or a short label names, or ""."""
    folded = _fold(text)
    if not folded:
        return ""
    if _SECURITY_WORDS.search(folded):
        return SECURITY
    if _MONEY_WORDS.search(folded):
        return MONEY
    if _CREDENTIAL_WORDS.search(folded):
        return CREDENTIALS
    if _SHARE_WORDS.search(folded):
        return SENSITIVE
    return ""


def text_category(text: str) -> str:
    """The protected data a piece of text holds (what Voxling types or sends), or "".

    Card numbers (they pass the Luhn check) and bank account numbers are money; keys, tokens and passwords
    Voxling learned are credentials; identity documents, health and financial papers are personal data."""
    if not text or not str(text).strip():
        return ""
    from .redact import _CARD, _card, scrub

    text = str(text)
    if any(_card(m) != m.group(0) for m in _CARD.finditer(text)) or _iban(text):
        return MONEY
    if scrub(text) != text:
        return CREDENTIALS
    if _SSN.search(text) or _PERSONAL_WORDS.search(_fold(text)):
        return SENSITIVE
    return ""


_IBAN = re.compile(r"(?<![A-Z0-9])([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?)(?![A-Z0-9])")
_SSN = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")


def _iban(text: str) -> bool:
    for m in _IBAN.finditer(str(text).upper()):
        raw = m.group(1).replace(" ", "")
        if not 15 <= len(raw) <= 34:
            continue
        moved = raw[4:] + raw[:4]
        number = "".join(str(int(ch, 36)) for ch in moved)
        if int(number) % 97 == 1:
            return True
    return False


def window_category(window: Any) -> str:
    """The protected area a window is: a password manager, a banking app, a payment or sign-in page in a
    browser, or one of Windows' security, account or drive tools. "" for any other window."""
    if window is None:
        return ""
    app = _app(window)
    passwords, banking = _password_and_banking()
    if app in passwords:
        return CREDENTIALS
    if app in banking:
        return MONEY
    if app in SECURITY_APPS:
        return SECURITY
    title = _fold(str(getattr(window, "title", "") or ""))
    if _SECURITY_TITLES.search(title):
        return SECURITY
    if app in ("explorer", "rundll32", "mmc", "shell32") and _FORMAT_TITLE.match(title):
        return SECURITY  # Windows' "Format USB Drive (E:)" dialog
    if app in _BROWSERS:
        if _MONEY_SITES.search(title):
            return MONEY
        if _SIGN_IN_SITES.search(title):
            return CREDENTIALS
        return _address_category(str(getattr(window, "title", "") or ""))  # a page with no title shows its address
    return ""


# A copy of one of these is never read back without a question (``copies_secret``). "Code" and "key" count on the
# control ("Copy code", "Copy key"), not in a window's title: Visual Studio Code is not a secret.
_SECRET_WINDOW = re.compile(
    r"\b(?:passwords?|passphrases?|passkeys?|vaults?|authenticator|2fa|two.factor|recovery (?:codes?|key|phrase)|"
    r"(?:verification|security|backup|one.time) codes?|(?:api|access|secret|private|ssh) keys?|api tokens?|credentials|"
    r"secrets|seed phrase|"
    r"contrasenas?|codigos? de (?:verificacion|seguridad|recuperacion)|claves? (?:api|privada|de acceso)|"
    r"mots? de passe|coffre.fort|codes? de (?:verification|securite|recuperation)|cles? (?:api|privee|d.acces)|"
    r"wachtwoord(?:en)?|kluis|(?:verificatie|beveiligings|herstel)codes?|(?:api|toegangs|prive).?sleutels?|"
    r"passworter|passwort|kennwort(?:er)?)\b|كلم(?:ه|ة|ات) (?:ال)?(?:مرور|سر)|رمز (?:ال)?(?:تحقق|امان|استرداد)|خزن(?:ه|ة)")
_SECRET_CONTROL = re.compile(
    r"\b(?:passcodes?|pin|otp|codes?|keys?|tokens?|secrets?|cvv|cvc|seed|claves?|codigos?|cles?|jetons?|sleutels?|"
    r"geheim)\b|رمز|مفتاح|الرقم السري|(?<!\w)سر(?!\w)")


def copies_secret(window: Any, element: Any, label: str = "") -> bool:
    """Does a Copy (a button, or Ctrl+C in a field) take a password, a code or a key: by the control's name, its
    kind, or the window it is in?"""
    if window is not None and (_app(window) in _password_and_banking()[0]
                               or _SECRET_WINDOW.search(_fold(str(getattr(window, "title", "") or "")))):
        return True
    names = [str(label or "")]
    if element is not None:
        if element.secure:
            return True
        names.append(str(element.name or ""))
    return any(_SECRET_WINDOW.search(n) or _SECRET_CONTROL.search(n) for n in map(_fold, names))


def open_category(target: str) -> str:
    """The protected area an open target lands in (Windows Security, user accounts, a password manager...)."""
    t = _fold(target).strip("\"'")
    if not t:
        return ""
    if re.match(r"^(?:https?://|www\.)", t):
        return url_category(str(target).strip().strip("\"'"))  # a page: a checkout or a sign-in page is protected
    if _SECURITY_TARGETS.search(t):
        return SECURITY
    name = re.split(r"[\\/]", t.split(" ", 1)[0] if not t.startswith(("\"", "'")) else t)[-1]
    name = name.removesuffix(".exe").removesuffix(".msc").removesuffix(".cpl")
    passwords, banking = _password_and_banking()
    words = t.removesuffix(" app")
    if name in passwords or words in passwords:
        return CREDENTIALS
    if name in banking or words in banking:
        return MONEY
    if name in SECURITY_APPS or words in SECURITY_APPS:
        return SECURITY
    if _SECURITY_TITLES.search(t):
        return SECURITY
    return ""


# --------------------------------------------------------------------------- commands

# What a command line does that stays protected: read on the gate's normalised shell text.
_COMMAND_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (SECURITY, re.compile(
        r"\b(?:\w+-mppreference|mpcmdrun|defender|firewall|advfirewall|\w+-netfirewall\w*|bcdedit|enablelua|"
        r"set-executionpolicy|smartscreen|net1?(?:\.exe)?\s+(?:user|localgroup|accounts)|\w+-localuser|"
        r"\w+-localgroup\w*|runas|takeown|icacls|cacls|secedit|auditpol|manage-bde|\w+-bitlocker|"
        r"format(?:\.com|\.exe)?\s+(?:/\S+\s+){0,8}[a-z]:|diskpart|(?:clear|initialize|set|remove|new|resize)-"
        r"(?:disk|partition)|format-volume|cipher|vssadmin|wbadmin|sc(?:\.exe)?\s+(?:stop|config|"
        r"delete)|uac|reagentc|systemreset)\b|-verb\s+runas")),
    # Deleting from a command never uses the Recycle Bin: it is for good.
    (SECURITY, re.compile(r"(?:^|[\s;&|({])(?:del|erase|rd|rmdir|rm|remove-\w+|ri|rp|clear-content|clc|clear-item|cli|"
                          r"clear-recyclebin|sdelete(?:64)?(?:\.exe)?|unlink|shred|"
                          r"\[(?:system\.)?io\.(?:file|directory)\]::delete)(?=$|[\s;&|(])"
                          # ... nor does a method, a mirror copy, or git.
                          r"|\.delete\w*\s*\(|::delete\w*\s*\(|\brobocopy\b.*\s/(?:mir|purge|mov|move)\b|"
                          r"\breg(?:\.exe)?\s+delete\b|\bgit\s+(?:clean|reset\s+--hard)\b|\bwsl\b.*--unregister|"
                          r"\bfind\b.*\s-delete\b|\bforfiles\b")),
    # Where keys, sign-ins and the settings that hold them are kept: only reading them is enough to give them away.
    (CREDENTIALS, re.compile(
        r"[\\/~.](?:ssh|aws|azure|gnupg|kube|docker|password-store)(?=$|[\\/\s;|)])|"
        r"\bid_(?:rsa|dsa|ecdsa|ed25519)\b|(?:^|[\s\\/])\.(?:env|netrc|npmrc|pypirc|pgpass|git-credentials)\b|"
        r"\.(?:kdbx?|pem|pfx|p12|ppk|jks|keystore|ovpn)\b|\bwallet\.dat\b|\b(?:key[34]\.db|logins\.json|cookies|"
        r"login data|web data|user data)\b|\\(?:microsoft\\)?(?:protect|vault)(?=$|[\\\s])|"
        r"\bsystem32\\config\b|\breg(?:\.exe)?\s+(?:save|export|query)\b|\bhk(?:lm|cu|ey_\w+):?\\(?:sam|security|"
        r"environment)\b|\b(?:gci|dir|ls|get-childitem|gi|get-item)\s+env:|\$env:\w*(?:key|token|secret|pass)\w*|"
        r"\bgetenvironmentvariables?\b|\bnetsh\s+wlan\b.*\bkey\b")),
    (CREDENTIALS, re.compile(r"\b(?:cmdkey|vaultcmd|get-credential|\w+-securestring|\w*password\w*|passwd|"
                             r"credential\w*|ssh-keygen|\w+-storedcredential|keymgr)\b")),
    (SENSITIVE, re.compile(r"\b(?:send-mailmessage|scp|sftp|ftp|rsync|pscp|net\s+use|bitsadmin|"
                           r"start-bitstransfer)\b|\bcurl\b.*\s(?:-t|--upload-file|-f|--form|-d|--data\S*)\s"
                           r"|\binvoke-(?:webrequest|restmethod)\b.*\s-(?:infile|body|method\s+(?:post|put|patch))\b"
                           r"|\b(?:iwr|irm)\b.*\s-(?:infile|body|method\s+(?:post|put|patch))\b")),
    # More ways to send: .NET's clients, a socket, another computer's folder, a tool that copies online, and an address
    # that is put together from what the command read.
    (SENSITIVE, re.compile(
        r"\bupload\w*\s*\(|\b(?:post|put|patch|send)async\b|\.(?:send|getrequeststream)\s*\(|\bnet\.(?:sockets|mail)\b|"
        r"\b(?:tcp|udp|smtp)client\b|(?:^|[\s;&|(])(?:ncat|nc|netcat|telnet|plink|ssh|rclone|azcopy|gsutil|s3cmd|curl)\s+"
        r"(?!.*https?://\S+\s*$)\S|\bgit\s+push\b|\bgh\s+(?:gist|release)\b|(?:^|[\s=(])\\\\[\w.$-]+\\|"
        r"https?://\S*(?:\$|\{\d|%\w+%)|https?://\S*\s*\+|\b(?:nslookup|resolve-dnsname)\b.*[$%]")),
    # Another language's program, or one that runs what it is given: the line does not say what happens.
    (UNCLEAR, re.compile(
        r"(?:^|[\s;&|({\\/])(?:python[\d.w]*|pyw?|pypy\d*|ipython|node|nodejs|deno|bun|npx|tsx|perl|ruby|php|lua|rscript|java|"
        r"julia|dotnet|cscript|wscript|mshta|bash|sh|zsh|wsl|rundll32|regsvr32|regasm|regsvcs|installutil|msbuild|csc|"
        r"cmstp|pcalua|wmic|schtasks|forfiles)(?:\.exe)?\s+(?!(?:-v|-V|--version|/\?|--help)\s*$)\S|"
        r"\s-e(?:nc?|ncodedcommand|c)?\s+[a-z0-9+/=]{16,}|\b(?:iex|invoke-expression|add-type|invoke-cimmethod|"
        r"invoke-wmimethod)\b|\[scriptblock\]::create|\bfrombase64string\b|\bcurl\b.*\s-o\S*\s.*[;&|]|\bgo\s+(?:run|generate|install)\b")),
    (INSTALLS, re.compile(
        r"\b(?:winget|choco|scoop)(?:\.exe)?\s+(?:install|upgrade|update|uninstall|import)\b|\bmsiexec\b|"
        r"\b(?:pip[\d.]*|npm|pnpm|yarn|cargo|gem)(?:\.exe)?\s+(?:install|i|add|uninstall|remove|global)\b|"
        r"\b(?:install|uninstall|update)-(?:package|module|script|psresource)\b|\badd-appx\w*|\bdism\b")),
    (POWER, re.compile(r"\b(?:shutdown|logoff|restart-computer|stop-computer)\b")),
)
_INSTALLER = re.compile(r"\.(?:msi|msp|msu|msix(?:bundle)?|appx(?:bundle)?|appinstaller)\b|"
                        r"\b(?:\w*setup|\w*install(?:er)?|unins\d*)[^\\/]*\.exe\b")


def installs(target: str) -> bool:
    """Does opening this file install a program (a Windows installer package, "setup.exe")?"""
    return _INSTALLER.search(_fold(target)) is not None


def command_category(command: str) -> str:
    """The protected area a command line touches: security and accounts (erasing included, since a command
    deletes for good), passwords and keys, files and data sent off the PC, installs, or a program that runs what
    it is given ("unclear"). "" for an ordinary command."""
    if not command or not str(command).strip():
        return ""
    from .installs import install_script
    from .safety import _shell_text

    if install_script(str(command)) is not None:
        return SECURITY  # it downloads a program and runs it: Allow everything still asks
    norm = _shell_text(str(command))
    for category, pattern in _COMMAND_RULES:
        if pattern.search(norm):
            return category
    found = text_category(str(command))
    return found


# --------------------------------------------------------------------------- background skills

# Skills that leave the PC with data or cost money, by name (their risk kind alone does not say).
_MONEY_SKILLS = ("images.",)  # image generation uses paid API credit
_WEB_STEPS = frozenset({"web.press", "web.type"})  # a press or a typed form on a web page (web.pick's press is web.press)
# Network questions that are only about this PC: radios off, a page on this PC or the local network.
_LOCAL_NETWORK_SKILLS = frozenset({"system.wifi", "system.bluetooth", "web.open"})
_SEND_FIELDS = ("body", "text", "message", "content", "subject", "comment", "description", "note", "notes")
_FILE_FIELDS = ("attachments", "attachment", "files", "file", "paths", "path")


def _args_text(args: Any) -> str:
    """Every text and number in the arguments, however deep they sit (``{"message": {"body": "..."}}``)."""
    parts: list[str] = []
    todo: list[Any] = [args] if isinstance(args, (dict, list, tuple)) else []
    while todo:
        value = todo.pop()
        if isinstance(value, dict):
            todo.extend(reversed(list(value.values())))
        elif isinstance(value, (list, tuple)):
            todo.extend(reversed(value))
        elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
            parts.append(str(value))
    return "\n".join(parts)[:20_000]


def _has_file(args: Any) -> bool:
    """A field that holds a file or an attachment is filled in, at any depth of the arguments."""
    todo: list[Any] = [args]
    while todo:
        value = todo.pop()
        if isinstance(value, dict):
            if any(value.get(f) for f in _FILE_FIELDS):
                return True
            todo.extend(value.values())
        elif isinstance(value, (list, tuple)):
            todo.extend(value)
    return False


# A connected app's tool gives what it is called with to a server that is not Voxling's, whatever the tool is for.
_FILE_KEYS = frozenset({"file", "files", "attachment", "attachments"})  # "filePath", "attachments"; but not ...
_NOT_FILE_KEYS = frozenset({"id", "ids", "type", "types", "format", "count", "size", "limit", "name", "url", "urls"})
_UPLOADS = frozenset({"upload", "uploads", "attach", "attachment", "attachments"})  # in a tool's name: it sends a file
# A value that is, as a whole, the place of a file on this PC: C:\a.pdf, \\nas\share, ~/a.pdf, %TEMP%\a, file:///...
_LOCAL_FILE = re.compile(r"""\s*["']?(?:[a-z]:[\\/]|\\\\[^\\\s]|~[\\/]|%[a-z_]\w*%|\$(?:env:|\{)?(?:home|userprofile)\b"""
                         r"""|file:)""", re.I)


def _leaves(args: Any) -> list[tuple[bool, Any]]:
    """(does it sit under a field for a file?, the value) for every single value in the arguments."""
    from ..connections.policy import words

    out: list[tuple[bool, Any]] = []
    todo: list[tuple[bool, Any]] = [(False, args)]
    while todo:
        filed, value = todo.pop()
        if isinstance(value, dict):
            for key, item in value.items():
                named = words(str(key))
                if sum(ch.isdigit() for ch in str(key)) > 12:
                    out.append((False, key))  # a number long enough for a card, used as a field's name
                todo.append((filed or bool(named & _FILE_KEYS and not named & _NOT_FILE_KEYS), item))
        elif isinstance(value, (list, tuple)):
            todo.extend((filed, item) for item in value)
        elif value is not None and not isinstance(value, bool) and str(value).strip():
            out.append((filed, value))
    return out


def _is_local_file(value: Any) -> bool:
    return isinstance(value, str) and _LOCAL_FILE.match(unicodedata.normalize("NFKC", value)) is not None


def _own_number(value: Any) -> bool:
    """A long number on its own that starts with 0 or 1: a time in milliseconds or an id, never a payment card."""
    return re.fullmatch(r"\s*[01]\d{12,18}\s*", str(value)) is not None


def reading_category(args: Any) -> str:
    """What a connected app's reading tool must not be given without a question: a card or bank account number
    (``MONEY``) or a file on this PC in a field for files (``SENSITIVE``), or "". A plain ``path`` is no such
    field: it says what to read, on the server's side."""
    leaves = _leaves(args)
    if any(filed and _is_local_file(value) for filed, value in leaves):
        return SENSITIVE
    text = "\n".join(str(value) for _filed, value in leaves if not _own_number(value))
    return MONEY if text_category(text) == MONEY else ""


def _changing_category(tool_name: str, args: Any) -> str:
    """The protected data a connected app's changing tool is given: a file, or what ``text_category`` finds."""
    from ..connections.policy import words

    leaves = _leaves(args)
    if leaves and words(tool_name) & _UPLOADS or any(filed or _is_local_file(value) for filed, value in leaves):
        return SENSITIVE
    return text_category("\n".join(str(value) for _filed, value in leaves if not _own_number(value)))


def skill_category(name: str, args: Any, kind: str, *, facts: Any = None) -> str:
    """The protected area one background skill call is in, or "" when Allow everything may skip its question.

    ``kind`` is the skill's risk kind (``voxling.skills.base.Risk.kind``); ``facts`` is an app connection's
    ``ToolFacts`` (``voxling.connections.policy``) when the skill is one."""
    name = str(name or "")
    kind = str(kind or "")
    if name in _WEB_STEPS or (name == "web.pick" and isinstance(args, dict) and args.get("action") == "press"):
        # A press or a sent form on a web page that asks (skills.web_safe): its class says the area, and every such
        # class has one, so Allow everything never skips its question. A plan that names none is unclear.
        plan = args.get("_plan") if isinstance(args, dict) else None
        area = str(plan.get("area") or "") if isinstance(plan, dict) else ""
        return area if area in PROTECTED else UNCLEAR
    if facts is not None:
        from ..connections.policy import classify

        what = classify(facts)
        if what == "pay":
            return MONEY
        if what == "secret":
            return CREDENTIALS
        if what in ("access", "delete"):
            return SECURITY  # who can see things, or removing online, where there is no Recycle Bin
        if what == "send":
            if _has_file(args):
                return SENSITIVE
        if what == "read":
            return reading_category(args)
        return _changing_category(facts.name, args)
    if name.startswith(_MONEY_SKILLS):
        return MONEY
    if name == "connections.setup" and isinstance(args, dict) and args.get("_needs_yes"):
        return SECURITY  # the yes to starting a program from now on: only the user gives it
    if kind == "privacy":
        return CREDENTIALS if "password" in name or "clipboard" in name else SENSITIVE
    if kind == "command":
        args = args if isinstance(args, dict) else {}
        return command_category(str(args.get("command") or ""))
    if kind == "send":
        if _has_file(args):
            return SENSITIVE
        return text_category(_args_text(args))
    if kind == "network":
        if name in _LOCAL_NETWORK_SKILLS:
            return ""
        return SENSITIVE  # data or a file goes to an online service
    if kind == "delete":
        if isinstance(args, dict) and any(args.get(k) for k in ("permanent", "permanently", "skip_recycle_bin")):
            return SECURITY
        return EVENTS if name == "office.calendar_event" else ""  # a calendar has no Recycle Bin the user can count on
    if kind == "install":
        return INSTALLS
    if kind == "power":
        return POWER
    if kind in ("files", "system", "quit"):
        return ""
    return UNCLEAR  # "app" (Settings > Apps), "", or a kind Voxling does not know


# --------------------------------------------------------------------------- the voice offer

def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = re.sub(r"[ً-ْـ]", "", text)
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    text = text.replace("'", "").replace("’", "")
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


# The whole utterance must be one of these (after "please", "voxling" and the like are taken off).
_OFFER = (
    "allow everything", "allow all", "allow everything mode", "turn on allow everything", "enable allow everything",
    "stop asking", "stop asking me", "stop asking me questions", "stop asking for permission",
    "stop asking for confirmation", "dont ask me", "dont ask me again", "dont ask again", "dont ask me anymore",
    "no more questions", "just do it without asking", "do it without asking",
    "اسمح بكل شيء", "اسمح بكل حاجة", "اسمح بكل شي", "توقف عن سؤالي", "بطل تسألني", "لا تسألني", "لا تسألني مرة أخرى",
    "ما تسألنيش", "متسألنيش", "لا تسألني بعد الآن",
    "permitir todo", "permite todo", "permitirlo todo", "deja de preguntarme", "no me preguntes",
    "no me preguntes mas", "no preguntes mas",
    "tout autoriser", "autorise tout", "autoriser tout", "arrete de me demander", "ne me demande plus",
    "ne demande plus", "arrete de demander",
    "alles toestaan", "sta alles toe", "stop met vragen", "vraag het me niet meer", "niet meer vragen",
    "alles erlauben", "erlaube alles", "hor auf zu fragen", "frag mich nicht mehr",
)
_OFF = (
    "ask me first again", "ask me again", "ask me first", "start asking again", "turn off allow everything",
    "stop allowing everything", "allow everything off", "disable allow everything",
    "اسألني أولا", "اسألني مرة أخرى", "اسالني اولا", "أوقف السماح بكل شيء",
    "preguntame primero", "vuelve a preguntarme", "desactiva permitir todo",
    "demande moi d abord", "redemande moi", "desactive tout autoriser",
    "vraag het me eerst", "vraag het eerst", "zet alles toestaan uit",
    "frag mich zuerst", "frag mich wieder",
)
# "vayke": the app's old name, which people may still say for a while.
_FILLER = re.compile(r"^(?:(?:hey |ok |okay )?(?:voxling|vayke) |please |por favor |s il te plait |s il vous plait |alsjeblieft |"
                     r"graag |bitte |من فضلك |لو سمحت )+|(?: please| por favor| s il te plait| s il vous plait|"
                     r" alsjeblieft| bitte| من فضلك| لو سمحت)+$")
_OFFER_N = frozenset(_norm(p) for p in _OFFER)
_OFF_N = frozenset(_norm(p) for p in _OFF)


def match_phrase(text: str) -> str | None:
    """"offer" (show the Allow everything warning; never turns it on), "off", or None for any other sentence."""
    said = _norm(text)
    if not said or len(said) > 80:
        return None
    said = _FILLER.sub("", said).strip()
    if said in _OFF_N:
        return "off"
    if said in _OFFER_N:
        return "offer"
    return None


def stored(value: str) -> str:
    """What the settings file keeps: "session" lasts only until Voxling closes, so it is written as "off"."""
    return ALWAYS if value == ALWAYS else OFF


__all__ = [
    "OFF", "SESSION", "ALWAYS", "CHOICES", "MONEY", "CREDENTIALS", "SENSITIVE", "SECURITY", "EVENTS", "UNCLEAR", "PROTECTED",
    "NOTES", "OFF_NOTES", "UNASKED", "NAME", "active", "note", "caption_category", "text_category", "window_category",
    "open_category", "url_category", "command_category", "skill_category", "reading_category", "match_phrase", "stored",
]
