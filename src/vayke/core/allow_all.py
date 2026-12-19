"""Allow everything (expert): Vayke stops asking before ordinary risky actions, never before protected ones.

The switch is ``Settings.allow_all``: "off", "session" (only until Vayke closes: the settings file never keeps
it) or "always". Only the warning dialog turns it on (``vayke.ui.allow_all_dialog``, from Settings > Safety or
the tray menu), after a tick box and a short wait. Saying "allow everything" or "stop asking me" only *offers*
it (``match_phrase``): the dialog opens, and the user still has to confirm there. Settings, the tray menu and
"ask me first again" turn it off.

What it skips, while it is on (``SafetyGate.check`` and ``SkillRunner``): the confirmations of ordinary risky
actions (mouse and keyboard use, clicks and typing, commands, the Run dialog and shells, deletes that go to the
Recycle Bin, closing apps, system settings, ordinary messages and emails, Office edits) and the "may Vayke use
your mouse?" question. Each step done that way is marked "Done without asking (Allow everything)" in its
receipt and in History.

What still asks (``PROTECTED``), whatever else is on. "Ask before risky actions" off (``Settings.confirmations``)
uses the same areas: it skips ordinary questions only, and these still ask (``OFF_NOTES`` says why):

* ``money``: paying, ordering, checkout and payment pages, card and bank numbers, wallets and crypto,
  subscriptions, billing and invoices, banking apps;
* ``credentials``: passwords, PINs, one-time codes, keys and tokens, password managers, sign-in pages, network
  shares (opening one sends your Windows sign-in);
* ``sensitive``: personal data or files leaving the PC (ID, passport, health and financial details in a
  message or a form, uploads and attachments, sharing, data sent to an online service);
* ``security``: Windows Security, antivirus and the firewall, user accounts and administrator rights, erasing
  for good (beyond the Recycle Bin), formatting and encrypting drives;
* ``unclear``: anything Vayke cannot place; it asks.

What always stands: every refusal of the gate, Settings > Apps (Blocked, Hidden and Ask first), sharing one
window, Practice, spending limits, windows running as administrator, Esc twice and the user's own mouse or
keyboard taking over. Pure Python, no Qt.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from .text import N_, join

OFF, SESSION, ALWAYS = "off", "session", "always"
CHOICES: tuple[str, ...] = (OFF, SESSION, ALWAYS)

MONEY, CREDENTIALS, SENSITIVE, SECURITY, UNCLEAR = "money", "credentials", "sensitive", "security", "unclear"
PROTECTED: tuple[str, ...] = (MONEY, CREDENTIALS, SENSITIVE, SECURITY, UNCLEAR)

# Added to the reason of a question Allow everything did not skip.
NOTES: dict[str, str] = {
    MONEY: N_("Even with Allow everything on, Vayke asks before anything to do with money."),  # tr: said under a question Vayke still asks; "Allow everything" is the name of a setting
    CREDENTIALS: N_("Even with Allow everything on, Vayke asks before anything to do with passwords, codes or "
                    "keys."),  # tr: said under a question Vayke still asks; "Allow everything" is the name of a setting
    SENSITIVE: N_("Even with Allow everything on, Vayke asks before personal data or files leave this PC."),  # tr: said under a question Vayke still asks; "Allow everything" is the name of a setting
    SECURITY: N_("Even with Allow everything on, Vayke asks before changes to security, accounts or drives."),  # tr: said under a question Vayke still asks; "Allow everything" is the name of a setting
    UNCLEAR: N_("Even with Allow everything on, Vayke asks when it cannot tell how risky a step is."),  # tr: said under a question Vayke still asks; "Allow everything" is the name of a setting
}
# The same notes when "Ask before risky actions" is off (``Settings.confirmations``): that switch skips only
# ordinary questions, never the protected ones.
OFF_NOTES: dict[str, str] = {
    MONEY: N_("Even with \"Ask before risky actions\" off, Vayke asks before anything to do with money."),  # tr: said under a question Vayke still asks; "Ask before risky actions" is the name of a setting
    CREDENTIALS: N_("Even with \"Ask before risky actions\" off, Vayke asks before anything to do with passwords, "
                    "codes or keys."),  # tr: said under a question Vayke still asks; "Ask before risky actions" is the name of a setting
    SENSITIVE: N_("Even with \"Ask before risky actions\" off, Vayke asks before personal data or files leave "
                  "this PC."),  # tr: said under a question Vayke still asks; "Ask before risky actions" is the name of a setting
    SECURITY: N_("Even with \"Ask before risky actions\" off, Vayke asks before changes to security, accounts or "
                 "drives."),  # tr: said under a question Vayke still asks; "Ask before risky actions" is the name of a setting
    UNCLEAR: N_("Even with \"Ask before risky actions\" off, Vayke asks when it cannot tell how risky a step "
                "is."),  # tr: said under a question Vayke still asks; "Ask before risky actions" is the name of a setting
}
UNASKED = N_("Done without asking (Allow everything)")  # tr: beside a step in a receipt or History: Vayke did it without the usual question because the setting "Allow everything" was on
NAME = N_("Allow everything (expert)")  # tr: the name of a setting: Vayke stops asking before risky actions, except money, passwords, personal data and security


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
     "upgrade plan", "subscription", "subscriptions", "bank transfer", "wire transfer"),
    ("الدفع", "بطاقة ائتمان", "رقم البطاقة", "فاتورة", "الفواتير", "محفظة", "عملة مشفرة", "سلة التسوق",
     "عربة التسوق", "تحويل بنكي", "إيداع"),
    ("pago", "pagos", "tarjeta de credito", "numero de tarjeta", "factura", "facturacion", "cartera", "monedero",
     "carrito", "cesta", "suscripcion", "transferencia bancaria"),
    ("paiement", "carte bancaire", "carte de credit", "numero de carte", "facture", "facturation", "portefeuille",
     "panier", "abonnement", "virement bancaire"),
    ("betaling", "betaalmethode", "creditcard", "kaartnummer", "factuur", "facturering", "portemonnee",
     "winkelwagen", "winkelmandje", "abonnement", "overboeking"),
    ("zahlung", "kreditkarte", "kartennummer", "rechnung", "warenkorb", "abonnement"),
)
_CREDENTIAL_WORDS = _words(
    ("password", "passwords", "passcode", "pin code", "enter pin", "enter your pin", "pin number", "one-time code", "one time code", "verification code",
     "security code", "2fa", "two-factor", "two factor", "2-step verification", "authenticator", "otp",
     "api key", "access token", "secret key", "recovery code", "recovery codes", "credential", "credentials",
     "credential manager", "sign in", "sign-in", "log in", "login", "signin"),
    ("كلمة المرور", "كلمة السر", "رمز التحقق", "رمز التأكيد", "الرقم السري", "تسجيل الدخول"),
    ("contrasena", "codigo de verificacion", "codigo de seguridad", "iniciar sesion", "credenciales"),
    ("mot de passe", "code de verification", "code de securite", "se connecter", "identifiants"),
    ("wachtwoord", "verificatiecode", "beveiligingscode", "inloggen", "aanmelden", "inloggegevens"),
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
_MONEY_SITES = re.compile(
    r"(?<!\w)(?:checkout|check out|payment|payments|billing|invoice|cart|basket|bank|banking|wallet|crypto|"
    r"paypal|stripe|venmo|cash app|zelle|revolut|wise|coinbase|binance|kraken|metamask|google pay|apple pay|"
    r"amazon pay|place your order|order summary|subscription|subscriptions|"
    r"الدفع|سلة|بنك|محفظة|pago|carrito|banco|factura|paiement|panier|banque|facture|betalen|betaling|"
    r"winkelwagen|bank|kasse|warenkorb)(?!\w)")
_SIGN_IN_SITES = re.compile(
    r"(?<!\w)(?:sign in|sign-in|signin|log in|login|password|verification|2-step|two-factor|authenticator|"
    r"one-time|تسجيل الدخول|iniciar sesion|contrasena|connexion|mot de passe|inloggen|wachtwoord|"
    r"anmelden|passwort)(?!\w)")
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
    """The protected data a piece of text holds (what Vayke types or sends), or "".

    Card numbers (they pass the Luhn check) and bank account numbers are money; keys, tokens and passwords
    Vayke learned are credentials; identity documents, health and financial papers are personal data."""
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
    return ""


def open_category(target: str) -> str:
    """The protected area an open target lands in (Windows Security, user accounts, a password manager...)."""
    t = _fold(target).strip("\"'")
    if not t:
        return ""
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
    (SECURITY, re.compile(r"(?:^|[\s;&|(])(?:del|erase|rd|rmdir|rm|remove-item|ri|clear-content|clc|"
                          r"\[(?:system\.)?io\.(?:file|directory)\]::delete)(?=$|[\s;&|(])")),
    (CREDENTIALS, re.compile(r"\b(?:cmdkey|vaultcmd|get-credential|\w+-securestring|\w*password\w*|passwd|"
                             r"credential\w*|ssh-keygen|\w+-storedcredential|keymgr)\b")),
    (SENSITIVE, re.compile(r"\b(?:send-mailmessage|scp|sftp|ftp|rsync|pscp|net\s+use|bitsadmin|"
                           r"start-bitstransfer)\b|\bcurl\b.*\s(?:-t|--upload-file|-f|--form|-d|--data\S*)\s"
                           r"|\binvoke-(?:webrequest|restmethod)\b.*\s-(?:infile|body|method\s+(?:post|put|patch))\b"
                           r"|\b(?:iwr|irm)\b.*\s-(?:infile|body|method\s+(?:post|put|patch))\b")),
)


def command_category(command: str) -> str:
    """The protected area a command line touches: security and accounts (erasing included, since a command
    deletes for good), passwords and keys, or files and data sent off the PC. "" for an ordinary command."""
    if not command or not str(command).strip():
        return ""
    from .safety import _shell_text

    norm = _shell_text(str(command))
    for category, pattern in _COMMAND_RULES:
        if pattern.search(norm):
            return category
    found = text_category(str(command))
    return found


# --------------------------------------------------------------------------- background skills

# Skills that leave the PC with data or cost money, by name (their risk kind alone does not say).
_MONEY_SKILLS = ("images.",)  # image generation uses paid API credit
# Network questions that are only about this PC: radios off, a page on this PC or the local network.
_LOCAL_NETWORK_SKILLS = frozenset({"system.wifi", "system.bluetooth", "web.open"})
_SEND_FIELDS = ("body", "text", "message", "content", "subject", "comment", "description", "note", "notes")
_FILE_FIELDS = ("attachments", "attachment", "files", "file", "paths", "path")


def _args_text(args: Any) -> str:
    if not isinstance(args, dict):
        return ""
    parts = []
    for value in args.values():
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, (list, tuple)):
            parts.extend(str(v) for v in value if isinstance(v, (str, int, float)))
    return "\n".join(parts)[:20_000]


def skill_category(name: str, args: Any, kind: str, *, facts: Any = None) -> str:
    """The protected area one background skill call is in, or "" when Allow everything may skip its question.

    ``kind`` is the skill's risk kind (``vayke.skills.base.Risk.kind``); ``facts`` is an app connection's
    ``ToolFacts`` (``vayke.connections.policy``) when the skill is one."""
    name = str(name or "")
    kind = str(kind or "")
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
            if isinstance(args, dict) and any(args.get(f) for f in _FILE_FIELDS):
                return SENSITIVE
            return text_category(_args_text(args))
        return ""
    if name.startswith(_MONEY_SKILLS):
        return MONEY
    if kind == "privacy":
        return CREDENTIALS if "password" in name or "clipboard" in name else SENSITIVE
    if kind == "command":
        args = args if isinstance(args, dict) else {}
        return command_category(str(args.get("command") or ""))
    if kind == "send":
        if isinstance(args, dict) and any(args.get(f) for f in _FILE_FIELDS):
            return SENSITIVE
        return text_category(_args_text(args))
    if kind == "network":
        if name in _LOCAL_NETWORK_SKILLS:
            return ""
        return SENSITIVE  # data or a file goes to an online service
    if kind == "delete":
        if isinstance(args, dict) and any(args.get(k) for k in ("permanent", "permanently", "skip_recycle_bin")):
            return SECURITY
        return ""
    if kind in ("files", "system", "install", "power", "quit"):
        return ""
    return UNCLEAR  # "app" (Settings > Apps), "", or a kind Vayke does not know


# --------------------------------------------------------------------------- the voice offer

def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    text = re.sub(r"[ً-ْـ]", "", text)
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")
    text = text.replace("'", "").replace("’", "")
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


# The whole utterance must be one of these (after "please", "vayke" and the like are taken off).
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
_FILLER = re.compile(r"^(?:(?:hey |ok |okay )?vayke |please |por favor |s il te plait |s il vous plait |alsjeblieft |"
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
    """What the settings file keeps: "session" lasts only until Vayke closes, so it is written as "off"."""
    return ALWAYS if value == ALWAYS else OFF


__all__ = [
    "OFF", "SESSION", "ALWAYS", "CHOICES", "MONEY", "CREDENTIALS", "SENSITIVE", "SECURITY", "UNCLEAR", "PROTECTED",
    "NOTES", "OFF_NOTES", "UNASKED", "NAME", "active", "note", "caption_category", "text_category", "window_category",
    "open_category", "command_category", "skill_category", "match_phrase", "stored",
]
