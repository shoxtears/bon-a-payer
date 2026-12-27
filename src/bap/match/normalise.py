"""The comparison rules under "Conventions" in the policy."""

import unicodedata

LEGAL_FORMS = frozenset(
    {"sa", "sas", "sasu", "sarl", "eurl", "snc", "sci", "gmbh", "ag", "bv", "srl", "sl", "ltd"}
)


def reference(text: str) -> str:
    """Invoice and order numbers: upper case, letters and digits only."""
    return "".join(char for char in text.upper() if char.isalnum())


def _words(text: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", text.replace(".", "")).casefold()
    kept = (
        char if char.isalnum() else " " for char in decomposed if not unicodedata.combining(char)
    )
    return "".join(kept).split()


def description(text: str) -> str:
    return " ".join(_words(text))


def company_name(text: str) -> str:
    return " ".join(word for word in _words(text) if word not in LEGAL_FORMS)


def identifier(text: str) -> str:
    """SIREN, SIRET, VAT number and IBAN: printed with or without spaces."""
    return "".join(text.split()).upper()
