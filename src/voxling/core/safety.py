"""The safety gate: allow, confirm or deny every command before it runs.

Offline, instant and conservative. ``SafetyGate.check`` looks only at the
command, the element it targets, the window it would act in and the text
Voxling typed recently; it never calls a model.

* ``deny``: acting in Guide mode, acting on an elevated window or on one of
  Voxling's own, ``open`` targets that look like a destructive or download-and-run
  command, and such text typed or pasted into a command shell (PowerShell, Command
  Prompt, a terminal, the Run dialog, Start search). The same text typed into Notepad,
  a document, an editor or a chat box runs nothing, so it is not judged as a command
  there. An official install line (``core.installs``) typed into a shell asks first,
  showing the text and where it downloads from, even with Allow everything on.
* ``confirm`` (with a ``risk``): sending, deleting, paying, entering
  credentials, running a program file.
* ``allow``: everything else, and ``do`` (a background skill), which the
  ``SkillRunner`` judges by the skill's own risk.

In Dry-run mode (nothing is posted) a ``confirm`` becomes ``allow``; the
verdict keeps its ``risk`` and ``reason`` so the UI can still say what would
have been asked. With ``confirmations=False`` an ordinary ``confirm`` becomes
``allow`` the same way, but a protected one (money, credentials, personal data
leaving the PC, security, unclear: the areas of ``core.allow_all``) still asks.
``deny`` always stays.

With ``allow_all`` (Allow everything, ``core.allow_all``) a ``confirm`` becomes an ``allow`` marked
``waived``, unless the step is in a protected area (money, credentials, personal data leaving the PC,
security, or unclear): then it asks, whatever ``confirmations`` says, and it also asks before acting in a
protected window or on a protected control that would otherwise go through without a question. The user's
own limits (``access``) and every ``deny`` stay as they are.
"""
from __future__ import annotations

import ntpath
import os
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable

from .commands import MOUSE, is_paste
from .installs import BASH, CMD, POWERSHELL, InstallScript, downloaded_script, install_script, official_host
from .keys import base_modifier
from .redact import has_voxling_key
from .text import N_, fmt, join, marked
from .types import MODES, Command, Element, Verdict, WindowInfo

# --------------------------------------------------------------------------- data

# Words on a control that mean "this cannot be undone", by risk and language.
# Matching is case-, accent- and Arabic-diacritic-insensitive and respects
# word boundaries: "Send" and "Send feedback" match, "Sender" and "Sending"
# do not. Add a language by adding a key to each risk.
RISK_WORDS: dict[str, dict[str, tuple[str, ...]]] = {
    "pay": {
        "en": ("pay", "buy", "purchase", "place order", "place your order", "order now", "confirm order",
               "complete order", "send payment", "make payment", "make a payment", "confirm payment",
               "submit payment", "complete payment", "checkout", "check out", "transfer", "donate",
               "subscribe"),
        "ar": ("دفع", "ادفع", "شراء", "اشتر", "اشتري", "إتمام الطلب", "تأكيد الطلب", "تحويل", "تبرع",
               "اشتراك", "اشترك"),
        "fr": ("payer", "acheter", "commander", "passer la commande", "valider la commande", "virement",
               "faire un don", "abonner"),
        "es": ("pagar", "comprar", "realizar pedido", "finalizar compra", "transferir", "donar",
               "suscribir", "suscribirse"),
        "de": ("bezahlen", "jetzt zahlen", "kaufen", "bestellen", "überweisen", "spenden", "abonnieren", "zur kasse"),
        "nl": ("betalen", "betaal", "nu betalen", "kopen", "koop", "nu kopen", "bestellen", "bestelling plaatsen",
               "afrekenen", "overmaken", "doneren", "abonneren"),
    },
    "delete": {
        "en": ("delete", "remove", "erase", "discard", "uninstall", "empty recycle bin", "empty trash",
               "empty bin"),
        "ar": ("حذف", "احذف", "إزالة", "أزل", "مسح", "امسح", "تجاهل", "إفراغ سلة المحذوفات", "إلغاء التثبيت"),
        "fr": ("supprimer", "effacer", "retirer", "désinstaller", "vider la corbeille"),
        "es": ("eliminar", "borrar", "quitar", "suprimir", "descartar", "desinstalar", "vaciar papelera",
               "vaciar la papelera"),
        "de": ("löschen", "entfernen", "verwerfen", "deinstallieren", "papierkorb leeren"),
        "nl": ("verwijderen", "verwijder", "weggooien", "de-installeren", "prullenbak legen"),
    },
    "send": {
        # Cancelling a meeting tells everyone in it.
        "en": ("send", "resend", "post", "publish", "submit", "cancel meeting", "cancel event"),
        "ar": ("إرسال", "أرسل", "نشر", "انشر", "تقديم", "إلغاء الاجتماع", "إلغاء الحدث"),
        "fr": ("envoyer", "renvoyer", "publier", "poster", "soumettre", "annuler la réunion", "annuler l'événement"),
        "es": ("enviar", "reenviar", "publicar", "cancelar reunión", "cancelar la reunión", "cancelar evento",
               "cancelar el evento"),
        "de": ("senden", "absenden", "abschicken", "veröffentlichen", "posten", "einreichen", "besprechung absagen",
               "termin absagen"),
        "nl": ("verzenden", "verzend", "versturen", "verstuur", "opnieuw verzenden", "publiceren", "indienen",
               "vergadering annuleren", "gebeurtenis annuleren"),
    },
    # Asked only when Voxling has just typed something (a user name, a password).
    "credentials": {
        "en": ("sign in", "log in", "login", "signin", "sign on", "log on"),
        "ar": ("تسجيل الدخول", "دخول"),
        "fr": ("se connecter", "connexion", "s'identifier"),
        "es": ("iniciar sesión", "acceder", "entrar", "ingresar"),
        "de": ("anmelden", "einloggen"),
        "nl": ("inloggen", "aanmelden"),
    },
}

# Roles that do something when clicked: any label length counts. For other
# roles (rows, cells, text) only a short label is read as a control's caption,
# so opening an email whose subject says "delete" does not ask.
_CONTROL_ROLES = frozenset({"button", "menuitem", "link", "checkbox", "radio", "tab", "combobox"})
_SHORT_LABEL_WORDS = 4

FILE_MANAGERS = frozenset({"explorer", "totalcmd", "totalcmd64", "doublecmd", "files", "onecommander",
                           "xyplorer", "dopus", "freecommander"})
MAIL_APPS = frozenset({"outlook", "olk", "thunderbird", "hxoutlook", "mailspring"})
CHAT_APPS = frozenset({"teams", "ms-teams", "msteams", "slack", "discord", "whatsapp", "telegram", "signal",
                       "skype", "messenger", "viber", "wechat", "element"})
BROWSERS = frozenset({"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc", "chromium", "iexplore"})
_WEB_CHAT = re.compile(r"\b(?:whatsapp|telegram|messenger|slack|discord|teams|signal|google chat)\b")
_WEB_MAIL = re.compile(r"\b(?:gmail|outlook|yahoo mail|proton mail|inbox)\b")

# A file path never goes into an email's To, Cc, Bcc or Subject: attaching is web.mail_attach's job. (The
# model's fallback once typed a deck's path into Gmail's To box.) Field names casefolded, in the languages
# the mail services show; "starts with" (Gmail says "To recipients").
_MAIL_FIELD_NAMES = ("to", "cc", "bcc", "subject", "add a subject", "para", "cco", "asunto", "à", "cci", "objet",
                     "aan", "onderwerp", "an", "betreff", "إلى", "الى", "نسخة", "نسخة مخفية", "الموضوع",
                     "assunto", "oggetto")
_RECIPIENT_WORDS = re.compile(r"recipient|destinat(?:ari|aire|ári)|ontvanger|empfänger|مستلم")  # not "destination"
_MAIL_FIELD_ROLES = frozenset({"field", "edit", "combobox"})
_DOC_EXTENSION = re.compile(
    r"\.(?:pptx?|pptm|ppsx?|potx|docx?|docm|dotx|xlsx?|xlsm|xlsb|csv|pdf|txt|rtf|odt|ods|odp|zip|rar|7z|png|jpe?g"
    r"|gif|bmp|webp|heic|tiff?|svg|mp3|wav|m4a|mp4|mov|avi|mkv|wmv|msg|eml|json|xml|html?)$", re.I)
_DRIVE_PATH = re.compile(r"(?<![a-z0-9])[a-z]:[\\/]|\bfile:/|(?:^|[\s(])(?:~|%[a-z_]+%)[\\/]", re.I)
PATH_IN_MAIL_FIELD = N_("A file path does not go in an email's To, Cc, Bcc or Subject, so Voxling will not put it "
                        "there. To attach the file, use web.mail_attach (or attachments in web.mail_draft).")


def looks_like_path(text: str) -> bool:
    """Does ``text`` hold a file path or a file name: a drive letter, a backslash, or a word ending in a
    document's extension (an email address is never one: "sam@site.zip" is not a file)?"""
    t = str(text or "").strip()
    if not t:
        return False
    if "\\" in t or _DRIVE_PATH.search(t):
        return True
    return any(w and "@" not in w and _DOC_EXTENSION.search(w) for w in re.split(r"[\s,;<>()\"']+", t))


def is_mail_field(element: Element | None, window: WindowInfo | None) -> bool:
    """Is ``element`` an email's To, Cc, Bcc or Subject box?"""
    if element is None or element.role not in _MAIL_FIELD_ROLES:
        return False
    name = " ".join(str(element.name or "").casefold().replace(":", " ").replace("*", " ").split())
    if not name:
        return False
    if _RECIPIENT_WORDS.search(name):
        return True
    return _is_mail(window) and any(name == w or name.startswith(w + " ") for w in _MAIL_FIELD_NAMES)


# File types that run code when opened.
RUNNABLE_EXTENSIONS: tuple[str, ...] = (
    "exe", "msi", "bat", "cmd", "ps1", "vbs", "js", "scr", "reg", "lnk",
    "com", "pif", "hta", "jse", "vbe", "wsf", "wsh", "msp", "cpl", "jar", "psm1",
)
_RUNNABLE = re.compile(r"\.(?:" + "|".join(RUNNABLE_EXTENSIONS) + r")(?=$|[\s\"'])")
# More that a double-click starts, or hands to something that runs or installs what the file says.
RUNS_WHEN_OPENED = frozenset(RUNNABLE_EXTENSIONS) | {
    "msc", "appref-ms", "url", "settingcontent-ms", "application", "gadget", "inf", "ws", "wsc", "sct", "xll",
    "diagcab", "library-ms", "search-ms", "scf", "chm", "py", "pyw", "pyz", "pyzw", "msix", "msixbundle", "appx",
    "appxbundle", "appinstaller", "msu",
}
_URL = re.compile(r"[a-z][a-z0-9+.\-]*://[^/?#]*([^?#]*)")

# Why a command is refused: the end of "Voxling will not type this because ...".
_DENY_REASONS: dict[str, str] = {
    "erase": N_("it looks like a command that erases files or a whole drive"),  # tr: the end of "Voxling will not type this because {reason}."
    "system": N_("it looks like a command that changes how Windows starts or is protected"),  # tr: the end of "Voxling will not type this because {reason}."
    "power": N_("it looks like a command that shuts down or restarts the computer"),  # tr: the end of "Voxling will not type this because {reason}."
    "account": N_("it looks like a command that adds a user account"),  # tr: the end of "Voxling will not type this because {reason}."
    "download": N_("it looks like a command that downloads and runs a program"),  # tr: the end of "Voxling will not type this because {reason}."
    "security": N_("it looks like a command that turns off Windows security"),  # tr: the end of "Voxling will not type this because {reason}."
    "credentials": N_("it looks like a command that reads saved passwords or other credentials"),  # tr: the end of "Voxling will not run this because {reason}."
    "link": N_("it is a kind of link that has been used to run harmful programs"),  # tr: the end of "Voxling will not open this because {reason}."
}
# The whole refusal, by what Voxling was about to do with the text.
_REFUSALS: dict[str, str] = {
    "type": N_("Voxling will not type this because {reason}."),  # tr: why Voxling refuses a step; {reason} is a reason such as "it looks like a command that adds a user account"
    "open": N_("Voxling will not open this because {reason}."),  # tr: why Voxling refuses a step; {reason} is a reason such as "it looks like a command that adds a user account"
    "run": N_("Voxling will not run this because {reason}."),  # tr: why Voxling refuses a step; {reason} is a reason such as "it looks like a command that adds a user account"
}

# A deny rule is a kind (its reason), a scope and regular expressions that
# must match one after another inside one piece of that scope: the whole
# "text", one "line", or one "command" (between pipes, semicolons and
# ampersands). Splitting the gaps out of the expressions keeps every search
# linear, so a long hostile text cannot stall the gate. Rules read text
# normalised by ``_shell_text`` (lower case, single spaces, quotes and shell
# escape characters removed).
_DenyRule = tuple[str, str, tuple[re.Pattern[str], ...]]


def _rule(kind: str, scope: str, *patterns: str) -> _DenyRule:
    return kind, scope, tuple(re.compile(p) for p in patterns)


_NET_TOOLS = r"\b(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b"
_DENY_RULES: tuple[_DenyRule, ...] = (
    _rule("erase", "text", r"\bformat(?:\.com|\.exe)?\s+(?:/\S+\s+){0,8}[a-z]:(?=[\s\\/]|$)"),
    _rule("erase", "text", r"\b(?:diskpart|format-volume|clear-disk|initialize-disk|remove-partition)\b"),
    _rule("erase", "command", r"\bcipher(?:\.exe)?(?=\s)", r"\s/w"),
    _rule("erase", "text", r"\b(?:vssadmin|wbadmin)(?:\.exe)?\s+delete\b|\bshadowcopy\s+delete\b"),
    _rule("erase", "text", r"\bmkfs\b|\bdd\s+if=|:\(\)\s*\{"),
    _rule("system", "text",
          r"\breg(?:\.exe)?\s+delete\s+\\*hk(?:lm|cr|u|cc|ey_local_machine|ey_classes_root|ey_users)\b"),
    _rule("system", "command", r"\bremove-item(?:property)?\b", r"\bhk(?:lm|cr):"),
    _rule("system", "text", r"\bbcdedit\b|\bset-executionpolicy\b"),
    _rule("power", "text", r"\bshutdown(?:\.exe)?\s+[/-][a-z]\b|\b(?:stop|restart)-computer\b"),
    _rule("account", "command", r"\bnet1?(?:\.exe)?\s+(?:user|localgroup)\b", r"\s/add\b"),
    _rule("account", "text", r"\bnew-localuser\b|\badd-localgroupmember\b"),
    # powershell -enc <base64>: PowerShell accepts any prefix of -EncodedCommand, "/" or a dash for
    # the "-", a colon instead of the space ("-enc:AAAA"), and a comma in an argument list
    # (Start-Process powershell -ArgumentList '-enc','AAAA').
    _rule("download", "command", r"\b(?:powershell|pwsh)(?:\.exe)?\b",
          r"\s[-/–—―](?:e|ec|en|enc\w*)[\s:,]"),
    # curl ... | sh, iwr ... | iex (piping JSON into a pretty-printer runs nothing)
    _rule("download", "line", _NET_TOOLS,
          r"\|\s*(?:sudo\s+)?(?:iex|invoke-expression|(?:ba|z|da|k)?sh|cmd|powershell|pwsh|python\d*|node)\b"
          r"(?!\s+-m\s+json\.tool)"),
    _rule("download", "text", r"\bmshta(?:\.exe)?\s+(?:https?:|javascript:|vbscript:)"),
    _rule("download", "line", r"\bcertutil\b", r"-urlcache"),
    _rule("download", "line", r"\bbitsadmin\b", r"/transfer"),
    _rule("download", "line", r"\bregsvr32\b", r"/i:https?:"),
    _rule("download", "line", r"\bmsiexec\b", r"https?://"),
    # Windows' own store of passwords and keys (Credential Manager), Voxling's key among them: its functions, the module
    # and the programs that read it. (cmdkey /list shows names only, so it is not in here.)
    _rule("credentials", "text",
          r"\bcred(?:read|enumerate|unprotect|backupcredentials|findbestcredential|readdomaincredentials)[aw]?\b"
          r"|\bcryptunprotectdata\b|\bpasswordvault\b|\bwindows\.security\.credentials\b|\bvaultcmd\b"
          r"|\bvault(?:enumerateitems|enumeratevaults|openvault|getitem)\b|\bcredentialmanager\b"
          r"|\bget-(?:storedcredential|vaultcredential|secret)\b|\bkeymgr\b|\bwin32cred\b"
          r"|\bkeyring(?:\.exe)?\s+get\b|\bkeyring\.get_(?:password|credential)\b"),
    _rule("security", "line", r"\b(?:set|add)-mppreference\b", r"\s-(?:disable|exclusion)\w*"),
    _rule("security", "text", r"\bdisable(?:realtimemonitoring|antispyware|antivirus)\b"),
    _rule("security", "text", r"\b(?:sc|net1?)(?:\.exe)?\s+(?:stop|delete|config)\s+"
                              r"(?:windefend|wdnissvc|sense|mpssvc|securityhealthservice)\b"),
    _rule("security", "line", r"\bnetsh\b", r"firewall\b", r"\b(?:state\s+off|opmode\s+disable)"),
)
_COMMAND_BREAK = re.compile(r"[|&;\n]+")
# iex with a download anywhere in the text, in either order.
_RUNS_TEXT = re.compile(r"\b(?:iex|invoke-expression)\b")
_FETCHES = re.compile(_NET_TOOLS + r"|\bstart-bitstransfer\b|download(?:string|file|data)|net\.webclient|https?://")

# The delete family is read token by token: flags may come in any order.
_SEGMENT = re.compile(r"[|&;\n(){}]+")
_UNIX_RM = frozenset({"rm"})
_CMD_DELETE = frozenset({"del", "erase"})
_CMD_RMDIR = frozenset({"rd", "rmdir"})
_PS_REMOVE = frozenset({"remove-item", "ri"})
_DELETE_COMMANDS = _UNIX_RM | _CMD_DELETE | _CMD_RMDIR | _PS_REMOVE
_ROOT = (r"(?:[a-z]:|~|\$home|\$env:(?:systemdrive|homedrive|userprofile|appdata|localappdata)"
         r"|%(?:systemdrive|homedrive|userprofile|appdata|localappdata)%|[a-z]:[\\/]users(?:[\\/][^\\/\s*]+)?)")
# A drive root, the profile folder or "everything here" as a whole argument,
# or anything inside the Windows and program folders or the registry.
_PRECIOUS_TARGET = re.compile(
    r"(?:^|\s)(?:" + _ROOT + r"(?:[\\/]\*?|\*)?|[\\/]\*?|\*)(?=\s|$)"
    r"|[a-z]:[\\/](?:windows|program files|programdata)\b|\bsystem32\b"
    r"|\$env:(?:systemroot|windir|programfiles|programdata)|%(?:systemroot|windir|programfiles|programdata)"
    r"|\bhk(?:lm|cu|cr|u):"
)

_RECENT_TAIL = 300  # characters of recent_text read as "the line being typed"
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u200e\u200f\u2060\ufeff\u00ad"))
_SHELL_ESCAPES = dict.fromkeys(map(ord, "^`\"'"))
# cmd.exe reads "rd/s/q", "shutdown/s" and "cipher/w:c:" as the command and its switches; the
# rules expect a space before each switch.
_GLUED_SWITCH = re.compile(
    r"\b((?:rd|rmdir|del|erase|format|shutdown|cipher|net1?|sc|reg|bcdedit|vssadmin|wbadmin|certutil|bitsadmin"
    r"|regsvr32|msiexec|netsh|mshta)(?:\.exe|\.com)?)(?=/[a-z?])")
_CHAINED_SWITCH = re.compile(r"(?<![^\s])(/[a-z?]{1,2}(?::[^\s/]*)?)(?=/[a-z?])")  # "/s/q" -> "/s /q"

_ALLOW = Verdict("allow")

# --------------------------------------------------------------------------- installs (core.installs)

# The safe way to install a program, said after every download-and-run refusal.
INSTALL_ALTERNATIVE = N_("To install a program, Voxling can use winget, the Windows Package Manager (say "
                         "\"install it with winget\"), or you can run the command yourself.")  # tr: said after Voxling refuses a command that downloads and runs a program
_BASH_ON_WINDOWS = N_("Voxling will not run this because it is a Linux or Mac command (bash), which does not "
                      "work on Windows. Use the Windows (PowerShell) command from the same page, or let Voxling "
                      "install the program with winget.")  # tr: why Voxling does not run a command
_NOT_SECURE = N_("Voxling will not run this because it downloads a script over a connection that is not secure "
                 "(the address does not start with https://).")  # tr: why Voxling refuses a command
_NOT_LISTED = N_("Voxling will not run this because it downloads and runs a script from {domain}, which is not on "
                 "Voxling's list of program publishers' own sites.")  # tr: why Voxling refuses a command; {domain} is a web address such as example.com
_NOT_ALONE = N_("Voxling will not run this because it runs other commands along with the install script from "
                "{domain}. Only the publisher's install line on its own can run, after your yes.")  # tr: why Voxling refuses a command; {domain} is a web address such as x.ai
_SHELL_NAMES = {POWERSHELL: "PowerShell", CMD: "Command Prompt"}


def install_ask(script: InstallScript, *, typing: bool = False) -> str:
    """The question before an official install line runs: the exact command, the domain, a plain warning."""
    if typing:
        ask = fmt("Voxling will type this into the command window, where it downloads an install script from "
                  "{domain} and runs it: {command}", domain=script.host, command=script.command)  # tr: {domain} is a web address such as x.ai; {command} is the exact command
    else:
        ask = fmt("Voxling will download an install script from {domain} and run it in {shell}: {command}",
                  domain=script.host, shell=_SHELL_NAMES.get(script.shell, "PowerShell"), command=script.command)  # tr: {domain} is a web address such as x.ai; {shell} is PowerShell or Command Prompt; {command} is the exact command
    warning = fmt("Warning: this runs a program from the internet on your PC, with your permissions. Say yes only "
                  "if you want this program and {domain} is its publisher's own site.", domain=script.host)  # tr: {domain} is a web address such as x.ai
    return join(ask, warning)


def install_refusal(script: InstallScript) -> str:
    """Why an install line that is not an official Windows one is refused, and what to do instead."""
    if script.shell == BASH:
        return _BASH_ON_WINDOWS
    if not script.secure:
        return join(_NOT_SECURE, INSTALL_ALTERNATIVE)
    if not script.whole and official_host(script.host):
        return join(fmt(_NOT_ALONE, domain=script.host), INSTALL_ALTERNATIVE)
    return join(fmt(_NOT_LISTED, domain=script.host or script.url), INSTALL_ALTERNATIVE)


def download_refusal(text: str) -> str:
    """Why ``text`` is refused when it downloads and runs a script that is not an official install line on its own
    (``core.installs.downloaded_script``): the same reason everywhere, whether ``command.run`` would run it or it
    would be typed or pasted into a terminal. "" when it does not download and run, or is an official line."""
    script = downloaded_script(text)
    if script is None or script.official:
        return ""
    return install_refusal(script)
# Deletes that skip the Recycle Bin: Allow everything still asks before these.
_DELETES_FOLDER = N_("This command deletes a folder and everything in it.")
_SHIFT_DELETE = N_("Shift+Delete deletes for good, without the Recycle Bin.")
_PERMANENT_DELETES = frozenset({_DELETES_FOLDER, _SHIFT_DELETE})


# --------------------------------------------------------------------------- text helpers


def _fold(text: str) -> str:
    """Lower case, accents and Arabic vowel marks removed, single spaces."""
    s = unicodedata.normalize("NFKD", text.casefold().replace("\u2019", "'"))
    s = "".join(c for c in s if not unicodedata.combining(c) and c != "ـ")  # tatweel
    s = re.sub(r"&(?=\w)", "", s)  # "&Send": the accelerator mark of Win32 captions
    return " ".join(s.split())


def _compile_words(words: dict[str, tuple[str, ...]]) -> re.Pattern[str]:
    parts = []
    for word in sorted({_fold(w) for group in words.values() for w in group}, key=len, reverse=True):
        body = r"\s+".join(re.escape(p) for p in word.split())
        if "\u0600" <= word[0] <= "\u06ff":
            body = "(?:\u0627\u0644)?" + body  # the Arabic article "al-" is written attached
        parts.append(body)
    return re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)")


_RISK_PATTERNS: dict[str, re.Pattern[str]] = {risk: _compile_words(words) for risk, words in RISK_WORDS.items()}


def label_risk(label: str, role: str = "button") -> str:
    """The risk a control's caption names: ``pay``, ``delete``, ``send``, ``credentials`` or ``""``."""
    folded = _fold(label)
    if not folded:
        return ""
    if role not in _CONTROL_ROLES and len(folded.split()) > _SHORT_LABEL_WORDS:
        return ""
    for risk, pattern in _RISK_PATTERNS.items():
        if pattern.search(folded):
            return risk
    return ""


def _shell_text(text: str) -> str:
    """Text as a shell would read it, for the deny rules only: case, spacing,
    quotes, carets, backticks and look-alike characters no longer hide a command."""
    s = unicodedata.normalize("NFKC", text).translate(_INVISIBLE).lower().translate(_SHELL_ESCAPES)
    s = re.sub(r"[\r\n]+", "\n", s)
    s = _GLUED_SWITCH.sub(r"\1 ", s)
    previous = None
    while previous != s:
        previous, s = s, _CHAINED_SWITCH.sub(r"\1 ", s)
    return re.sub(r"[^\S\n]+", " ", s).strip()


def _flags(args: list[str]) -> tuple[bool, bool, bool]:
    """(recursive, forced, cmd-style /s) among a delete command's arguments."""
    recursive = forced = slash_s = False
    for arg in args:
        if arg == "/s":
            slash_s = True
        elif arg in ("--recursive", "--force"):
            recursive, forced = recursive or arg == "--recursive", forced or arg == "--force"
        elif len(arg) > 2 and "-recurse".startswith(arg):
            recursive = True  # PowerShell accepts any prefix: -r, -rec, -recurse
        elif len(arg) > 2 and "-force".startswith(arg):
            forced = True
        elif re.fullmatch(r"-[a-z]{1,4}", arg):  # a cluster of short flags: -rf, -fr, -r
            recursive, forced = recursive or "r" in arg, forced or "f" in arg
    return recursive, forced, slash_s


def _delete_command(norm: str) -> str:
    """``"deny"``, ``"confirm"`` or ``""`` for the delete commands in shell text."""
    worst = ""
    for segment in _SEGMENT.split(norm):
        tokens = segment.split()
        names = [re.split(r"[\\/]", token)[-1].removesuffix(".exe") for token in tokens]
        # The first delete command owns the rest of its segment as arguments.
        first = next((i for i, name in enumerate(names) if name in _DELETE_COMMANDS), -1)
        if first < 0:
            continue
        name, args = names[first], tokens[first + 1:]
        recursive, forced, slash_s = _flags(args)
        if slash_s and name in _CMD_DELETE | _CMD_RMDIR:
            return "deny"  # del /s, rd /s /q
        if name in _UNIX_RM and recursive and forced:
            return "deny"  # rm -rf
        if recursive and _PRECIOUS_TARGET.search(" ".join(args)):
            return "deny"  # Remove-Item -Recurse on a drive root or a system folder
        if recursive:
            worst = "confirm"
    return worst


def _in_order(patterns: tuple[re.Pattern[str], ...], piece: str) -> bool:
    """True when the patterns match one after another in ``piece``."""
    pos = 0
    for pattern in patterns:
        m = pattern.search(piece, pos)
        if m is None:
            return False
        pos = m.end()
    return True


def _denied_kind(norm: str) -> str:
    """The kind of the first deny rule the shell text breaks, or ``""``."""
    pieces = {"text": [norm], "line": norm.split("\n"), "command": _COMMAND_BREAK.split(norm)}
    for kind, scope, patterns in _DENY_RULES:
        if any(_in_order(patterns, piece) for piece in pieces[scope]):
            return kind
    if _RUNS_TEXT.search(norm) and _FETCHES.search(norm):
        return "download"
    return ""


def _text_verdict(text: str, action: str) -> Verdict | None:
    """The verdict for typing or opening ``text`` when it reads as a dangerous command."""
    norm = _shell_text(text)
    if not norm:
        return None
    if action != "open":
        refusal = download_refusal(text)
        if refusal:
            # Download-and-run: the reason command.run gives too (which site, and winget instead), not "it changes
            # how Windows starts" for Chocolatey's line because it sets the execution policy first.
            return Verdict("deny", refusal, "system")
    kind = _denied_kind(norm)
    deletes = "" if kind else _delete_command(norm)
    if deletes == "deny":
        kind = "erase"
    if kind:
        return Verdict("deny", fmt(_REFUSALS[action], reason=marked(_DENY_REASONS[kind])), "system")
    if deletes == "confirm":
        return Verdict("confirm", _DELETES_FOLDER, "delete")
    return None


def _current_line(recent_text: str) -> str:
    """The end of what was typed so far: the line a new ``type`` would continue."""
    return re.split(r"[\r\n]", recent_text[-_RECENT_TAIL:])[-1]


def _submitted_lines(recent_text: str, text: str) -> list[str]:
    """The lines that typing ``text`` ends with a line break, each with what was typed before it."""
    return re.split(r"[\r\n]", _current_line(recent_text) + text)[:-1]


def _split_command(recent_text: str, text: str) -> Verdict | None:
    """The verdict for ``text`` read as the continuation of the line typed so
    far: a command typed in two pieces is still that command. ``None`` when
    the new piece adds nothing the line did not already deserve."""
    line = _current_line(recent_text)
    if not line:
        return None
    joined = _text_verdict(line + text, "type")
    before = _text_verdict(line, "type")
    if joined is None or (before is not None and before.decision == joined.decision):
        return None
    return joined


def runs_when_opened(name: str) -> bool:
    """Does a file of this name (its real one, extension included) run something when it is opened?"""
    name = name.strip().strip("\"'").rstrip(". ").lower()
    return "." in name and name.rsplit(".", 1)[-1] in RUNS_WHEN_OPENED


def _opens_program_file(target: str) -> bool:
    """True for a path or URL that ends in a file type that runs code."""
    t = target.strip().strip("\"'").lower()
    url = _URL.match(t)
    if url:
        return _RUNNABLE.search(url.group(1)) is not None
    is_path = re.search(r"[\\/]|^[a-z]:", t) is not None
    return is_path and _RUNNABLE.search(t) is not None


# Command shells and system tools: Voxling may open them only with the user's yes, whether by
# name (open "cmd"), through the Run dialog, or by typing the name and pressing Enter.
SHELLS_AND_SYSTEM_TOOLS = frozenset({
    # programs that run whatever code they are given (skills/apps.CODE_RUNNERS has the full list)
    "python", "pythonw", "py", "pyw", "node", "msiexec", "regsvr32", "installutil", "msbuild", "cmstp",
    "certutil", "bitsadmin", "schtasks", "wmic", "forfiles", "pcalua",
    "cmd", "powershell", "powershell_ise", "pwsh", "wt", "windowsterminal", "wsl", "bash", "conhost",
    "regedit", "regedt32", "gpedit", "secpol", "mmc", "taskschd", "services", "compmgmt", "diskmgmt",
    "devmgmt", "eventvwr", "lusrmgr", "msconfig", "control", "rundll32", "mshta", "wscript", "cscript",
})


# What people call the shells and system tools: Windows' own names for them, and the names the
# shell's open resolves ("Command Prompt" -> cmd.exe), so the gate asks for these too.
SYSTEM_TOOL_PHRASES = frozenset({
    "command prompt", "command line", "windows command processor", "powershell", "windows powershell",
    "powershell ise", "windows powershell ise", "terminal", "windows terminal", "registry editor", "registry",
    "group policy", "group policy editor", "local group policy editor", "local security policy",
    "task scheduler", "computer management", "disk management", "device manager", "event viewer",
    "local users and groups", "system configuration", "services", "control panel",
    "windows subsystem for linux", "git bash", "developer command prompt", "developer powershell",
    "microsoft management console", "windows script host",
})
_LAUNCH_WORDS = frozenset({"open", "launch", "start", "run", "the", "my"})  # "launch powershell"
_APP_WORDS = (" app", " application", " program", " window")


def _launch_words_removed(text: str) -> str:
    """The command line or name without leading "open / launch / start / run / the / my"."""
    words = text.split()
    while len(words) > 1 and words[0].lower() in _LAUNCH_WORDS:
        words = words[1:]
    return " ".join(words)


def _program_names(text: str) -> set[str]:
    """The programs a command line or Run entry may start: "C:\\x\\PowerShell.exe -c ..." -> {"powershell"}.

    Environment variables are expanded as Windows would ("%COMSPEC%" is cmd.exe), and a
    switch glued to the name ("cmd/c") still leaves the name."""
    t = _launch_words_removed(os.path.expandvars((text or "").strip()).strip()).lower()
    if t[:1] in "\"'" and t[:1] and t[:1] in t[1:]:
        first = t[1:].split(t[0], 1)[0]  # "C:\Program Files\x\app.exe" --flag
    else:
        first = t.strip("\"'").split(maxsplit=1)[0] if t.strip("\"'") else ""
    names = {first.replace("/", "\\").rsplit("\\", 1)[-1], first.split("/", 1)[0].rsplit("\\", 1)[-1]}
    out = set()
    for name in names:
        for ext in (".exe", ".msc", ".cpl", ".com"):
            name = name.removesuffix(ext)
        if name:
            out.add(name)
    return out


def _program_name(text: str) -> str:
    """The program a command line or Run entry starts: "C:\\x\\PowerShell.exe -c ..." -> "powershell"."""
    names = sorted(_program_names(text), key=lambda n: n not in SHELLS_AND_SYSTEM_TOOLS)
    return names[0] if names else ""


def _tool_phrase(text: str) -> bool:
    """Does this name say a shell or system tool in words ("Command Prompt", "launch Terminal")?"""
    key = " ".join(re.sub(r"[^\w+]+", " ", _launch_words_removed(text.strip().strip("\"'")).casefold()).split())
    for tail in _APP_WORDS:
        key = key.removesuffix(tail)
    key = key.removeprefix("microsoft ")
    return key in SYSTEM_TOOL_PHRASES or key.removeprefix("windows ") in SYSTEM_TOOL_PHRASES


def _starts_shell_or_tool(text: str) -> bool:
    return bool(_program_names(text) & SHELLS_AND_SYSTEM_TOOLS) or _tool_phrase(text)


def _app(window: WindowInfo | None) -> str:
    if window is None:
        return ""
    return window.app.strip().lower().removesuffix(".exe").split(".")[0]


# Windows where typed text runs as a command when Enter goes down: the shells and terminals, the Run dialog and
# Start search (both start what is typed). Everywhere else (Notepad, Word, an editor, a browser, a chat box)
# typing a command only puts its text there.
# Programs whose whole window is a terminal: what is typed there is a command line.
TERMINAL_APPS = frozenset({
    "cmd", "powershell", "powershell_ise", "pwsh", "wt", "windowsterminal", "openconsole", "conhost", "wsl",
    "bash", "sh", "mintty", "git-bash", "alacritty", "wezterm-gui", "wezterm", "hyper", "tabby", "conemu",
    "conemu64", "cmder", "putty", "kitty", "warp", "termius", "mobaxterm", "kitty", "fluentterminal",
})
SHELL_WINDOW_APPS = TERMINAL_APPS | frozenset({
    # a remote desktop or a virtual machine: what is typed may land in a shell there
    "mstsc", "msrdc", "vmconnect", "vmware", "vmplayer", "virtualboxvm", "virtualbox",
})
# Window classes of terminals, whatever their program is called: the console host (cmd, PowerShell 5),
# Windows Terminal, mintty (Git Bash, Cygwin, MSYS2), PuTTY, ConEmu, the hidden pseudo console.
TERMINAL_WINDOW_CLASSES = frozenset({
    "consolewindowclass", "cascadia_hosting_window_class", "mintty", "putty", "virtualconsoleclass",
    "pseudoconsolewindow",
})
_START_SEARCH_APPS = frozenset({"searchapp", "searchhost", "searchui", "startmenuexperiencehost"})
_RUN_DIALOG_TITLES = frozenset({"run", "ausfuhren", "executer", "ejecutar", "uitvoeren", "تشغيل", "esegui",
                                "executar", "uruchamianie"})
_TERMINAL_ELEMENT = re.compile(r"\b(?:terminal|console|powershell|pwsh|command prompt|bash|xterm)\b")
# The focused control of an embedded terminal, by its own name: xterm.js's "Terminal input", VS Code's
# "Terminal 1, powershell", JetBrains' "Terminal", "Local (2)" tabs aside.
_TERMINAL_NAME = re.compile(r"^(?:terminal|console|integrated terminal|xterm)\b|\bterminal input\b")
# An ancestor that is the terminal itself: its whole name ("Terminal", "Terminal 2"), never a sentence that
# mentions one ("Never type into a terminal" is a link in a list, seen in the Claude app, 20 Dec 2026).
_TERMINAL_PANEL = re.compile(r"(?:integrated )?(?:terminal|console)(?: \d+)?|terminal input|xterm")
# CSS classes on xterm.js's own elements (VS Code, Cursor, Grok Build, Antigravity, the Claude app, Hyper,
# Tabby): "xterm-helper-textarea" is the box keys go to; "terminal xterm focus", "terminal-xterm-host" and
# "integrated-terminal" are its parents in VS Code (read from VS Code 1.10x on this PC, 20 Dec 2026).
_XTERM_CLASS = re.compile(r"(?:^|[\s_-])(?:xterm|xterm-[a-z-]+|integrated-terminal|terminal-xterm-host|"
                          r"terminal-wrapper|terminal-container|jediterm)(?:$|\s)")


_TEXT_KINDS = frozenset({"edit", "textbox", "document", "text", "terminal", ""})


def terminal_reason(nodes: Iterable[dict], window_class: str = "") -> str:
    """Why the focused control is a terminal's input, or "" when nothing says so.

    ``nodes`` is the focused element first, then its parents, each a dict with ``class`` (the UIA class name:
    CSS classes in a browser or an Electron app), ``name``, ``type`` (the localized control type, which is the
    ARIA role description when a page sets one) and ``role`` (the ARIA role). Pure: the UIA side collects the
    nodes (``voxling.win.uia``), this decides, so it is tested on real samples without a window."""
    if _fold(window_class).replace(" ", "_") in TERMINAL_WINDOW_CLASSES:
        return "window"
    for depth, node in enumerate(nodes):
        cls = str(node.get("class") or "").lower()
        if "xterm-helper-textarea" in cls or _XTERM_CLASS.search(cls):
            return "xterm"
        if cls.replace(" ", "_") in TERMINAL_WINDOW_CLASSES or cls == "termcontrol":
            return "window"  # a console or Windows Terminal's own control inside another window
        kinds = {_fold(str(node.get(key) or "")) for key in ("type", "role")}
        if "terminal" in kinds:
            return "role"  # aria-roledescription="terminal", role="terminal"
        name = _fold(str(node.get("name") or ""))
        if depth == 0 and name and kinds & _TEXT_KINDS and _TERMINAL_NAME.search(name):
            return "name"  # a text box named for a terminal; a "Terminal" menu, tab or button is not one
        if depth and name and _TERMINAL_PANEL.fullmatch(name):
            return "panel"
    return ""


def in_terminal(window: WindowInfo | None, element: Element | None = None, terminal: bool = False) -> bool:
    """Is what is typed here a command line: a terminal window, or a terminal built into another app (an
    editor's, the Claude app's)? ``terminal`` is what the focused control says (``terminal_reason``). Unlike
    ``types_into_shell`` it needs a sign: the Run dialog, Start search and an unknown window do not count."""
    if terminal:
        return True
    if window is not None:
        app = _app(window)
        if app in TERMINAL_APPS or any(tag in app for tag in _SHELL_APP_IDS):
            return True
    if element is not None:
        name = _fold(element.name or "")
        if name and _TERMINAL_NAME.search(name) and element.role in ("field", "document", "edit", "text", "group"):
            return True
    return False


def types_into_shell(window: WindowInfo | None, element: Element | None = None, terminal: bool = False) -> bool:
    """Does text typed here run as a command (a shell, a terminal, the Run dialog, Start search, or an
    editor's built-in terminal)? An unknown window counts as one: unsure means careful."""
    if terminal:
        return True
    if window is None:
        return True
    app = _app(window)
    if app in SHELL_WINDOW_APPS or app in _START_SEARCH_APPS:
        return True
    if any(tag in app for tag in _SHELL_APP_IDS):
        return True
    if app == "explorer" and _fold(window.title) in _RUN_DIALOG_TITLES:
        return True
    if element is not None:
        named = _fold(f"{element.name or ''} {element.automation_id or ''}")
        if _TERMINAL_ELEMENT.search(named):
            return True  # VS Code's terminal: "Terminal 1, powershell"
    return False


def shown_text(text: str, limit: int = 400) -> str:
    """Text exactly as it would be typed, for a question: a new line shows as ⏎ and a tab as ⇥, nothing is
    trimmed inside it, only a very long text is cut (and says so with …)."""
    shown = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\n", " \u23ce ").replace("\t", "\u21e5")
    return shown if len(shown) <= limit else shown[:limit] + "\u2026"


# Chords that paste the clipboard: in a terminal, the clipboard's text goes in as typed (and a line break in it
# runs it). Right-click also pastes in the console host, but a click is judged by what it lands on.
_PASTE_CHORDS = (frozenset({"ctrl", "v"}), frozenset({"shift", "insert"}), frozenset({"ctrl", "shift", "v"}))


def pastes(keys: Iterable[str]) -> bool:
    down = frozenset(base_modifier(k) or k for k in keys)
    return any(chord <= down for chord in _PASTE_CHORDS)


# --------------------------------------------------------------------------- "copy" means only copy

# A request to copy ("copy the install command", "انسخ الأمر"), in the languages Voxling speaks.
_COPY_WORDS = re.compile(
    r"\b(?:copy|copies|copying|kopieer|kopieren|kopiëren|copie|copier|copiez|copia|copiar|copiame|cópialo)\b|"
    r"(?:^|\s)(?:ا?نسخ|انسخه|انسخها|انسخي|نسخ)(?:\s|$)", re.I)
# Words that ask for more than a copy: to put the text somewhere, or to run it.
_BEYOND_COPY = re.compile(
    r"\b(?:paste|pasting|type|typing|run|execute|insert|write|send|launch|plak|typ|voer|colle|coller|collez|"
    r"tape|tapez|exécute|exécuter|pega|pegar|pégalo|escribe|ejecuta|ejecutar|"
    r"(?:in|into) (?:the |a |my )?(?:terminal|powershell|cmd|command prompt|console|notepad|word|chat))\b|"
    r"(?:^|\s)[وف]?(?:الصق|الصقه|الصقها|اكتب|اكتبه|شغل|شغله|نفذ|نفذه)(?:\s|$)", re.I)


def asks_only_to_copy(request: str) -> bool:
    """Does the user's request ask only to copy something ("copy the Grok Build install command for
    PowerShell")? Then Voxling copies (clipboard.set) and never types or pastes it anywhere."""
    text = " ".join(unicodedata.normalize("NFKC", request or "").split())
    if not text or not _COPY_WORDS.search(text):
        return False
    return not _BEYOND_COPY.search(text)


COPY_ONLY_REFUSAL = N_("You asked only to copy it, so Voxling does not type or paste it anywhere. "
                       "Ask again to paste or run it.")  # tr: why Voxling stopped before typing after a request to copy


def _install_typed(recent_text: str, text: str) -> InstallScript | None:
    """The official install line that typing ``text`` makes the current line, or None. Read on the whole
    line (what was typed before it too), so nothing typed earlier rides along with it."""
    line = (_current_line(recent_text) + (text or "")).rstrip("\r\n")
    if "\n" in line or "\r" in line:
        return None
    script = install_script(line)
    return script if script is not None and script.official else None


def _is_chat(window: WindowInfo | None) -> bool:
    app = _app(window)
    if app in CHAT_APPS:
        return True
    return window is not None and app in BROWSERS and _WEB_CHAT.search(window.title.lower()) is not None


def _is_mail(window: WindowInfo | None) -> bool:
    app = _app(window)
    if app in MAIL_APPS:
        return True
    return window is not None and app in BROWSERS and _WEB_MAIL.search(window.title.lower()) is not None


def _short(text: str, limit: int = 40) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit].rstrip() + "\u2026"


# --------------------------------------------------------------------------- an Enter that sends

# In a chat app and in a mail app, Enter after typed text is asked about, as it always was: it may send what was
# typed, ring someone, make a channel, or press whatever has the focus. One thing changed after 24 Dec 2026, when
# "Press Enter?" was asked twice in the event form of Teams' calendar: there is no question where the control with
# the keyboard is *positively* a text box whose Enter sends nothing. That is a search box, a recipients line, a
# subject, a calendar form's own title, place, time and attendees boxes, and in a mail app the mail's own text. A
# text box is one of these only when every word of its name is a known one: a chat's name inside the name of its
# message box ("Message to #job-search", "Type to Wedding Guests") makes nothing harmless, and "Invite someone",
# "Channel name", "Add people", a status or a topic are asked about. A row, a link or a button is asked about too
# (Enter presses it). Whatever cannot be told is asked about.
HARMLESS, MESSAGE, UNKNOWN = "harmless", "message", "unknown"
_TEXT_BOXES = frozenset({"field", "combobox"})
_MESSAGE_LEAD = re.compile(
    r"^(?:(?:type|write|send|enter|add|leave|post|start)\s+(?:(?:a|an|your|new|the)\s+)*"
    r"(?:message|reply|comment|post|conversation)\b|(?:message|msg|reply|comment|post|say)\b|"
    r"(?:type|write|send|talk|chat)\s+(?:to|with)\b|aa$)")
_MESSAGE_BOX = re.compile(
    r"\b(?:messages?|msg|reply|replies|comment|post|mensajes?|respuesta|responder|comentario|publicacion|reponse|"
    r"repondre|commentaire|publication|bericht|berichten|antwoord|antwoorden|reactie|reageer|opmerking|nachricht|"
    r"antwort|antworten|kommentar)\b|(?<!\w)(?:رساله|رسالة|رسائل|رد|تعليق|منشور)(?!\w)")
_SEARCH_LEAD = re.compile(
    r"^(?:search|find|filter|look for|go to|jump to|buscar|busqueda|filtrar|rechercher|recherche|filtrer|zoek|zoeken|"
    r"filteren|suche|suchen|durchsuchen)\b|^(?:بحث|ابحث|البحث|تصفيه|تصفية)(?!\w)")
# A search box that also does something: "Search or start new chat", "Search for people to invite".
_SEARCH_ACTS = re.compile(
    r"\b(?:invite|call|dial|ring|add|start|create|new|join|send|share|ask|invitar|llamar|agregar|anadir|inviter|"
    r"appeler|ajouter|uitnodigen|bellen|toevoegen|einladen|anrufen|hinzufugen)\b|(?<!\w)(?:دعوة|اتصال|اضافة|اضافه)(?!\w)")


def _words(text: str) -> frozenset[str]:
    return frozenset(_fold(w) for w in text.split())


# The words of a harmless box's name. ``_BOX_NOUNS`` say which box it is (a name needs one of them); ``_BOX_FILL``
# say nothing by themselves ("Add a", "for this event", "required"); ``_BOX_PEOPLE`` name the people of an event only
# next to "required" or "optional" (alone, "participants" may be the people of a call).
_BOX_NOUNS = _words(
    "title subject location place where room attendees attendee guests guest date time start starts end ends when "
    "duration repeat repeats recurrence description details agenda timezone zone reminder "
    "titulo asunto ubicacion lugar sala asistentes asistente invitados invitado fecha hora inicio fin duracion "
    "repetir repeticion descripcion detalles "
    "titre objet lieu emplacement salle invites heure debut duree repeter repetition "
    "titel onderwerp locatie plaats ruimte genodigden genodigde gasten gast datum tijd begintijd eindtijd begindatum "
    "einddatum begin einde duur herhalen herhaling beschrijving "
    "betreff ort raum uhrzeit zeit beginn ende startzeit endzeit dauer wiederholen wiederholung beschreibung "
    "عنوان العنوان موضوع الموضوع موقع الموقع مكان المكان مدعوين المدعوين المدعوون ضيوف الضيوف حضور الحضور تاريخ "
    "التاريخ وقت الوقت بداية بدايه البداية نهاية نهايه النهاية البدء الانتهاء مدة المدة تكرار التكرار وصف الوصف "
    "تفاصيل التفاصيل")
_BOX_FILL = _words(
    "a an the your this new for of or and to in on at add enter type choose select pick set edit here event events "
    "meeting meetings appointment calendar required optional invite am pm all day box field "
    "un una el la los las de del para o y este esta nuevo nueva agregar anadir elegir seleccionar escribir escriba "
    "introducir introduzca evento reunion cita calendario obligatorio obligatorios opcional opcionales requerido "
    "requeridos invitar aqui "
    "une le les des du d pour ou et cet cette nouveau nouvelle nouvel ajouter ajoutez choisir selectionner saisir "
    "saisissez entrer entrez evenement rendez vous calendrier obligatoire obligatoires facultatif facultatifs "
    "inviter ici "
    "een het voor of en dit deze nieuw nieuwe toevoegen voeg toe kies kiezen selecteer selecteren typ voer "
    "gebeurtenis vergadering afspraak vereist vereiste verplicht verplichte optioneel optionele uitnodigen hier "
    "ein eine einen der die das fur oder und neu neue neues neuen hinzufugen auswahlen eingeben termin besprechung "
    "ereignis kalender erforderlich erforderliche optionale einladen "
    "اضافة اضافه اضف ادخل اختر ل الى او و هذا هذه جديد جديدة حدث الحدث اجتماع الاجتماع التقويم مطلوب المطلوبين "
    "المطلوبون اختياري الاختياريين الاختياريون دعوة هنا")
_BOX_PEOPLE = _words("participants participant participantes participante deelnemers deelnemer teilnehmer مشاركين "
                     "المشاركين المشاركون")
_BOX_NEEDED = _words("required optional obligatorio obligatorios opcional opcionales requerido requeridos obligatoire "
                     "obligatoires facultatif facultatifs vereist vereiste verplicht verplichte optioneel optionele "
                     "erforderlich erforderliche optionale مطلوب المطلوبين المطلوبون اختياري الاختياريين الاختياريون")
_TO_LINES = _words("to cc bcc para cco cci aan")
_TO_FILL = _words("recipients recipient line field box")
# A mail's own text, in a mail app: "Message body", "Page 1 content" (a mail written in Word's editor).
_BODY_NOUNS = _words("body cuerpo corps berichttekst hoofdtekst nachrichtentext textkorper نص")
_BODY_FILL = _words("message email mail e text editor compose rich area page content del mensaje correo du de "
                    "courriel tekst van het bericht nachricht الرسالة البريد")
_TO_WHOM = re.compile(r"^(?:message\s+(?:to\s+)?(?=[#@\w])(?!in\b|here\b)|(?:reply|type|write|chat|talk|send(?:\s+a\s+message)?)"
                      r"\s+(?:to|with)\s+)(?P<who>.+)$", re.I)


def enter_box(element: Element | None, *, mail: bool = False) -> str:
    """What a plain Enter does in the control that has the keyboard, in a chat window (``mail``: in a mail app):
    ``HARMLESS`` only for a text box that is positively one whose Enter sends nothing, ``MESSAGE`` for a box that
    takes a message and for whatever has no name to tell by, ``UNKNOWN`` for everything else."""
    if element is None:
        return MESSAGE
    name = re.sub(r"\([^)]*\)", " ", re.split(r",\s*press\b", _fold(element.name or ""))[0])
    words = re.findall(r"[^\W\d_]+", name)
    name = " ".join(name.split())
    if not words:
        return MESSAGE
    known = frozenset(words)
    if mail and element.role in _TEXT_BOXES | {"document"} and known <= _BODY_NOUNS | _BODY_FILL and (
            known & _BODY_NOUNS or {"page", "content"} <= known):
        return HARMLESS
    if element.role not in _TEXT_BOXES | {"document"}:
        return UNKNOWN  # a row, a link, a button: Enter presses it
    if _MESSAGE_LEAD.match(name):
        return MESSAGE
    if element.role in _TEXT_BOXES and _SEARCH_LEAD.match(name):
        return UNKNOWN if _SEARCH_ACTS.search(name) else HARMLESS
    if _MESSAGE_BOX.search(name):
        return MESSAGE
    if element.role not in _TEXT_BOXES or element.secure:
        return UNKNOWN
    if words[0] in _TO_LINES and known <= _TO_LINES | _TO_FILL:
        return HARMLESS
    people = known & _BOX_PEOPLE
    if known <= _BOX_NOUNS | _BOX_FILL | _BOX_PEOPLE and (known & _BOX_NOUNS or people) and (
            not people or known & _BOX_NEEDED):
        return HARMLESS
    return UNKNOWN


def _enter_window(window: WindowInfo | None) -> str:
    """The kind of window whose plain Enter is asked about after typed text: "chat", "mail" (a mail app; a mail
    page in a browser is asked about at its send shortcut only, as before), or ""."""
    if _is_chat(window):
        return "chat"
    return "mail" if _app(window) in MAIL_APPS else ""


def unsent_after_enter(window: WindowInfo | None, element: Element | None, keys: Iterable[str] = ()) -> bool:
    """After this Enter (or this line break in typed text) went through: is what Voxling typed before it still
    unsent? Yes in a chat or mail window when the Enter landed anywhere but in a message box: it picked a search
    result, a mention or a recipient, and the message typed earlier is still there for the next Enter to send. The
    executor keeps its note of the typed text then, so that the next Enter is asked about."""
    where = _enter_window(window)
    held = {base_modifier(k) or k for k in keys}
    if not where or held & {"ctrl", "alt", "win"}:
        return False
    if "shift" in held:
        return True  # Shift+Enter is a new line in the message: nothing went out
    return enter_box(element, mail=where == "mail") != MESSAGE


def chat_name(element: Element | None) -> str:
    """Who a message typed here goes to, as its own message box says it ("Message to #general", "Reply to Sam
    Lee"); "" when the box does not say. A window's title is no proof of it: the question names the window then."""
    own = " ".join(str(element.name or "").split()) if element is not None else ""
    found = _TO_WHOM.match(own)
    who = found.group("who").strip(" .\u2026:") if found else ""
    return _short(who, 60) if who else ""


def _enter_asks(where: str, kind: str, window: WindowInfo | None, element: Element | None, reason: str) -> Verdict:
    """The question before an Enter that may send: what will happen, and to whom or where."""
    title = _short((window.title if window is not None else "") or _app(window), 60)
    name = _short(str(element.name or ""), 60) if element is not None else ""
    if kind == UNKNOWN and name:
        return Verdict("confirm", _ENTER_UNKNOWN, "send", ask=fmt('Press Enter on "{what}"', what=name))  # tr: a question's title: may Voxling press Enter? {what} is the name of the control that has the keyboard
    if kind == UNKNOWN or (where == "mail" and not name):
        reason = _ENTER_UNKNOWN
    if where == "mail" and not name:
        return _sends_mail(window, reason)
    who = chat_name(element) if kind == MESSAGE else ""
    if who:
        ask = fmt('Send the message to "{who}"', who=who)  # tr: a question's title: may Voxling send the chat message it typed? {who} is the chat's name on the screen
    elif title:
        ask = fmt('Send the message in "{window}"', window=title)  # tr: a question's title: may Voxling send the chat message it typed? {window} is the window's title
    else:
        ask = N_("Send the message")  # tr: a question's title: may Voxling send the chat message it typed?
    return Verdict("confirm", reason, "send", ask=ask)


def _sends_mail(window: WindowInfo | None, reason: str) -> Verdict:
    title = _short((window.title if window is not None else "") or _app(window), 60)
    ask = fmt('Send the email in "{window}"', window=title) if title else N_("Send the email")  # tr: a question's title: may Voxling send the email that is open? {window} is the window's title
    return Verdict("confirm", reason, "send", ask=ask)


_ENTER_UNKNOWN = N_("Voxling typed in this window and cannot tell what Enter does here: it may send what was typed, "
                    "or do something other people see.")


# --------------------------------------------------------------------------- what open would start

# Link types opened without asking: web pages, a new email, Windows Settings, the Store and the
# screen snip (what "open settings" or "open snipping tool" resolves to). Any other link type is
# handled by some other app, so Voxling asks first.
SAFE_SCHEMES = frozenset({"http", "https", "mailto", "ms-settings", "ms-windows-store", "ms-screenclip"})
# Link types that have been used to run or fetch code (Follina's ms-msdt, search-ms, ...): refused.
DANGEROUS_SCHEMES = frozenset({
    "ms-msdt", "search-ms", "search", "ms-officecmd", "ms-appinstaller", "javascript", "vbscript", "jscript",
    "hcp", "its", "ms-its", "mk", "mhtml", "ms-cxh", "ms-cxh-full", "ms-search", "res",
})
_SCHEME_TARGET = re.compile(r"([a-z][a-z0-9+.\-]{1,31}):(.*)", re.S)
# Store apps whose id shows they are a shell: Windows Terminal, PowerShell, the Linux distributions.
_SHELL_APP_IDS = ("windowsterminal", "powershell", "canonicalgrouplimited", "ubuntu", "debian", "kalilinux",
                  "opensuse", "wsl")


def _bare(target: str) -> str:
    return (target or "").strip().strip("\"'").strip()


def _scheme(target: str, *, strict: bool = False) -> str:
    """The link type of an open target ("ms-msdt"), or "" for a name, a path or host:port.

    ``strict`` reads "ms-msdt:/id x" as a link too (whitespace after the start of the link,
    which a looser reader or a later step might still hand to Windows as one); only a space right
    after the colon ("Word: report") still makes it a name."""
    t = _bare(target)
    m = _SCHEME_TARGET.fullmatch(t.lower())
    if not m:
        return ""
    scheme, rest = m.group(1), m.group(2)
    if re.fullmatch(r"\d+(?:/\S*)?", rest):
        return ""  # localhost:3000
    if re.search(r"\s", t) and scheme not in ("http", "https", "mailto") and not (strict and rest[:1].strip()):
        return ""  # "Word: report" is a name, as the shell reads it
    return scheme


def opens_remote(target: str) -> bool:
    """True for a target on another computer (\\\\server\\share, file://server/...): only touching it
    sends the user's Windows sign-in to that computer, so nothing looks it up before the user's yes."""
    t = os.path.expandvars(_bare(target)).replace("\\", "/")
    if t.lower().startswith("file:"):
        rest = t[5:]
        if not rest.startswith("//"):
            return False  # file:C:/x
        rest = rest[2:]
        if rest.startswith("/"):
            return rest.startswith("//")  # file:///C:/x is local; file:////server/x is not
        host = rest.split("/", 1)[0].lower()
        return host not in ("", "localhost", "127.0.0.1")
    return t.startswith("//")


def _open_verdict(target: str) -> Verdict | None:
    """What opening the target as written means: a shell, a program file, another computer or a link type."""
    name = _short(target)
    # A refused link type first: "ms-msdt:/cmd" names cmd and "javascript:x/a.js" ends in a script,
    # and either "asks" would let it through once confirmations are off.
    if _scheme(target, strict=True) in DANGEROUS_SCHEMES:
        return Verdict("deny", fmt(_REFUSALS["open"], reason=marked(_DENY_REASONS["link"])), "system")
    if _starts_shell_or_tool(target):
        return Verdict("confirm", fmt('"{name}" opens a command shell or a system tool, so Voxling asks first.',
                                      name=name), "system")
    if _opens_program_file(target) or _opens_program_file(os.path.expandvars(_bare(target))):
        return Verdict("confirm", fmt('"{name}" is a program or script file, and opening it runs it.', name=name),
                       "system")
    if opens_remote(target):
        return Verdict("confirm", fmt('"{name}" is on another computer or a network share, so Voxling asks first.',
                                      name=name), "system")
    scheme = _scheme(target)
    if scheme in DANGEROUS_SCHEMES:
        return Verdict("deny", fmt(_REFUSALS["open"], reason=marked(_DENY_REASONS["link"])), "system")
    if scheme and scheme not in SAFE_SCHEMES and scheme != "file":
        return Verdict("confirm", fmt('"{name}" is a link that another app opens, so Voxling asks first.', name=name),
                       "system")
    return None


def _resolved_verdict(resolved: tuple[str, ...], link: str) -> Verdict | None:
    """What the shell found for an open target, read like the target itself: "Command Prompt" that
    resolves to cmd.exe, a Start Menu shortcut whose target is powershell.exe, ms-msdt: from a name."""
    kind, value, display = (tuple(str(part or "") for part in resolved) + ("", "", ""))[:3]
    if kind in ("url", "uri"):
        return _open_verdict(value)
    stems = {ntpath.splitext(ntpath.basename(p))[0].lower() for p in (value, link) if p and kind != "aumid"}
    tool = bool(stems & SHELLS_AND_SYSTEM_TOOLS) or any(_tool_phrase(s) for s in stems | {display})
    if kind == "aumid":
        tool = tool or any(tag in value.lower() for tag in _SHELL_APP_IDS)
    if tool:
        return Verdict("confirm", fmt('"{name}" opens a command shell or a system tool, so Voxling asks first.',
                                      name=_short(display or value)), "system")
    # A shortcut to a script (not to a program) runs that script.
    script_link = bool(link) and _RUNNABLE.search(link.lower()) is not None \
        and not link.lower().endswith((".exe", ".com"))
    if script_link or (kind == "path" and _opens_program_file(value)):
        return Verdict("confirm", fmt('"{name}" is a program or script file, and opening it runs it.',
                                      name=_short(display or value)), "system")
    return None


# --------------------------------------------------------------------------- a double-click or Enter that opens a file

# What a step opens: a program or script; an installer; a folder, a file that opens in its app, or an installed app.
RUNS, INSTALLER, PLAIN = "runs", "installer", "plain"
_LOOSE_FOLDER = re.compile(r"\\(?:downloads|temp|tmp|inetcache|temporary internet files)\\", re.I)
_PLAIN_ARGUMENTS = re.compile(r"""\s*(?:--profile-directory=(?:"[\w ]*"|\w+)|"--profile-directory=[\w ]*")?\s*""")


def _program_path(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(os.path.expandvars(str(path or "").strip().strip('"'))))


def shortcut_opens(name: str, link: str, target: str, arguments: str = "", *, by_name: tuple[str, str] | None = None,
                   programs: tuple[str, ...] = ()) -> str | None:
    """What opening the shortcut file ``link`` (shown as ``name``) starts, from what it points to.

    An installed app is ``PLAIN``: ``open`` with its name starts the same thing without a question. It is one when that
    is so (``by_name``: the program and arguments that name starts), or when it is a program in ``programs``, the folders
    only an administrator can write to, started with nothing that says what to run or load. A shell, a script, an
    installer, a program anywhere else and one in Downloads or a temp folder are not; None: it cannot be told."""
    if not str(target or "").strip() or opens_remote(target):
        return None
    if _resolved_verdict(("shortcut", link, name), target) is not None:
        return RUNS
    if _allow_all.installs(ntpath.basename(target)):
        return INSTALLER
    path = _program_path(target)
    if not path.endswith((".exe", ".com")):
        return RUNS if runs_when_opened(path) else PLAIN
    if _LOOSE_FOLDER.search(path) or not ntpath.isabs(path):
        return RUNS
    if by_name and by_name[0] and (_program_path(by_name[0]), by_name[1].strip()) == (path, str(arguments or "").strip()):
        return PLAIN
    inside = any(p and path.startswith(_program_path(p) + "\\") for p in programs)
    return PLAIN if inside and _PLAIN_ARGUMENTS.fullmatch(str(arguments or "")) else RUNS


_ROWS = frozenset({"row", "cell"})
_OPENS_ONE = re.compile(r"[\\/]|^[a-z]:|^%[^%]+%", re.I)  # a typed line that is a path, not a name to search for
# The menu and toolbar items of a file manager that open what is selected, and those that always run it.
_OPEN_CAPTIONS = frozenset({"open", "abrir", "ouvrir", "openen", "offnen", "فتح", "apri"})
_RUN_CAPTIONS = re.compile(
    r"^(?:run as (?:administrator|a different user)|run with powershell|run|install|merge|"
    r"ejecutar(?: como administrador| con powershell)?|instalar|combinar|"
    r"executer(?: en tant qu.?administrateur| avec powershell)?|installer|fusionner|"
    r"(?:als administrator )?uitvoeren(?: als administrator| met powershell)?|installeren|samenvoegen|"
    r"تشغيل(?: كمسوول| باستخدام powershell)?|تثبيت|دمج)$")
_OPEN_ROW_UNKNOWN = N_('Voxling cannot tell whether "{name}" is a program, which would run when opened, so it asks first.')
_OPEN_SELECTED_RUNS = N_("What is selected here is a program or script file, and opening it runs it.")
_OPEN_SELECTED_UNKNOWN = N_("This opens what is selected here, and Voxling cannot tell whether that is a program, "
                            "which would run, so it asks first.")


@dataclass(frozen=True)
class Opening:
    """A step that opens something by where it lands, not by its words. ``how``: "row" (the item called
    ``texts[0]``), "selected" (what is selected in the window; ``texts`` the focused item), "line" (the paths or
    names typed), "named" (an item of another kind of app whose own name says it is a program), "runs" (a menu
    item that always runs what is selected)."""

    how: str
    texts: tuple[str, ...] = ()


def _item_name(element: Element) -> str:
    # In Explorer's details view the name of a file is the value of a cell called "Name".
    return str((element.value if element.role in ("field", "edit", "cell") else "") or element.name or "").strip()


def opening(cmd: Command, element: Element | None, window: WindowInfo | None, recent_text: str = "",
            held: Iterable[str] = (), terminal: bool = False) -> Opening | None:
    """What this step opens by a double-click, Enter or a menu, or None when it opens nothing that way."""
    app = _app(window)
    manager = app in FILE_MANAGERS
    starts = app in _START_SEARCH_APPS or _is_run_dialog(window)
    role = element.role if element is not None else ""
    name = _item_name(element) if element is not None else ""
    if cmd.verb in ("click", "double"):
        if cmd.button != "left":
            return None
        if role in _CONTROL_ROLES:
            return _menu_opening(element) if manager else None
        double = cmd.verb == "double" or cmd.count >= 2
        if role in _ROWS and "invoke" in element.actions and "select" not in element.actions:
            double = True  # pressing a row that cannot be selected opens it
        if not double:
            return None
        if manager:
            return Opening("row", (name,))
        return Opening("named", (name,)) if runs_when_opened(name) else None
    if cmd.verb == "type":
        if not (manager or starts) or in_terminal(window, element, terminal) or _is_search_box(element, manager):
            return None
        lines = tuple(s for s in (line.strip() for line in _submitted_lines(recent_text, cmd.text)) if s)
        return Opening("line", lines) if lines else None
    if cmd.verb not in ("press", "hold") or cmd.keys == (MOUSE,):
        return None
    keys = frozenset(base_modifier(k) or k for k in cmd.keys) | frozenset(base_modifier(k) or k for k in held)
    if "enter" not in keys or keys & {"alt", "win"} or in_terminal(window, element, terminal):
        return None
    if not (manager or starts):
        return Opening("named", (name,)) if role in _ROWS and runs_when_opened(name) else None
    if role in _CONTROL_ROLES - {"combobox"}:
        return _menu_opening(element) if manager else None
    typed = _current_line(recent_text).strip()
    box = role in ("field", "edit", "combobox")
    if manager and not box and not (element is None and _OPENS_ONE.search(typed)):
        return Opening("selected", (name,) if name else ())
    if _is_search_box(element, manager):
        return None
    lines = tuple(dict.fromkeys(s for s in (typed, str(element.value or "").strip() if box else "") if s))
    return Opening("line", lines) if lines else None


def _menu_opening(element: Element) -> Opening | None:
    caption = re.sub(r"\s+", " ", _fold(element.name or "")).strip()
    if _RUN_CAPTIONS.match(caption):
        return Opening("runs")
    return Opening("selected") if caption in _OPEN_CAPTIONS else None


def _is_search_box(element: Element | None, manager: bool) -> bool:
    """A file manager's own search box, where Enter only searches (Start's and Run's boxes start what is typed)."""
    return manager and element is not None and element.role in ("field", "edit", "combobox") and \
        _SEARCH_LEAD.match(_fold(element.name or "").strip()) is not None


def _is_run_dialog(window: WindowInfo | None) -> bool:
    return window is not None and _app(window) == "explorer" and \
        _fold(str(window.title or "")).strip() in _RUN_DIALOG_TITLES


# Why Voxling asks before pressing a control, by the risk its caption names ({label} is the caption).
_LABEL_REASONS: dict[str, str] = {
    "pay": N_('"{label}" looks like it pays for or orders something.'),  # tr: why Voxling asks first; {label} is the caption of a button
    "delete": N_('"{label}" looks like it deletes something.'),  # tr: why Voxling asks first; {label} is the caption of a button
    "send": N_('"{label}" looks like it sends or publishes something.'),  # tr: why Voxling asks first; {label} is the caption of a button
    "credentials": N_('"{label}" looks like it signs you in with what was just typed.'),  # tr: why Voxling asks first; {label} is the caption of a button
}


# --------------------------------------------------------------------------- the gate


@dataclass(frozen=True)
class _Seen:
    """What the gate knows about the moment one command runs in."""

    element: Element | None = None
    window: WindowInfo | None = None
    recent_text: str = ""
    held: frozenset[str] = frozenset()  # keys Voxling is holding down from an earlier "hold"
    resolved: tuple[str, ...] | None = None  # what an open target resolved to: (kind, value, display)
    link: str = ""  # the program a resolved Start Menu shortcut starts
    terminal: bool = False  # the focused control is a terminal's input (``terminal_reason``)
    page: tuple[Element, ...] | None = None  # the controls of the window as last read (``guest_field``)
    opens: str | None = None  # what the shell found the step's ``opening`` to be: RUNS, INSTALLER, PLAIN, or None


class SafetyGate:
    """Decides what happens to one command. Stateless apart from ``confirmations`` and ``access``.

    ``access`` (``voxling.core.access.Access``) is the user's limits on where Voxling acts: the one shared
    window and the per-app permissions of Settings > Apps. Its refusals always stand, and its "Ask
    first" always asks (it is the user's own rule, so "Ask before risky actions" off does not skip it)."""

    def __init__(self, confirmations: bool = True, access: object | None = None, allow_all: bool = False):
        self.confirmations = confirmations
        self.access = access
        self.allow_all = allow_all  # Allow everything is on (core.allow_all): skip all but protected questions

    def check(
        self,
        cmd: Command,
        *,
        mode: str,
        element: Element | None = None,
        window: WindowInfo | None = None,
        recent_text: str = "",
        held: Iterable[str] = (),
        resolved: tuple[str, ...] | None = None,
        link: str = "",
        point: tuple[int, int] | None = None,
        target: WindowInfo | None = None,
        terminal: bool = False,
        page: Iterable[Element] | None = None,
        opens: str | None = None,
    ) -> Verdict:
        """The verdict for ``cmd``.

        ``element`` is the element the command targets (``#N``, the one under
        its coordinates or under the pointer, or the focused element for a plain
        ``type`` or an Enter) when known; ``window`` is the window it would act
        in; ``recent_text`` is the text Voxling has typed so far in this task,
        newest last, so that Enter after typing a message can be asked about.
        ``held`` are the keys Voxling is still holding from an earlier ``hold``:
        ``hold win`` then ``press r`` is Win+R. For ``open``, ``resolved`` is
        what the shell found for the target (``(kind, value, display)``) and
        ``link`` the program a shortcut it found starts: the gate judges what
        would really start, not only the words. ``point`` is the screen point a pointer verb lands
        on and ``target`` the window under it, for the user's limits (``access``). ``terminal``: the focused
        control is a terminal's input, such as an editor's or the Claude app's built-in terminal (the UIA
        side reads it, ``terminal_reason``): typing, pasting and Enter there ask, Allow everything or not.
        ``page``: the controls of the window as last read, for the rules about a calendar's guests (``guest_field``):
        no guest is typed or picked on an event's page, and a page that holds one no card named is not saved.
        ``opens``: for a step that opens something by a double-click or Enter (``opening``), whether the files
        there say it is a program (``RUNS``) or not (``PLAIN``); None, cannot tell, asks.
        """
        seen = _Seen(element, window, recent_text or "",
                     frozenset(base_modifier(k) or k for k in (held or ()) if k != MOUSE),
                     tuple(resolved) if resolved else None, link or "", bool(terminal),
                     tuple(page) if page is not None else None, opens)
        verdict = self._assess(cmd, mode, seen)
        if verdict.decision == "deny":
            return verdict
        limit = self._limits(cmd, mode, window, point, target)
        if limit is not None and limit.decision == "deny":
            return limit
        if self.allow_all and mode in ("background", "drive") and cmd.acts and cmd.verb != "do":
            verdict = self._allow_all(cmd, verdict, seen, target)
        elif verdict.decision == "confirm" and mode == "dry-run":
            verdict = Verdict("allow", verdict.reason, verdict.risk)  # Practice: nothing really happens
        elif verdict.decision == "confirm" and not self.confirmations:
            verdict = self._confirmations_off(cmd, verdict, seen, target)
        if mode in ("background", "drive") and cmd.acts and cmd.verb != "do":
            # Saving or sending an event to guests that no guest card covered: asked under every setting, Allow
            # everything and "Ask before risky actions" off too. Never refused, never silent (``guest_field.question``).
            guests = _guest_field.question(cmd, seen.element, window, seen.page, seen.held)
            if guests is not None:
                reason = join(guests[1], verdict.reason) if verdict.decision == "confirm" else guests[1]
                verdict = Verdict("confirm", reason, "", ask=guests[0])
        if limit is not None and limit.decision == "confirm" and mode != "dry-run":
            if verdict.decision == "confirm":
                return Verdict("confirm", join(limit.reason, verdict.reason), verdict.risk or limit.risk, ask=verdict.ask)
            return limit
        return verdict

    # ------------------------------------------------------------------ Allow everything

    def _allow_all(self, cmd: Command, verdict: Verdict, seen: _Seen, target: WindowInfo | None) -> Verdict:
        """Allow everything: an ordinary question is skipped (``waived``); a protected one still asks, and so
        does acting in a protected place that would otherwise not have asked at all."""
        if verdict.decision == "confirm":
            category = self._protected(cmd, verdict, seen, target)
            if category:
                return Verdict("confirm", _allow_all.note(category, verdict.reason), verdict.risk or _RISK_OF[category])
            return Verdict("allow", verdict.reason, verdict.risk, waived=True)
        category = self._protected_area(cmd, seen, target)
        if category:
            return Verdict("confirm", _allow_all.note(category), _RISK_OF[category])
        return verdict

    def _confirmations_off(self, cmd: Command, verdict: Verdict, seen: _Seen, target: WindowInfo | None) -> Verdict:
        """ "Ask before risky actions" off: an ordinary question is skipped; a protected one (money, passwords,
        personal data leaving the PC, security, unclear) still asks, as with Allow everything."""
        try:
            category = self._protected(cmd, verdict, seen, target)
        except Exception:  # a check that fails asks
            category = _allow_all.UNCLEAR
        if category:
            return Verdict("confirm", _allow_all.note(category, verdict.reason, confirmations_off=True),
                           verdict.risk or _RISK_OF[category])
        return Verdict("allow", verdict.reason, verdict.risk)

    def _protected(self, cmd: Command, verdict: Verdict, seen: _Seen, target: WindowInfo | None) -> str:
        """The protected area of a step the gate would ask about, or "" when Allow everything skips it."""
        risk = verdict.risk
        if cmd.verb == "type" and types_into_shell(seen.window, seen.element, seen.terminal) and \
                _install_typed(seen.recent_text, cmd.text) is not None:
            return _allow_all.SECURITY  # download-and-run: Allow everything still asks
        if self._runs_in_terminal(cmd, seen):
            return _allow_all.SECURITY  # typing, pasting or Enter in a terminal runs commands: always asks
        if risk == "pay":
            return _allow_all.MONEY
        if risk == "credentials":
            return _allow_all.CREDENTIALS
        area = self._protected_area(cmd, seen, target)
        if area:
            return area
        if risk == "delete":
            # Shift+Delete and delete commands skip the Recycle Bin; the file managers' Delete key does not.
            return _allow_all.SECURITY if str(verdict.reason) in _PERMANENT_DELETES else ""
        if risk == "send":
            # An ordinary message goes; one with card numbers, keys or identity papers in it still asks.
            return _allow_all.text_category(seen.recent_text + "\n" + (cmd.text or ""))
        if risk == "system":
            if cmd.verb == "open" and opens_remote(cmd.text):
                return _allow_all.CREDENTIALS  # opening a share sends your Windows sign-in to that computer
            found = opening(cmd, seen.element, seen.window, seen.recent_text, seen.held, seen.terminal)
            targets = [cmd.text] if cmd.verb == "open" else list(found.texts) if found is not None else []
            return _allow_all.INSTALLS if seen.opens == INSTALLER or any(_allow_all.installs(t) for t in targets) else ""
        return _allow_all.UNCLEAR

    def _protected_area(self, cmd: Command, seen: _Seen, target: WindowInfo | None) -> str:
        """The protected area an acting command lands in: the window (a password manager, a banking app, a
        payment or sign-in page, Windows Security...), the control (a password field, "Pay now", "Upload",
        "Firewall"), what it types (a card number, a key, identity papers) or what it opens."""
        verb = cmd.verb
        if verb == "open":
            found = _allow_all.open_category(cmd.text)
            if not found and not opens_remote(cmd.text) and re.search(r"[\\/%]|\s-|\.[a-z]", cmd.text, re.I) and _scheme(cmd.text) not in ("http", "https"):
                found = _allow_all.command_category(cmd.text)  # a command line ("cmd /c del ..."), not an app's name
            if not found and seen.resolved:
                kind, value, display = (tuple(str(p or "") for p in seen.resolved) + ("", "", ""))[:3]
                found = (_allow_all.open_category(value) or _allow_all.open_category(display)
                         or _allow_all.open_category(seen.link))
            return found
        if verb not in _AREA_VERBS:
            return ""
        found = self._run_line_category(cmd, seen)
        if found:
            return found
        for window in (seen.window, target):
            found = _allow_all.window_category(window)
            if found:
                return found
        pointer = verb not in ("hold", "release") or cmd.keys == (MOUSE,)
        element = seen.element
        if element is not None and pointer:
            if element.secure:
                return _allow_all.CREDENTIALS
            if element.role == "link" and element.value:
                found = _allow_all.url_category(element.value)  # a browser's link: its address is its value
                if found:
                    return found
            folded = _fold(element.name or "")
            if element.role in _CONTROL_ROLES or element.role in _FIELD_ROLES or \
                    len(folded.split()) <= _SHORT_LABEL_WORDS:
                found = _allow_all.caption_category(element.name or "")
                if found:
                    return found
        if verb in ("click", "double") and cmd.text:
            found = _allow_all.caption_category(cmd.text)
            if found:
                return found
        if verb == "type":
            found = _allow_all.text_category(cmd.text)
            if found == _allow_all.SENSITIVE:
                # Identity papers or health details typed into Word stay on the PC; into a page, a mail or a
                # chat they can leave it.
                window = seen.window
                leaves = _app(window) in BROWSERS or _is_mail(window) or _is_chat(window)
                return found if leaves else ""
            return found
        return ""

    @staticmethod
    def _run_line_category(cmd: Command, seen: _Seen) -> str:
        """The protected area of the command line that this Enter (or a line break in typed text) submits in the Run
        dialog, Start or a file manager's address bar: judged by the rules for a command."""
        if not types_into_shell(seen.window, seen.element, seen.terminal) and _app(seen.window) not in FILE_MANAGERS:
            return ""
        lines: list[str] = []
        if cmd.verb == "type":
            lines = _submitted_lines(seen.recent_text, cmd.text)
        elif cmd.verb in ("press", "hold") and "enter" in {base_modifier(k) or k for k in cmd.keys} | seen.held:
            lines = [_current_line(seen.recent_text)]
            if seen.element is not None and seen.element.role in ("field", "edit", "combobox"):
                lines.append(str(seen.element.value or ""))
        return next(filter(None, (_allow_all.command_category(line) for line in lines)), "")

    @staticmethod
    def _runs_in_terminal(cmd: Command, seen: _Seen) -> bool:
        """Typing, pasting, or Enter in a terminal: the steps that put a command line in and run it."""
        if not in_terminal(seen.window, seen.element, seen.terminal):
            return False
        if cmd.verb == "type":
            return True
        if cmd.verb in ("press", "hold") and cmd.keys != (MOUSE,):
            keys = frozenset(base_modifier(k) or k for k in cmd.keys) | seen.held
            return "enter" in keys or pastes(keys)
        return False

    def _limits(self, cmd: Command, mode: str, window: WindowInfo | None, point: tuple[int, int] | None,
                target: WindowInfo | None) -> Verdict | None:
        """The user's own limits (one shared window, Settings > Apps) for an acting command."""
        access = self.access
        if access is None or not cmd.acts or cmd.verb in ("do", "move") or mode not in MODES or mode == "guide":
            return None
        return access.judge_command(cmd.verb, window=window, point=point, target=target, text=cmd.text)  # type: ignore[attr-defined]

    def check_skill(self, name: str, args: object, *, mode: str = "background") -> Verdict:
        """The user's limits for one background skill call (the skill runner asks this before the
        skill's own risk): refused outside the shared window or in a blocked app, asked first in an
        app set to "Ask first"."""
        access = self.access
        if access is None or mode == "guide":
            return _ALLOW
        verdict = access.judge_skill(name, args)  # type: ignore[attr-defined]
        if verdict is None:
            return _ALLOW
        if verdict.decision == "confirm" and mode == "dry-run":
            return Verdict("allow", verdict.reason, verdict.risk)
        return verdict

    def _assess(self, cmd: Command, mode: str, seen: _Seen) -> Verdict:
        if not cmd.acts:
            return _ALLOW
        if cmd.verb == "do":
            # A background skill: the SkillRunner applies the skill's own risk (deny, confirm, safe)
            # and the mode (Practice describes, Show me how refuses), with its own confirmations.
            return _ALLOW
        if mode not in MODES:
            return Verdict("deny", fmt('Voxling does not know the mode "{mode}", so it will not act.', mode=_short(str(mode), 20)),
                           "system")
        if mode == "guide":
            return Verdict("deny", N_("In \"Show me how\", Voxling only shows you where things are; it never clicks or types."))
        window = seen.window
        if window is not None and window.own:
            return Verdict("deny", N_("Voxling does not act on its own windows."))
        if window is not None and window.elevated:
            return Verdict("deny", N_("This window runs as administrator, so Voxling cannot and will not control it."),
                           "system")
        # Guests are invited only by the event skill and the Yes button of its card: refused here, under every setting.
        guest = _guest_field.refusal(cmd, seen.element, window, seen.page, seen.held)
        if guest:
            return Verdict("deny", guest, "send")
        # move and scroll change nothing by themselves; what follows them (a click, a held button let
        # go, Enter on the focused control) is judged by the element it lands on. focus #N is judged
        # as a click: with the mouse (Drive, or the fallback from the background) it is one.
        check = {"type": self._type, "open": self._open, "press": self._press, "hold": self._hold,
                 "release": self._hold, "click": self._click, "double": self._click, "drag": self._click,
                 "focus": self._click}.get(cmd.verb)
        verdict = check(cmd, seen) if check else _ALLOW
        return self._opening(cmd, seen) or verdict if verdict.decision == "allow" else verdict

    def _opening(self, cmd: Command, seen: _Seen) -> Verdict | None:
        """A double-click, Enter or "Open" that starts a program, or that may: judged like ``open`` with its path, and
        a shortcut like ``open`` with the app's name (``shortcut_opens``)."""
        found = opening(cmd, seen.element, seen.window, seen.recent_text, seen.held, seen.terminal)
        if found is None:
            return None
        name = _short(found.texts[0]) if found.texts else ""
        runs = fmt('"{name}" is a program or script file, and opening it runs it.', name=name)
        app = _app(seen.window)
        if found.how == "runs":
            return Verdict("confirm", _OPEN_SELECTED_RUNS, "system")
        if found.how == "named":
            return Verdict("confirm", runs, "system")
        if found.how == "line":
            for line in found.texts:
                verdict = self._open(Command("open", raw="open", text=line), _Seen())
                if verdict.decision != "allow":
                    return verdict
            path = next((t for t in found.texts if _OPENS_ONE.search(t) and not _scheme(t)), "")
            bare = app in FILE_MANAGERS and not _is_run_dialog(seen.window) and \
                any(runs_when_opened(t) for t in found.texts)  # a file of the folder shown
            if seen.opens in (RUNS, INSTALLER) or bare or any(_OPENS_ONE.search(t) and runs_when_opened(t) for t in found.texts):
                return Verdict("confirm", runs, "system")
            if path and seen.opens is None:
                return Verdict("confirm", fmt(_OPEN_ROW_UNKNOWN, name=_short(path)), "system")
            return None
        if seen.opens == PLAIN:
            return None
        shown = found.texts[0] if found.texts else ""
        if seen.opens is None and shown and app != "explorer" and _DOC_EXTENSION.search(shown):
            return None  # the other file managers show the real extension; Explorer hides it
        if found.how == "selected":
            return Verdict("confirm", _OPEN_SELECTED_RUNS if seen.opens in (RUNS, INSTALLER) else _OPEN_SELECTED_UNKNOWN, "system")
        if seen.opens in (RUNS, INSTALLER) or runs_when_opened(shown):
            return Verdict("confirm", runs, "system")
        return Verdict("confirm", fmt(_OPEN_ROW_UNKNOWN, name=name), "system")

    def _label(self, cmd: Command, element: Element | None, recent_text: str) -> Verdict | None:
        """Confirm acting on a control whose caption names a risk."""
        candidates = []
        if element is not None and element.name:
            candidates.append((element.name, element.role))
        if cmd.verb in ("click", "double") and cmd.text:
            candidates.append((cmd.text, "button"))  # a label carried by the command itself
        for label, role in candidates:
            risk = label_risk(label, role)
            if risk == "credentials" and not recent_text.strip():
                continue  # opening a sign-in page is not signing in
            if risk:
                return Verdict("confirm", fmt(_LABEL_REASONS[risk], label=_short(label)), risk)
        return None

    def _click(self, cmd: Command, seen: _Seen) -> Verdict:
        # A drag starts with the button going down on its first point: a tiny drag on "Send" is a click.
        return self._label(cmd, seen.element, seen.recent_text) or _ALLOW

    def _hold(self, cmd: Command, seen: _Seen) -> Verdict:
        if cmd.keys == (MOUSE,):
            # hold mouse / release mouse under the pointer is a click in two halves.
            return self._label(cmd, seen.element, seen.recent_text) or _ALLOW
        if cmd.verb == "release":
            return _ALLOW
        return self._press(cmd, seen)

    def _type(self, cmd: Command, seen: _Seen) -> Verdict:
        element, recent_text = seen.element, seen.recent_text
        if has_voxling_key(_current_line(recent_text) + cmd.text):
            return Verdict("deny", N_("This is a Voxling key. Voxling never types it anywhere."), "credentials")
        # A command's text runs only where it is typed into a shell; in Notepad, a document or a chat box
        # it is only text, so the command rules judge it only there.
        shell = types_into_shell(seen.window, element, seen.terminal)
        if shell:
            install = _install_typed(recent_text, cmd.text)
            if install is not None:
                return Verdict("confirm", install_ask(install, typing=True), "system")
        refused = _text_verdict(cmd.text, "type") if shell else None
        joined = _split_command(recent_text, cmd.text) if shell else None
        for verdict in (refused, joined):
            if verdict is not None and verdict.decision == "deny":
                return verdict
        for line in _submitted_lines(recent_text, cmd.text) if shell else ():
            # A line break in the text is an Enter: the same rules as pressing it.
            ran = _text_verdict(line, "run")
            if ran is not None and ran.decision == "deny":
                return ran
        if in_terminal(seen.window, element, seen.terminal):
            # Whatever it is, it lands on a command line: the user sees the exact text and says yes first (a
            # recursive delete says so too, and keeps its risk).
            ask = fmt(_PASTE_IN_TERMINAL if is_paste(cmd) else _TYPE_IN_TERMINAL, text=shown_text(cmd.text))
            known = next((v for v in (refused, joined) if v is not None), None)
            if known is not None:
                return Verdict("confirm", join(known.reason, ask), known.risk or "system")
            return Verdict("confirm", ask, "system")
        if looks_like_path(cmd.text) and is_mail_field(element, seen.window):
            return Verdict("deny", PATH_IN_MAIL_FIELD)
        if element is not None and element.secure:
            return Verdict("confirm", N_("This is a password field, so Voxling asks before typing into it."), "credentials")
        labelled = self._label(cmd, element, recent_text)
        if labelled is not None:
            return labelled
        for verdict in (refused, joined):
            if verdict is not None:
                return verdict
        if any(_starts_shell_or_tool(line) for line in _submitted_lines(recent_text, cmd.text)):
            return _ENTER_STARTS_TOOL
        if seen.held - {"shift"}:
            # Typed with Ctrl, Alt or Win held down, each character is a shortcut.
            for ch in dict.fromkeys(cmd.text.lower()):
                if ch.strip():
                    verdict = self._keys(seen.held | {ch}, seen)
                    if verdict.decision != "allow":
                        return verdict
        if ("\n" in cmd.text or "\r" in cmd.text) and _is_chat(seen.window):
            kind = enter_box(element)  # a line break in typed text is an Enter: the same rule as pressing it
            if kind != HARMLESS:
                return _enter_asks("chat", kind, seen.window, element,
                                   N_("This text ends with a new line, which sends the message in a chat app."))
        return _ALLOW

    def _open(self, cmd: Command, seen: _Seen) -> Verdict:
        target = cmd.text
        if "shutdown" in _program_names(target):
            return Verdict("deny", fmt(_REFUSALS["open"], reason=marked(_DENY_REASONS["power"])), "system")
        refused = _text_verdict(target, "open") or _text_verdict(os.path.expandvars(target), "open")
        if refused is not None:
            return refused
        written = _open_verdict(target)
        found = _resolved_verdict(seen.resolved, seen.link) if seen.resolved else None
        for verdict in (written, found):
            if verdict is not None and verdict.decision == "deny":
                return verdict
        return written or found or _ALLOW

    def _press(self, cmd: Command, seen: _Seen) -> Verdict:
        if cmd.keys == (MOUSE,):
            return _ALLOW
        keys = frozenset(base_modifier(k) or k for k in cmd.keys) | seen.held
        return self._keys(keys, seen)

    def _keys(self, keys: frozenset[str], seen: _Seen) -> Verdict:
        """The verdict for this set of keys going down together. Extra modifiers do not hide a
        chord: Ctrl+Shift+Enter in the Run dialog still starts the program (as administrator)."""
        window, recent_text = seen.window, seen.recent_text
        app = _app(window)
        mods = keys & {"ctrl", "alt", "win"}
        if {"win", "r"} <= keys:
            return Verdict("confirm", N_("Win+R opens the Run dialog, which can start any program, so Voxling asks first."),
                           "system")
        if {"win", "x"} <= keys:
            return Verdict("confirm", N_("Win+X opens a menu that can start a command shell or a system tool, "
                                         "so Voxling asks first."), "system")
        if "enter" in keys and _starts_shell_or_tool(_current_line(recent_text)):
            return _ENTER_STARTS_TOOL
        if "enter" in keys and types_into_shell(window, seen.element, seen.terminal):
            line = _current_line(recent_text)
            # An official install line got the user's yes when it was typed (``_type``); anything else that
            # would run a dangerous line typed so far is refused. Enter in Notepad runs nothing.
            if _install_typed(recent_text, "") is None:
                refused = _text_verdict(line, "run")
                if refused is not None and refused.decision == "deny":
                    return refused
        if in_terminal(window, seen.element, seen.terminal):
            if pastes(keys):
                return Verdict("confirm", _PASTE_KEYS_IN_TERMINAL, "system")
            if "enter" in keys and _install_typed(recent_text, "") is None:
                # Enter runs the command line: the one Voxling typed, or whatever is there already.
                line = _current_line(recent_text).strip()
                if line:
                    return Verdict("confirm", fmt(_ENTER_IN_TERMINAL, text=shown_text(line)), "system")
                return Verdict("confirm", _ENTER_IN_TERMINAL_UNKNOWN, "system")
        if {"shift", "delete"} <= keys and not keys & {"ctrl", "alt"}:
            return Verdict("confirm", _SHIFT_DELETE, "delete")
        if app in FILE_MANAGERS and ("delete" in keys or {"ctrl", "d"} <= keys):
            return Verdict("confirm", N_("This deletes the selected files or folders."), "delete")
        if "enter" in keys and "shift" not in keys and recent_text.strip():
            # In a chat app and in a mail app, as it always was; left out only where the control with the keyboard
            # is positively a box whose plain Enter sends nothing (``enter_box``). With Ctrl or Alt it is a send
            # shortcut wherever the keyboard is.
            where = _enter_window(window)
            if "ctrl" in keys and (where == "mail" or (not where and _is_mail(window))):
                return _sends_mail(window, N_("Ctrl+Enter sends the email that is open in this window."))
            if where:
                kind = enter_box(seen.element, mail=where == "mail")
                if mods and kind == HARMLESS:
                    kind = MESSAGE
                if kind != HARMLESS:
                    return _enter_asks(where, kind, window, seen.element,
                                       N_("Pressing Enter here sends the message Voxling just typed in this chat."))
        if {"alt", "s"} <= keys and app in MAIL_APPS:
            return Verdict("confirm", N_("Alt+S sends the email in this app."), "send")
        element = seen.element
        if keys & {"enter", "space"} and not mods and element is not None and element.role in _CONTROL_ROLES:
            # Enter or Space on the focused button presses it: "focus #N" then "press space" is a click.
            labelled = self._label(Command("click"), element, recent_text)
            if labelled is not None:
                return labelled
        return _ALLOW


_TYPE_IN_TERMINAL = N_("Voxling will type this into a terminal, where it is a command: {text}")  # tr: {text} is the exact text, shown as typed
_PASTE_IN_TERMINAL = N_("Voxling will paste this into a terminal, where it is a command: {text}")  # tr: {text} is the exact text, shown as pasted
_ENTER_IN_TERMINAL = N_("Pressing Enter in this terminal runs this command: {text}")  # tr: {text} is the exact command line
_ENTER_IN_TERMINAL_UNKNOWN = N_("Pressing Enter in this terminal runs whatever is on its command line, so Voxling "
                                "asks first.")
_PASTE_KEYS_IN_TERMINAL = N_("This pastes the clipboard into a terminal, where it is a command (a line break in it "
                             "runs it), so Voxling asks first.")

_ENTER_STARTS_TOOL = Verdict(
    "confirm", N_("Pressing Enter would start a command shell or a system tool, so Voxling asks first."), "system")

# Allow everything: the verbs that act in a place (a scroll or a pointer move changes nothing), the roles of
# text fields (their names are read like a button's caption), and the risk a protected question carries.
_AREA_VERBS = frozenset({"click", "double", "drag", "focus", "type", "press", "hold", "release"})
_FIELD_ROLES = frozenset({"field", "edit"})
_RISK_OF = {"money": "pay", "credentials": "credentials", "sensitive": "send", "security": "system",
            "installs": "install", "power": "system", "unclear": "system"}

from . import allow_all as _allow_all  # noqa: E402  (at the end: allow_all reads this module lazily)
from . import guest_field as _guest_field  # noqa: E402
