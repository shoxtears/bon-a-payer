"""What an arm returns before any conversion: each value as printed, "" when it is not there.

The keys are short to save output tokens. An empty string stands for "not on the page" because
Claude 5.5 models allow only 16 nullable parameters in an output schema.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Party(_Closed):
    n: str
    siren: str
    siret: str
    vat: str


class Line(_Closed):
    a: str
    d: str
    q: str
    u: str
    p: str
    v: str
    t: str
    o: str


class Adjustment(_Closed):
    k: Literal["charge", "allowance"]
    l: str  # noqa: E741
    a: str
    v: str


class VatRow(_Closed):
    r: str
    b: str
    t: str


class Printed(_Closed):
    no: str
    date: str
    cur: str
    s: Party
    b: Party
    po: list[str]
    l: list[Line]  # noqa: E741
    adj: list[Adjustment]
    vt: list[VatRow]
    net: str
    tax: str
    gross: str
    iban: list[str]
