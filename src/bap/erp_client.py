"""Client of the ERP: translates between its record shapes and ``bap.contracts``.

A write is sent once. If it fails in any way other than a refusal, whether it was booked is
unknown, and only the ERP's search and end-of-day ledger can tell.
"""

from datetime import date
from decimal import Decimal
from types import TracebackType
from typing import Annotated, Literal, Self

import httpx
from pydantic import BaseModel, BeforeValidator, PlainSerializer, ValidationError

from bap.contracts import (
    BankAccount,
    CatalogueEntry,
    Company,
    GoodsReceipt,
    Model,
    Money,
    Number,
    OrderLine,
    OrderStatus,
    PostingRequest,
    PurchaseOrder,
    ReceiptLine,
    Records,
    RegisteredInvoice,
    RegisteredLine,
    SupplierRecord,
    Unit,
)

DEFAULT_URL = "http://127.0.0.1:8201"
REFUSALS = frozenset({"FRS_BLOQUE"})
"""The codes under which the ERP books nothing (``services/erp/README.md``)."""
UNITS: dict[Unit, Literal["PCE", "KG", "L", "M"]] = {
    Unit.PIECE: "PCE",
    Unit.KILOGRAM: "KG",
    Unit.LITRE: "L",
    Unit.METRE: "M",
}
STATES: dict[OrderStatus, Literal["O", "S", "A"]] = {
    OrderStatus.OPEN: "O",
    OrderStatus.CLOSED: "S",
    OrderStatus.CANCELLED: "A",
}
UNIT_OF = {code: unit for unit, code in UNITS.items()}
STATUS_OF = {code: status for status, code in STATES.items()}


class PostingRejected(Exception):
    """The ERP refused the invoice and booked nothing."""


class PostingOutcomeUnknown(Exception):
    """The invoice may or may not be booked, now or later."""


class DayNotClosed(Exception):
    """The end-of-day ledger does not exist yet."""


class LedgerEntry(Model):
    """One booking as the ERP holds it."""

    entry_id: str
    day: date
    reference: str
    supplier_id: str
    invoice_number: str
    issue_date: date
    order_numbers: tuple[str, ...]
    total_net: Money
    total_vat: Money
    total_gross: Money
    lines: tuple[RegisteredLine, ...]


# --- the ERP's shapes ----------------------------------------------------------------------------


def _parse_day(value: object) -> object:
    # Pydantic would read "20261201" as a timestamp.
    return date.fromisoformat(value) if isinstance(value, str) else value


Day = Annotated[
    date,
    BeforeValidator(_parse_day),
    PlainSerializer(lambda day: day.strftime("%Y%m%d"), return_type=str),
]
Num = Annotated[Number, PlainSerializer(lambda n: format(n, "f"), return_type=str)]


class _Company(BaseModel):
    RAISON_SOC: str
    NO_SIREN: str | None
    NO_TVA: str | None
    ADRESSE: str

    @classmethod
    def of(cls, c: Company) -> "_Company":
        return cls(RAISON_SOC=c.name, NO_SIREN=c.siren, NO_TVA=c.vat_id, ADRESSE=c.address)

    def company(self) -> Company:
        return Company(
            name=self.RAISON_SOC, siren=self.NO_SIREN, vat_id=self.NO_TVA, address=self.ADRESSE
        )


class _Account(BaseModel):
    IBAN: str
    DT_DEB: Day
    DT_FIN: Day | None
    VERIF: Literal["O", "N"]

    @classmethod
    def of(cls, a: BankAccount) -> "_Account":
        verified = "O" if a.verified else "N"
        return cls(IBAN=a.iban, DT_DEB=a.valid_from, DT_FIN=a.valid_to, VERIF=verified)

    def account(self) -> BankAccount:
        return BankAccount(
            iban=self.IBAN,
            valid_from=self.DT_DEB,
            valid_to=self.DT_FIN,
            verified=self.VERIF == "O",
        )


class _Supplier(_Company):
    CODE_FRS: str
    RIB: list[_Account]

    @classmethod
    def of_record(cls, s: SupplierRecord) -> "_Supplier":
        return cls(
            **_Company.of(s.company).model_dump(),
            CODE_FRS=s.supplier_id,
            RIB=[_Account.of(a) for a in s.accounts],
        )

    def record(self) -> SupplierRecord:
        return SupplierRecord(
            supplier_id=self.CODE_FRS,
            company=self.company(),
            accounts=tuple(a.account() for a in self.RIB),
        )


class _Article(BaseModel):
    CODE_FRS: str
    CODE_ART: str
    LIB_ART: str
    UNITE: Literal["PCE", "KG", "L", "M"]
    PU_HT: Num
    TX_TVA: Num
    DT_DEB: Day
    DT_FIN: Day | None

    @classmethod
    def of(cls, e: CatalogueEntry) -> "_Article":
        return cls(
            CODE_FRS=e.supplier_id,
            CODE_ART=e.article,
            LIB_ART=e.description,
            UNITE=UNITS[e.unit],
            PU_HT=e.unit_price,
            TX_TVA=e.vat_rate,
            DT_DEB=e.valid_from,
            DT_FIN=e.valid_to,
        )

    def entry(self) -> CatalogueEntry:
        return CatalogueEntry(
            supplier_id=self.CODE_FRS,
            article=self.CODE_ART,
            description=self.LIB_ART,
            unit=UNIT_OF[self.UNITE],
            unit_price=self.PU_HT,
            vat_rate=self.TX_TVA,
            valid_from=self.DT_DEB,
            valid_to=self.DT_FIN,
        )


class _OrderLine(BaseModel):
    CODE_ART: str
    LIB_ART: str
    UNITE: Literal["PCE", "KG", "L", "M"]
    QTE_CDE: Num
    PU_HT: Num | None

    @classmethod
    def of(cls, line: OrderLine) -> "_OrderLine":
        return cls(
            CODE_ART=line.article,
            LIB_ART=line.description,
            UNITE=UNITS[line.unit],
            QTE_CDE=line.quantity,
            PU_HT=line.unit_price,
        )

    def line(self) -> OrderLine:
        return OrderLine(
            article=self.CODE_ART,
            description=self.LIB_ART,
            unit=UNIT_OF[self.UNITE],
            quantity=self.QTE_CDE,
            unit_price=self.PU_HT,
        )


class _Order(BaseModel):
    NO_CDE: str
    CODE_FRS: str
    DT_CDE: Day
    ETAT: Literal["O", "S", "A"]
    DEV: str
    LIGNES: list[_OrderLine]

    @classmethod
    def of(cls, o: PurchaseOrder) -> "_Order":
        return cls(
            NO_CDE=o.number,
            CODE_FRS=o.supplier_id,
            DT_CDE=o.ordered_on,
            ETAT=STATES[o.status],
            DEV=o.currency,
            LIGNES=[_OrderLine.of(line) for line in o.lines],
        )

    def order(self) -> PurchaseOrder:
        return PurchaseOrder(
            number=self.NO_CDE,
            supplier_id=self.CODE_FRS,
            ordered_on=self.DT_CDE,
            status=STATUS_OF[self.ETAT],
            currency=self.DEV,
            lines=tuple(line.line() for line in self.LIGNES),
        )


class _ReceiptLine(BaseModel):
    CODE_ART: str
    QTE_ACC: Num


class _Receipt(BaseModel):
    NO_BR: str
    NO_CDE: str
    DT_REC: Day
    LIGNES: list[_ReceiptLine]

    @classmethod
    def of(cls, r: GoodsReceipt) -> "_Receipt":
        return cls(
            NO_BR=r.number,
            NO_CDE=r.order_number,
            DT_REC=r.received_on,
            LIGNES=[_ReceiptLine(CODE_ART=x.article, QTE_ACC=x.accepted) for x in r.lines],
        )

    def receipt(self) -> GoodsReceipt:
        return GoodsReceipt(
            number=self.NO_BR,
            order_number=self.NO_CDE,
            received_on=self.DT_REC,
            lines=tuple(ReceiptLine(article=x.CODE_ART, accepted=x.QTE_ACC) for x in self.LIGNES),
        )


class _InvoiceLine(BaseModel):
    NO_CDE: str
    CODE_ART: str
    QTE: Num
    PU_HT: Num

    @classmethod
    def of(cls, line: RegisteredLine) -> "_InvoiceLine":
        return cls(
            NO_CDE=line.order_number,
            CODE_ART=line.article,
            QTE=line.quantity,
            PU_HT=line.unit_price,
        )

    def line(self) -> RegisteredLine:
        return RegisteredLine(
            order_number=self.NO_CDE,
            article=self.CODE_ART,
            quantity=self.QTE,
            unit_price=self.PU_HT,
        )


class _Invoice(BaseModel):
    NO_FACT: str
    CODE_FRS: str
    DT_FACT: Day
    MT_TTC: Num
    LIGNES: list[_InvoiceLine]

    @classmethod
    def of(cls, i: RegisteredInvoice) -> "_Invoice":
        return cls(
            NO_FACT=i.number,
            CODE_FRS=i.supplier_id,
            DT_FACT=i.issue_date,
            MT_TTC=i.total_gross,
            LIGNES=[_InvoiceLine.of(line) for line in i.lines],
        )

    def invoice(self) -> RegisteredInvoice:
        return RegisteredInvoice(
            number=self.NO_FACT,
            supplier_id=self.CODE_FRS,
            issue_date=self.DT_FACT,
            total_gross=self.MT_TTC,
            lines=tuple(line.line() for line in self.LIGNES),
        )


class _Booking(BaseModel):
    REF_LIBRE: str
    CODE_FRS: str
    NO_FACT: str
    DT_FACT: Day
    NO_CDES: list[str]
    MT_HT: Num
    MT_TVA: Num
    MT_TTC: Num
    DEV: str
    LIGNES: list[_InvoiceLine]

    @classmethod
    def of(cls, r: PostingRequest) -> "_Booking":
        currencies = {r.total_net.currency, r.total_vat.currency, r.total_gross.currency}
        if len(currencies) != 1:
            raise ValueError("the ERP books the three totals in one currency")
        return cls(
            REF_LIBRE=r.reference,
            CODE_FRS=r.supplier_id,
            NO_FACT=r.invoice_number,
            DT_FACT=r.issue_date,
            NO_CDES=list(r.order_numbers),
            MT_HT=r.total_net.amount,
            MT_TVA=r.total_vat.amount,
            MT_TTC=r.total_gross.amount,
            DEV=currencies.pop(),
            LIGNES=[_InvoiceLine.of(line) for line in r.lines],
        )


class _Entry(_Booking):
    NO_ECR: str
    JOUR: Day

    def entry(self) -> LedgerEntry:
        def money(amount: Decimal) -> Money:
            return Money(amount=amount, currency=self.DEV)

        return LedgerEntry(
            entry_id=self.NO_ECR,
            day=self.JOUR,
            reference=self.REF_LIBRE,
            supplier_id=self.CODE_FRS,
            invoice_number=self.NO_FACT,
            issue_date=self.DT_FACT,
            order_numbers=tuple(self.NO_CDES),
            total_net=money(self.MT_HT),
            total_vat=money(self.MT_TVA),
            total_gross=money(self.MT_TTC),
            lines=tuple(line.line() for line in self.LIGNES),
        )


class _World(BaseModel):
    SOCIETE: _Company
    TIERS: list[_Supplier]
    ARTICLES: list[_Article]
    COMMANDES: list[_Order]
    RECEPTIONS: list[_Receipt]
    FACTURES: list[_Invoice]


class _Page[T](BaseModel):
    NB_PAGES: int
    LIGNES: list[T]


class _Found(BaseModel):
    ECRITURES: list[_Entry]


class _Journal(BaseModel):
    LIGNES: list[_Entry]


class _Clock(BaseModel):
    JOUR_COMPTABLE: Day


class _Booked(BaseModel):
    NO_ECR: str


class _Refusal(BaseModel):
    CODE_ERR: str
    MOTIF: str


def world_to_erp(records: Records) -> dict[str, object]:
    """The body of ``POST /admin/load``."""
    return _World(
        SOCIETE=_Company.of(records.buyer),
        TIERS=[_Supplier.of_record(s) for s in records.suppliers],
        ARTICLES=[_Article.of(e) for e in records.catalogue],
        COMMANDES=[_Order.of(o) for o in records.orders],
        RECEPTIONS=[_Receipt.of(r) for r in records.receipts],
        FACTURES=[_Invoice.of(i) for i in records.invoices],
    ).model_dump(mode="json")


# --- the client ----------------------------------------------------------------------------------


class ErpClient:
    """No request is ever retried. Reads raise ``httpx.HTTPError`` when the ERP fails."""

    def __init__(self, base_url: str = DEFAULT_URL, *, timeout: float = 10.0) -> None:
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout, trust_env=False)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        await self._http.aclose()

    async def buyer(self) -> Company:
        response = await self._http.get("/api/societe")
        response.raise_for_status()
        return _Company.model_validate_json(response.content).company()

    async def supplier(self, supplier_id: str) -> SupplierRecord | None:
        response = await self._http.get("/api/tiers", params={"CODE_FRS": supplier_id})
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return _Supplier.model_validate_json(response.content).record()

    async def accounting_day(self) -> date:
        """The day the ERP has open."""
        response = await self._http.get("/api/societe")
        response.raise_for_status()
        return _Clock.model_validate_json(response.content).JOUR_COMPTABLE

    async def suppliers(self) -> tuple[SupplierRecord, ...]:
        rows = await self._pages(_Page[_Supplier], "/api/tiers", {})
        return tuple(row.record() for row in rows)

    async def order(self, number: str) -> PurchaseOrder | None:
        """The order with this number, whoever the supplier is."""
        response = await self._http.get("/api/commandes", params={"NO_CDE": number})
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return _Order.model_validate_json(response.content).order()

    async def catalogue(self, supplier_id: str) -> tuple[CatalogueEntry, ...]:
        rows = await self._pages(_Page[_Article], "/api/articles", {"CODE_FRS": supplier_id})
        return tuple(row.entry() for row in rows)

    async def orders(self, supplier_id: str) -> tuple[PurchaseOrder, ...]:
        rows = await self._pages(_Page[_Order], "/api/commandes", {"CODE_FRS": supplier_id})
        return tuple(row.order() for row in rows)

    async def receipts(self, order_number: str) -> tuple[GoodsReceipt, ...]:
        rows = await self._pages(_Page[_Receipt], "/api/receptions", {"NO_CDE": order_number})
        return tuple(row.receipt() for row in rows)

    async def invoices(self, supplier_id: str) -> tuple[RegisteredInvoice, ...]:
        rows = await self._pages(_Page[_Invoice], "/api/factures", {"CODE_FRS": supplier_id})
        return tuple(row.invoice() for row in rows)

    async def post(self, request: PostingRequest) -> str:
        """Book the invoice and return the ERP's entry number."""
        body = _Booking.of(request).model_dump(mode="json")
        try:
            response = await self._http.post("/api/ecritures", json=body)
            if response.status_code == 422:
                # Only a documented code says that nothing was booked.
                refusal = _Refusal.model_validate_json(response.content)
                if refusal.CODE_ERR in REFUSALS:
                    raise PostingRejected(refusal.MOTIF)
            response.raise_for_status()
            return _Booked.model_validate_json(response.content).NO_ECR
        except (httpx.HTTPError, ValidationError) as error:
            raise PostingOutcomeUnknown(f"{type(error).__name__}: {error}") from error

    async def search(self, reference: str) -> tuple[LedgerEntry, ...]:
        """Committed entries with exactly this reference."""
        response = await self._http.get("/api/ecritures", params={"reference": reference})
        response.raise_for_status()
        found = _Found.model_validate_json(response.content)
        return tuple(row.entry() for row in found.ECRITURES)

    async def journal(self, day: date) -> tuple[LedgerEntry, ...]:
        """The end-of-day ledger, which is authoritative."""
        response = await self._http.get(f"/api/journal/{day.isoformat()}")
        if response.status_code == 409:
            raise DayNotClosed(day.isoformat())
        response.raise_for_status()
        journal = _Journal.model_validate_json(response.content)
        return tuple(row.entry() for row in journal.LIGNES)

    async def _pages[T](self, page: type[_Page[T]], path: str, params: dict[str, str]) -> list[T]:
        rows: list[T] = []
        number = 1
        while True:
            response = await self._http.get(path, params=params | {"PAGE": str(number)})
            response.raise_for_status()
            answer = page.model_validate_json(response.content)
            rows += answer.LIGNES
            if number >= answer.NB_PAGES:
                return rows
            number += 1
