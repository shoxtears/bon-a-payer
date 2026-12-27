"""The ERP's own record shapes. Dates are ``YYYYMMDD`` strings and amounts are decimal strings."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

Day = Annotated[str, Field(pattern=r"^\d{8}$")]
Num = Annotated[str, Field(pattern=r"^-?\d+(\.\d+)?$")]
Unit = Literal["PCE", "KG", "L", "M"]
State = Literal["O", "S", "A"]
"""Open, settled (closed), annulled (cancelled)."""


class Row(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Company(Row):
    RAISON_SOC: str
    NO_SIREN: str | None
    NO_TVA: str | None
    ADRESSE: str


class Account(Row):
    IBAN: str
    DT_DEB: Day
    DT_FIN: Day | None
    VERIF: Literal["O", "N"]


class Supplier(Company):
    CODE_FRS: str
    RIB: list[Account]


class Article(Row):
    CODE_FRS: str
    CODE_ART: str
    LIB_ART: str
    UNITE: Unit
    PU_HT: Num
    TX_TVA: Num
    DT_DEB: Day
    DT_FIN: Day | None


class OrderLine(Row):
    CODE_ART: str
    LIB_ART: str
    UNITE: Unit
    QTE_CDE: Num
    PU_HT: Num | None


class Order(Row):
    NO_CDE: str
    CODE_FRS: str
    DT_CDE: Day
    ETAT: State
    DEV: str
    LIGNES: list[OrderLine]


class ReceiptLine(Row):
    CODE_ART: str
    QTE_ACC: Num


class Receipt(Row):
    NO_BR: str
    NO_CDE: str
    DT_REC: Day
    LIGNES: list[ReceiptLine]


class InvoiceLine(Row):
    NO_CDE: str
    CODE_ART: str
    QTE: Num
    PU_HT: Num


class Invoice(Row):
    NO_FACT: str
    CODE_FRS: str
    DT_FACT: Day
    MT_TTC: Num
    LIGNES: list[InvoiceLine]


class Booking(Row):
    """What ``POST /api/ecritures`` takes. Lines are optional and there is no idempotency key."""

    REF_LIBRE: str
    CODE_FRS: str
    NO_FACT: str
    DT_FACT: Day
    NO_CDES: list[str]
    MT_HT: Num
    MT_TVA: Num
    MT_TTC: Num
    DEV: str
    LIGNES: list[InvoiceLine] = []


class Entry(Booking):
    NO_ECR: str
    JOUR: Day


class World(Row):
    SOCIETE: Company
    TIERS: list[Supplier]
    ARTICLES: list[Article]
    COMMANDES: list[Order]
    RECEPTIONS: list[Receipt]
    FACTURES: list[Invoice]
