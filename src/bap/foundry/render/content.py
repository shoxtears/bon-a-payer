"""What a document says besides the values of the history.

Addresses, terms and reference numbers are invented here, the same every time for the same
supplier or history. No rule of the policy reads them.
"""

import random
from dataclasses import dataclass
from datetime import date, timedelta

from bap.contracts import History, InvoiceDoc
from bap.foundry.unseen import look_of

BUYER_ADDRESS = ("12 rue des Teinturiers", "69002", "Lyon")
WAREHOUSE = ("4 chemin des Oliviers", "69960", "Corbas")
STREETS = {
    "FR": ("rue de la Gare", "avenue des Acacias", "chemin du Moulin", "boulevard Carnot",
           "route de Vienne", "impasse des Tanneurs", "rue Pasteur", "allée des Frênes"),
    "DE": ("Gartenstraße", "Hauptstraße", "Lindenweg", "Industriestraße"),
    "BE": ("rue de la Station", "chaussée de Namur", "Kerkstraat"),
    "IT": ("Via Roma", "Via Garibaldi", "Via dei Mille"),
    "ES": ("Calle Mayor", "Calle del Sol", "Avenida de la Paz"),
}  # fmt: skip
CITIES = {
    "FR": (("38200", "Vienne"), ("26000", "Valence"), ("21000", "Dijon"), ("44000", "Nantes"),
           ("31000", "Toulouse"), ("59000", "Lille"), ("67000", "Strasbourg"),
           ("13015", "Marseille")),
    "DE": (("79098", "Freiburg"), ("50667", "Köln"), ("70173", "Stuttgart")),
    "BE": (("4000", "Liège"), ("5000", "Namur"), ("9000", "Gent")),
    "IT": (("10121", "Torino"), ("37121", "Verona"), ("43121", "Parma")),
    "ES": (("08001", "Barcelona"), ("46001", "Valencia"), ("50001", "Zaragoza")),
}  # fmt: skip
FACTORS = ("Crédit Affacturage Lumière", "Factor Rhodanien", "Société d'Affacturage du Levant")


@dataclass(frozen=True)
class Address:
    street: str
    postcode: str
    city: str
    country: str

    def lines(self) -> list[str]:
        tail = [] if self.country == "FR" else [COUNTRY_NAMES[self.country]]
        return [self.street, f"{self.postcode} {self.city}", *tail]


COUNTRY_NAMES = {"DE": "Allemagne", "BE": "Belgique", "IT": "Italie", "ES": "Espagne"}


@dataclass(frozen=True)
class Distractors:
    """Values that look like ones the policy reads and mean something else."""

    delivery_note: str
    customer_number: str
    due_date: date
    factor: str


def printed_document(history: History) -> InvoiceDoc:
    if history.page is None:
        raise ValueError("this history has no page")
    return history.page


def title(history: History) -> str | None:
    """The document title a tag asks for, or None for an ordinary invoice."""
    look = look_of(history)
    if look and look.title:
        return look.title
    return next((t.removeprefix("title:") for t in history.tags if t.startswith("title:")), None)


def supplier_country(history: History) -> str:
    company = history.records.suppliers[0].company
    return (company.vat_id or "FR")[:2]


def supplier_address(history: History) -> Address:
    rng = random.Random(f"address:{history.records.suppliers[0].supplier_id}")  # noqa: S311
    return _address(rng, supplier_country(history))


def buyer_address(history: History, buyer_siren: str | None) -> Address:
    """Ours, unless the invoice is made out to another company number."""
    if buyer_siren in (None, history.records.buyer.siren):
        return Address(*BUYER_ADDRESS, "FR")
    return _address(random.Random(f"address:{buyer_siren}"), "FR")  # noqa: S311


def _address(rng: random.Random, country: str) -> Address:
    street = rng.choice(STREETS[country])
    number = rng.randint(1, 180)
    line = f"{street} {number}" if country in ("DE", "BE") else f"{number} {street}"
    return Address(line, *rng.choice(CITIES[country]), country)


def due_date(history: History, issued: date) -> date:
    """The supplier's usual terms."""
    rng = random.Random(f"terms:{history.records.suppliers[0].supplier_id}")  # noqa: S311
    return issued + timedelta(days=rng.choice((15, 30, 45, 60)))


def delivery_date(history: History, issued: date) -> date:
    rng = random.Random(f"delivery:{history.seed}")  # noqa: S311
    return issued - timedelta(days=rng.randint(0, 6))


def mentions(history: History, texts: tuple[str, ...], written: str) -> list[str]:
    """``texts`` with the issue date as ``written``, the invoice number and a reference number of
    this history."""
    doc = history.page or history.xml
    assert doc
    ref = random.Random(f"ref:{history.seed}").randrange(10**6)  # noqa: S311
    number = doc.number.value or ""
    return [t.format(date=written, number=number, ref=f"{ref:06d}") for t in texts]


def distractors(history: History) -> Distractors:
    doc = history.page or history.xml
    assert doc
    assert doc.issue_date.value
    note = random.Random(f"note:{history.seed}")  # noqa: S311
    customer = random.Random(f"customer:{history.records.suppliers[0].supplier_id}")  # noqa: S311
    # The prefixes BL and CL occur in no style of order or invoice numbers.
    return Distractors(
        delivery_note=f"BL{note.randrange(10**6):06d}",
        customer_number=f"CL{customer.randrange(10**5):05d}",
        due_date=due_date(history, doc.issue_date.value),
        factor=customer.choice(FACTORS),
    )
