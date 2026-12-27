"""The sixteen layouts: L01 to L11 for the main distribution, S01 to S05 for the shifted one."""

from dataclasses import dataclass, field

from bap.foundry.render.formats import Dates, Numbers

FRENCH = {
    "title": "Facture",
    "number": "{title} n°",
    "date": "Date",
    "order": "Commande",
    "note": "Bon de livraison",
    "customer": "N° client",
    "due": "Échéance",
    "delivered": "Livré le",
    "buyer": "Facturé à",
    "ship": "Livré à",
    "siren": "SIREN",
    "siret": "SIRET",
    "vat_id": "TVA",
    "code": "Réf.",
    "desc": "Désignation",
    "qty": "Qté",
    "unit": "Unité",
    "price": "P.U. HT",
    "rate": "TVA",
    "amount": "Montant HT",
    "line_order": "Commande",
    "net": "Total HT",
    "vat": "Total TVA",
    "gross": "Total TTC",
    "base": "Base HT",
    "tax": "Montant TVA",
    "iban": "IBAN",
    "carried": "Report",
    "page": "Page",
    "currency_note": "Montants en euros",
}
ENGLISH = FRENCH | {
    "title": "Invoice",
    "number": "{title} no.",
    "date": "Issue date",
    "order": "Purchase order",
    "note": "Delivery note",
    "customer": "Account no.",
    "due": "Due date",
    "delivered": "Delivered on",
    "buyer": "Bill to",
    "ship": "Ship to",
    "vat_id": "VAT ID",
    "code": "Item",
    "desc": "Description",
    "qty": "Qty",
    "unit": "Unit",
    "price": "Unit price",
    "rate": "VAT",
    "amount": "Amount",
    "line_order": "PO",
    "net": "Subtotal excl. VAT",
    "vat": "Total VAT",
    "gross": "Total incl. VAT",
    "base": "Taxable",
    "tax": "VAT amount",
    "carried": "Brought forward",
    "currency_note": "Amounts in euros",
}
UNITS = {"H87": "pce", "KGM": "kg", "LTR": "L", "MTR": "m"}
COLUMNS = ("code", "desc", "qty", "unit", "price", "rate", "amount", "line_order")


@dataclass(frozen=True)
class Style:
    family: str
    accent: str
    header: str  # classic, reverse, banner, centered, minimal or sidebar
    size: float = 9
    landscape: bool = False
    english: bool = False
    words: dict[str, str] = field(default_factory=dict[str, str])
    units: dict[str, str] = field(default_factory=dict[str, str])
    buyer: str = "right"  # right, left or boxed
    ship: bool = False  # the delivery address next to the buyer
    meta: str = "stack"  # stack, grid or sentence
    columns: tuple[str, ...] = COLUMNS
    table: str = "ruled"  # ruled, zebra, boxed or plain
    items: str = "table"  # table, cards, prose or records
    totals: str = "right"  # right, left, top or band
    vat_table: bool = True  # otherwise the rates are rows of the totals
    bank: str = "after"  # after the totals, in a box, or at the top
    ids_in_footer: bool = False
    numbers: Numbers = Numbers.SPACE
    dates: Dates = Dates.SLASH
    suffix: str = " €"  # after an amount; empty when the currency is named once
    repeat_header: bool = True
    carry: bool = False  # a carried subtotal on continuation pages
    notes: tuple[str, ...] = ()  # confusable references: note, due, customer, delivered
    factor: bool = False

    def word(self, key: str) -> str:
        return self.words.get(key, (ENGLISH if self.english else FRENCH)[key])

    def unit(self, code: str) -> str:
        return (UNITS | self.units)[code]


STYLES = {
    "L01": Style("WorkSans", "#1f4e79", "classic", notes=("due",)),
    "L02": Style(
        "Lora", "#7a2e2e", "reverse", size=8.5, buyer="left", ship=True, table="zebra",
        dates=Dates.LONG, numbers=Numbers.DOT, notes=("note",),
        words={"number": "N° de {lower}", "net": "Montant net HT", "gross": "Net à payer",
               "code": "Article", "qty": "Quantité", "price": "Prix unitaire"},
    ),
    "L03": Style(
        "InstrumentSans", "#146356", "banner", meta="grid", table="boxed", totals="right",
        units={"H87": "U"}, notes=("note", "customer"), bank="box", carry=True,
        words={"number": "Réf. {lower}", "order": "Votre commande", "amount": "Total HT ligne",
               "net": "Total net HT", "gross": "Montant TTC"},
    ),
    "L04": Style(
        "CrimsonPro", "#3b3b58", "centered", size=10, meta="sentence", table="plain",
        buyer="left", vat_table=False, numbers=Numbers.PLAIN, suffix="",
        columns=("desc", "code", "qty", "unit", "price", "amount", "rate", "line_order"),
        ids_in_footer=True, dates=Dates.LONG, repeat_header=False,
        words={"desc": "Nature des marchandises", "gross": "Net à payer TTC"},
    ),
    "L05": Style(
        "WorkSans", "#8a5a00", "sidebar", size=8.5, buyer="boxed", table="zebra",
        units={"H87": "pc", "LTR": "l"}, factor=True, carry=True,
        words={"price": "PU net", "amount": "Net HT", "number": "{title} :"},
    ),
    "L06": Style(
        "IBMPlexMono", "#222222", "minimal", size=7.5, table="plain", totals="left",
        dates=Dates.SHORT, numbers=Numbers.PLAIN, suffix=" EUR", notes=("due", "delivered"),
        columns=("code", "desc", "price", "qty", "unit", "amount", "rate", "line_order"),
        words={"number": "No {title}", "price": "P.U.", "amount": "Montant", "net": "H.T.",
               "vat": "T.V.A.", "gross": "T.T.C."},
    ),
    "L07": Style(
        "Lora", "#2d5016", "classic", size=8.5, meta="grid", buyer="left", ship=True,
        totals="band", table="boxed", notes=("customer",),
        words={"order": "Bon de commande", "line_order": "BC", "gross": "Total à régler"},
    ),
    "L08": Style(
        "InstrumentSans", "#b23a48", "reverse", buyer="boxed", table="ruled", bank="top",
        columns=("code", "desc", "qty", "unit", "price", "rate", "line_order", "amount"),
        units={"H87": "pcs", "MTR": "ml"}, factor=True, dates=Dates.SHORT,
        words={"number": "{title} N°", "date": "Émise le", "net": "Montant total HT"},
    ),
    "L09": Style(
        "CrimsonPro", "#004b6b", "banner", size=10, table="zebra", vat_table=False,
        numbers=Numbers.DOT, ids_in_footer=True, repeat_header=False, notes=("note", "due"),
        words={"number": "Numéro", "date": "Date d'émission", "gross": "Net à payer"},
    ),
    "L10": Style(
        "WorkSans", "#5b3f8c", "minimal", buyer="left", meta="grid", table="plain",
        totals="right", suffix="", numbers=Numbers.SPACE, carry=True,
        columns=("line_order", "code", "desc", "qty", "unit", "price", "rate", "amount"),
        words={"line_order": "N° cde", "order": "Nos références de commande"},
    ),
    "L11": Style(
        "IBMPlexMono", "#7a4100", "centered", size=7.5, table="boxed", totals="left",
        bank="box", dates=Dates.ISO, notes=("customer", "due"), factor=True, ship=True,
        words={"number": "Pièce n°", "net": "Base totale HT", "vat": "Montant TVA total",
               "gross": "Montant à payer"},
    ),
    "S01": Style(
        "InstrumentSans", "#0b5563", "reverse", english=True, items="records",
        totals="left", numbers=Numbers.ENGLISH, dates=Dates.ENGLISH, suffix=" EUR",
        units={"H87": "pcs"}, notes=("note",),
    ),
    "S02": Style(
        "WorkSans", "#334155", "banner", size=8.5, landscape=True, items="cards",
        meta="grid", vat_table=False, notes=("customer",),
    ),
    "S03": Style(
        "Lora", "#6b2d5c", "minimal", totals="top", buyer="left", table="zebra",
        numbers=Numbers.DOT, dates=Dates.LONG, notes=("due", "delivered"),
        words={"gross": "Net à payer"},
    ),
    "S04": Style(
        "CrimsonPro", "#14532d", "centered", size=11, items="prose", meta="sentence",
        vat_table=False, totals="left", ids_in_footer=True, dates=Dates.LONG,
    ),
    "S05": Style(
        "IBMPlexMono", "#9a3412", "sidebar", size=7.5, landscape=True, english=True,
        table="boxed", totals="band", numbers=Numbers.ENGLISH, dates=Dates.ISO, suffix="",
        columns=("amount", "qty", "unit", "price", "rate", "desc", "code", "line_order"),
        units={"H87": "pcs"},
        notes=("delivered",),
    ),
}  # fmt: skip
