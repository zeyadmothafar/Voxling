"""The safety gate: allow, confirm or deny every command before it runs.

Offline, instant and conservative. ``SafetyGate.check`` looks only at the
command, the element it targets, the window it would act in and the text
Vayke typed recently; it never calls a model.

* ``deny``: acting in Guide mode, acting on an elevated window or on one of
  Vayke's own, and typed text or ``open`` targets that look like a destructive
  or download-and-run command.
* ``confirm`` (with a ``risk``): sending, deleting, paying, entering
  credentials, running a program file.
* ``allow``: everything else, and ``do`` (a background skill), which the
  ``SkillRunner`` judges by the skill's own risk.

With ``confirmations=False``, and in Dry-run mode (nothing is posted), a
``confirm`` becomes ``allow``; the verdict keeps its ``risk`` and ``reason``
so the UI can still say what would have been asked. ``deny`` always stays.
"""
from __future__ import annotations

import re
import unicodedata

from .commands import MOUSE
from .keys import base_modifier
from .text import N_, fmt, marked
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
    },
    "delete": {
        "en": ("delete", "remove", "erase", "discard", "uninstall", "empty recycle bin", "empty trash",
               "empty bin"),
        "ar": ("حذف", "احذف", "إزالة", "أزل", "مسح", "امسح", "تجاهل", "إفراغ سلة المحذوفات", "إلغاء التثبيت"),
        "fr": ("supprimer", "effacer", "retirer", "désinstaller", "vider la corbeille"),
        "es": ("eliminar", "borrar", "quitar", "suprimir", "descartar", "desinstalar", "vaciar papelera",
               "vaciar la papelera"),
        "de": ("löschen", "entfernen", "verwerfen", "deinstallieren", "papierkorb leeren"),
    },
    "send": {
        "en": ("send", "resend", "post", "publish", "submit"),
        "ar": ("إرسال", "أرسل", "نشر", "انشر", "تقديم"),
        "fr": ("envoyer", "renvoyer", "publier", "poster", "soumettre"),
        "es": ("enviar", "reenviar", "publicar"),
        "de": ("senden", "absenden", "abschicken", "veröffentlichen", "posten", "einreichen"),
    },
    # Asked only when Vayke has just typed something (a user name, a password).
    "credentials": {
        "en": ("sign in", "log in", "login", "signin", "sign on", "log on"),
        "ar": ("تسجيل الدخول", "دخول"),
        "fr": ("se connecter", "connexion", "s'identifier"),
        "es": ("iniciar sesión", "acceder", "entrar", "ingresar"),
        "de": ("anmelden", "einloggen"),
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

# File types that run code when opened.
RUNNABLE_EXTENSIONS: tuple[str, ...] = (
    "exe", "msi", "bat", "cmd", "ps1", "vbs", "js", "scr", "reg", "lnk",
    "com", "pif", "hta", "jse", "vbe", "wsf", "wsh", "msp", "cpl", "jar", "psm1",
)
_RUNNABLE = re.compile(r"\.(?:" + "|".join(RUNNABLE_EXTENSIONS) + r")(?=$|[\s\"'])")
_URL = re.compile(r"[a-z][a-z0-9+.\-]*://[^/?#]*([^?#]*)")

# Why a command is refused: the end of "Vayke will not type this because ...".
_DENY_REASONS: dict[str, str] = {
    "erase": N_("it looks like a command that erases files or a whole drive"),  # tr: the end of "Vayke will not type this because {reason}."
    "system": N_("it looks like a command that changes how Windows starts or is protected"),  # tr: the end of "Vayke will not type this because {reason}."
    "power": N_("it looks like a command that shuts down or restarts the computer"),  # tr: the end of "Vayke will not type this because {reason}."
    "account": N_("it looks like a command that adds a user account"),  # tr: the end of "Vayke will not type this because {reason}."
    "download": N_("it looks like a command that downloads and runs a program"),  # tr: the end of "Vayke will not type this because {reason}."
    "security": N_("it looks like a command that turns off Windows security"),  # tr: the end of "Vayke will not type this because {reason}."
}
# The whole refusal, by what Vayke was about to do with the text.
_REFUSALS: dict[str, str] = {
    "type": N_("Vayke will not type this because {reason}."),  # tr: why Vayke refuses a step; {reason} is a reason such as "it looks like a command that adds a user account"
    "open": N_("Vayke will not open this because {reason}."),  # tr: why Vayke refuses a step; {reason} is a reason such as "it looks like a command that adds a user account"
    "run": N_("Vayke will not run this because {reason}."),  # tr: why Vayke refuses a step; {reason} is a reason such as "it looks like a command that adds a user account"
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
    # powershell -enc <base64>: PowerShell accepts any prefix of -EncodedCommand
    _rule("download", "command", r"\b(?:powershell|pwsh)(?:\.exe)?\b", r"\s-(?:e|ec|en|enc\w*)\s"),
    # curl ... | sh, iwr ... | iex (piping JSON into a pretty-printer runs nothing)
    _rule("download", "line", _NET_TOOLS,
          r"\|\s*(?:sudo\s+)?(?:iex|invoke-expression|(?:ba|z|da|k)?sh|cmd|powershell|pwsh|python\d*|node)\b"
          r"(?!\s+-m\s+json\.tool)"),
    _rule("download", "text", r"\bmshta(?:\.exe)?\s+(?:https?:|javascript:|vbscript:)"),
    _rule("download", "line", r"\bcertutil\b", r"-urlcache"),
    _rule("download", "line", r"\bbitsadmin\b", r"/transfer"),
    _rule("download", "line", r"\bregsvr32\b", r"/i:https?:"),
    _rule("download", "line", r"\bmsiexec\b", r"https?://"),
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

_ALLOW = Verdict("allow")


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
    kind = _denied_kind(norm)
    deletes = "" if kind else _delete_command(norm)
    if deletes == "deny":
        kind = "erase"
    if kind:
        return Verdict("deny", fmt(_REFUSALS[action], reason=marked(_DENY_REASONS[kind])), "system")
    if deletes == "confirm":
        return Verdict("confirm", N_("This command deletes a folder and everything in it."), "delete")
    return None


def _current_line(recent_text: str) -> str:
    """The end of what was typed so far: the line a new ``type`` would continue."""
    return recent_text[-_RECENT_TAIL:].rsplit("\n", 1)[-1]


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


def _opens_program_file(target: str) -> bool:
    """True for a path or URL that ends in a file type that runs code."""
    t = target.strip().strip("\"'").lower()
    url = _URL.match(t)
    if url:
        return _RUNNABLE.search(url.group(1)) is not None
    is_path = re.search(r"[\\/]|^[a-z]:", t) is not None
    return is_path and _RUNNABLE.search(t) is not None


# Command shells and system tools: Vayke may open them only with the user's yes, whether by
# name (open "cmd"), through the Run dialog, or by typing the name and pressing Enter.
SHELLS_AND_SYSTEM_TOOLS = frozenset({
    "cmd", "powershell", "powershell_ise", "pwsh", "wt", "windowsterminal", "wsl", "bash", "conhost",
    "regedit", "regedt32", "gpedit", "secpol", "mmc", "taskschd", "services", "compmgmt", "diskmgmt",
    "devmgmt", "eventvwr", "lusrmgr", "msconfig", "control", "rundll32", "mshta", "wscript", "cscript",
})


def _program_name(text: str) -> str:
    """The program a command line or Run entry starts: "C:\\x\\PowerShell.exe -c ..." -> "powershell"."""
    t = (text or "").strip().strip("\"'").lower()
    first = t.split(" ", 1)[0] if t else ""
    name = first.replace("/", "\\").rsplit("\\", 1)[-1]
    for ext in (".exe", ".msc", ".cpl", ".com"):
        name = name.removesuffix(ext)
    return name


def _starts_shell_or_tool(text: str) -> bool:
    return _program_name(text) in SHELLS_AND_SYSTEM_TOOLS


def _app(window: WindowInfo | None) -> str:
    if window is None:
        return ""
    return window.app.strip().lower().removesuffix(".exe").split(".")[0]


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


# Why Vayke asks before pressing a control, by the risk its caption names ({label} is the caption).
_LABEL_REASONS: dict[str, str] = {
    "pay": N_('"{label}" looks like it pays for or orders something.'),  # tr: why Vayke asks first; {label} is the caption of a button
    "delete": N_('"{label}" looks like it deletes something.'),  # tr: why Vayke asks first; {label} is the caption of a button
    "send": N_('"{label}" looks like it sends or publishes something.'),  # tr: why Vayke asks first; {label} is the caption of a button
    "credentials": N_('"{label}" looks like it signs you in with what was just typed.'),  # tr: why Vayke asks first; {label} is the caption of a button
}


# --------------------------------------------------------------------------- the gate


class SafetyGate:
    """Decides what happens to one command. Stateless apart from ``confirmations``."""

    def __init__(self, confirmations: bool = True):
        self.confirmations = confirmations

    def check(
        self,
        cmd: Command,
        *,
        mode: str,
        element: Element | None = None,
        window: WindowInfo | None = None,
        recent_text: str = "",
    ) -> Verdict:
        """The verdict for ``cmd``.

        ``element`` is the element the command targets (``#N``, the one under
        its coordinates, or the focused field for a plain ``type``) when
        known; ``window`` is the window it would act in; ``recent_text`` is
        the text Vayke has typed so far in this task, newest last, so that
        Enter after typing a message can be asked about.
        """
        verdict = self._assess(cmd, mode, element, window, recent_text or "")
        if verdict.decision == "confirm" and (mode == "dry-run" or not self.confirmations):
            return Verdict("allow", verdict.reason, verdict.risk)
        return verdict

    def _assess(self, cmd: Command, mode: str, element: Element | None, window: WindowInfo | None,
                recent_text: str) -> Verdict:
        if not cmd.acts:
            return _ALLOW
        if cmd.verb == "do":
            # A background skill: the SkillRunner applies the skill's own risk (deny, confirm, safe)
            # and the mode (Practice describes, Show me how refuses), with its own confirmations.
            return _ALLOW
        if mode not in MODES:
            return Verdict("deny", fmt('Vayke does not know the mode "{mode}", so it will not act.', mode=_short(str(mode), 20)),
                           "system")
        if mode == "guide":
            return Verdict("deny", N_("In \"Show me how\", Vayke only shows you where things are; it never clicks or types."))
        if window is not None and window.own:
            return Verdict("deny", N_("Vayke does not act on its own windows."))
        if window is not None and window.elevated:
            return Verdict("deny", N_("This window runs as administrator, so Vayke cannot and will not control it."),
                           "system")
        check = {"type": self._type, "open": self._open, "press": self._press, "hold": self._press,
                 "click": self._click, "double": self._click}.get(cmd.verb)
        return check(cmd, element, window, recent_text) if check else _ALLOW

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

    def _click(self, cmd: Command, element: Element | None, window: WindowInfo | None, recent_text: str) -> Verdict:
        return self._label(cmd, element, recent_text) or _ALLOW

    def _type(self, cmd: Command, element: Element | None, window: WindowInfo | None, recent_text: str) -> Verdict:
        refused = _text_verdict(cmd.text, "type")
        joined = _split_command(recent_text, cmd.text)
        for verdict in (refused, joined):
            if verdict is not None and verdict.decision == "deny":
                return verdict
        if element is not None and element.secure:
            return Verdict("confirm", N_("This is a password field, so Vayke asks before typing into it."), "credentials")
        labelled = self._label(cmd, element, recent_text)
        if labelled is not None:
            return labelled
        for verdict in (refused, joined):
            if verdict is not None:
                return verdict
        if ("\n" in cmd.text or "\r" in cmd.text) and _is_chat(window):
            return Verdict("confirm", N_("This text ends with a new line, which sends the message in a chat app."), "send")
        return _ALLOW

    def _open(self, cmd: Command, element: Element | None, window: WindowInfo | None, recent_text: str) -> Verdict:
        target = cmd.text
        norm = _shell_text(target)
        program = re.split(r"[\\/]", norm.split(" ", 1)[0])[-1].removesuffix(".exe") if norm else ""
        if program == "shutdown":
            return Verdict("deny", fmt(_REFUSALS["open"], reason=marked(_DENY_REASONS["power"])), "system")
        refused = _text_verdict(target, "open")
        if refused is not None:
            return refused
        if _starts_shell_or_tool(target):
            return Verdict("confirm", fmt('"{name}" opens a command shell or a system tool, so Vayke asks first.',
                                          name=_short(target)), "system")
        if _opens_program_file(target):
            return Verdict("confirm", fmt('"{name}" is a program or script file, and opening it runs it.', name=_short(target)),
                           "system")
        return _ALLOW

    def _press(self, cmd: Command, element: Element | None, window: WindowInfo | None, recent_text: str) -> Verdict:
        if cmd.keys == (MOUSE,):
            return _ALLOW
        keys = frozenset(base_modifier(k) or k for k in cmd.keys)
        app = _app(window)
        if keys == {"win", "r"}:
            return Verdict("confirm", N_("Win+R opens the Run dialog, which can start any program, so Vayke asks first."),
                           "system")
        if keys == {"enter"} and _starts_shell_or_tool(_current_line(recent_text)):
            return Verdict("confirm", N_("Pressing Enter would start a command shell or a system tool, so Vayke asks first."),
                           "system")
        if "enter" in keys:
            refused = _text_verdict(_current_line(recent_text), "run")
            if refused is not None and refused.decision == "deny":
                return refused  # Enter would run the dangerous line typed so far
        if keys == {"shift", "delete"}:
            return Verdict("confirm", N_("Shift+Delete deletes for good, without the Recycle Bin."), "delete")
        if app in FILE_MANAGERS and keys in ({"delete"}, {"ctrl", "d"}):
            return Verdict("confirm", N_("This deletes the selected files or folders."), "delete")
        if keys in ({"enter"}, {"ctrl", "enter"}) and recent_text.strip():
            native = app in MAIL_APPS or app in CHAT_APPS
            web = _is_chat(window) or (keys == {"ctrl", "enter"} and _is_mail(window))
            if native or web:
                return Verdict("confirm", N_("Pressing Enter here may send the message Vayke just typed."), "send")
        if keys == {"alt", "s"} and app in MAIL_APPS:
            return Verdict("confirm", N_("Alt+S sends the email in this app."), "send")
        return _ALLOW
