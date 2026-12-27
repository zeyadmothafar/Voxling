"""The words that say a text box holds a secret, in five languages.

Used where a picture of the screen is painted over before it goes anywhere: ``voxling.win.uia`` reads a window's
controls on Windows, ``voxling.mac.screen_mask`` on a Mac. Pure Python.
"""
from __future__ import annotations

import re

# Text boxes that hold a secret without saying so to the system: a password shown with an "eye"
# button, a PIN, a one-time or card security code, a card number, an API key. Matched on the field's
# name, help text (often its placeholder) and automation id, in English, Arabic, Spanish, French and
# Dutch. Such a field is treated like a password box: never read, painted over in every picture of the
# screen, and typing into it asks first. Bare words that also mean something harmless ("clave" is a
# keyword, "code postal" a postcode) are left out on purpose.
_SECRET_LATIN = (
    # English
    r"pass ?words?|passcodes?|passphrases?|pwd|pin|pins|pin (?:code|number)s?|otp|one[- ]time (?:code|password)s?|"
    r"(?:security|verification|authentication|confirmation|access|2fa|mfa|sms) codes?|cvv2?|cvc2?|csc|"
    r"(?:credit |debit )?card (?:numbers?|no\.?)|card security codes?|"
    r"api[ _-]?keys?|secret(?: key)?s?|client secrets?|access keys?|private keys?|"
    # Spanish
    r"contrase[nñ]as?|clave de acceso|clave secreta|c[oó]digo (?:de )?(?:verificaci[oó]n|seguridad|acceso|confirmaci[oó]n)|"
    r"c[oó]digo pin|n[uú]mero de (?:la )?tarjeta|"
    # French
    r"mots? de passe|code (?:secret|confidentiel|pin|d'acc[eè]s|de (?:v[ée]rification|s[ée]curit[ée]|confirmation))|"
    r"num[ée]ro de (?:la )?carte|cryptogrammes?|"
    # Dutch
    r"wachtwoord(?:en)?|pincode|toegangscode|verificatiecode|beveiligingscode|bevestigingscode|inlogcode|"
    r"kaartnummer"
)
_SECRET_NAME = re.compile(r"\b(?:" + _SECRET_LATIN + r")\b", re.IGNORECASE)
# Arabic words take the article and prefixes (ال، ب، ل، و) on the word itself, so no word boundaries.
_SECRET_ARABIC = re.compile(
    "كلمة (?:ال)?(?:مرور|سر)|كلمات (?:ال)?مرور|(?:ال)?(?:رمز|رقم|كود) (?:ال)?سري|"
    "(?:ال)?(?:رمز|كود) (?:ال)?(?:تحقق|تأكيد|أمان|حماية|دخول)|رقم (?:ال)?تعريف (?:ال)?شخصي|"
    "(?:ال)?رقم (?:ال)?بطاقة|رقم (?:ال)?(?:pin|PIN)|رمز (?:ال)?(?:pin|PIN)"
)
_SECRET_ID_PARTS = ("password", "passwd", "passcode", "passphrase", "pincode", "apikey", "api_key", "secret", "cvv",
                    "cardnumber", "card_number", "card-number", "securitycode", "verificationcode")
_ID_TOKENS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def looks_secret(name: object, automation_id: object = "", help_text: object = "") -> bool:
    """True when a text box's name, automation id or help text says it holds a password, PIN, code,
    card number or key."""
    for text in (name, help_text):
        if isinstance(text, str) and text:
            text = text[:200]
            if _SECRET_NAME.search(text) or _SECRET_ARABIC.search(text):
                return True
    if isinstance(automation_id, str) and automation_id:
        low = automation_id[:200].lower()
        if any(part in low for part in _SECRET_ID_PARTS):
            return True
        # "pinInput", "otp-code", "card_cvc": the id's words, as a name would say them
        words = " ".join(_ID_TOKENS.findall(automation_id[:200]))
        return bool(words and _SECRET_NAME.search(words))
    return False
