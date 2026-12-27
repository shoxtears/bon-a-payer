"""Company and bank identifiers with correct check digits."""

import random

_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
# Italian CIN: value of a character in an odd position, indexed by digit or letter rank.
_CIN_ODD = (
    1,
    0,
    5,
    7,
    9,
    13,
    15,
    17,
    19,
    21,
    2,
    4,
    18,
    20,
    11,
    3,
    6,
    8,
    12,
    14,
    16,
    10,
    22,
    25,
    24,
    23,
)


def luhn_digit(payload: str) -> str:
    """The digit that makes ``payload`` plus the digit pass the Luhn test."""
    total = 0
    for position, char in enumerate(reversed(payload)):
        value = int(char) * (2 if position % 2 == 0 else 1)
        total += value - 9 if value > 9 else value
    return str(-total % 10)


def siren(body: str) -> str:
    """Nine digits from the first eight."""
    return body + luhn_digit(body)


def siret(siren_number: str, establishment: str) -> str:
    """Fourteen digits: the SIREN and a NIC made of four digits and the check digit."""
    payload = siren_number + establishment
    return payload + luhn_digit(payload)


def french_vat_id(siren_number: str) -> str:
    key = (12 + 3 * (int(siren_number) % 97)) % 97
    return f"FR{key:02d}{siren_number}"


def german_vat_id(body: str) -> str:
    """DE and eight digits, with an ISO 7064 MOD 11,10 check digit."""
    product = 10
    for char in body:
        total = (int(char) + product) % 10 or 10
        product = 2 * total % 11
    return f"DE{body}{(11 - product) % 10}"


def belgian_vat_id(body: str) -> str:
    """BE, eight digits and the modulus 97 check."""
    return f"BE{body}{97 - int(body) % 97:02d}"


def italian_vat_id(body: str) -> str:
    """IT, ten digits and the Luhn check digit."""
    return f"IT{body}{luhn_digit(body)}"


def spanish_vat_id(body: str) -> str:
    """ES and the CIF of a limited company: B, seven digits, control digit."""
    return f"ESB{body}{luhn_digit(body)}"


def iban(country: str, bban: str) -> str:
    digits = "".join(str(int(char, 36)) for char in bban + country + "00")
    return f"{country}{98 - int(digits) % 97:02d}{bban}"


def french_iban(bank: str, branch: str, account: str) -> str:
    """``account`` is eleven digits; the RIB key is appended."""
    key = 97 - (89 * int(bank) + 15 * int(branch) + 3 * int(account)) % 97
    return iban("FR", f"{bank}{branch}{account}{key:02d}")


def german_iban(bank: str, account: str) -> str:
    return iban("DE", bank + account)


def belgian_iban(bank: str, account: str) -> str:
    """Three digits of bank code, seven of account, then the national check."""
    check = int(bank + account) % 97 or 97
    return iban("BE", f"{bank}{account}{check:02d}")


def italian_iban(bank: str, branch: str, account: str) -> str:
    total = 0
    for position, char in enumerate(bank + branch + account):
        rank = int(char) if char.isdigit() else _LETTERS.index(char)
        total += _CIN_ODD[rank] if position % 2 == 0 else rank
    return iban("IT", _LETTERS[total % 26] + bank + branch + account)


def spanish_iban(bank: str, branch: str, account: str) -> str:
    def control(digits: str) -> int:
        weights = (1, 2, 4, 8, 5, 10, 9, 7, 3, 6)
        value = 11 - sum(int(d) * w for d, w in zip(digits, weights, strict=True)) % 11
        return {10: 1, 11: 0}.get(value, value)

    return iban("ES", f"{bank}{branch}{control('00' + bank + branch)}{control(account)}{account}")


def fictitious_iban(rng: random.Random, country: str, core: str, rank: int) -> str:
    """An account at a bank that does not exist. ``core`` is seven digits, ``rank`` one."""

    def digits(length: int) -> str:
        return f"{rng.randrange(10**length):0{length}d}"

    match country:
        case "FR":
            return french_iban("99" + digits(3), digits(5), f"{core}{rank}{digits(3)}")
        case "DE":
            return german_iban("999" + digits(5), f"{core}{rank}{digits(2)}")
        case "BE":
            return belgian_iban(f"99{rank}", core)
        case "IT":
            return italian_iban("99" + digits(3), digits(5), f"{core}{rank}{digits(4)}")
        case _:
            return spanish_iban("99" + digits(2), digits(4), f"{core}{rank}{digits(2)}")
