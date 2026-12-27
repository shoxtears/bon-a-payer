"""Names of the problems and harmless oddities a history can carry."""

from enum import StrEnum


class Problem(StrEnum):
    """A reason why the invoice must be held."""

    EXACT_DUPLICATE = "exact_duplicate"
    REISSUED_DUPLICATE = "reissued_duplicate"
    PRICE_ABOVE_ORDER = "price_above_order"
    QUANTITY_ABOVE_RECEIPT = "quantity_above_receipt"
    CUMULATIVE_OVERBILLING = "cumulative_overbilling"
    WRONG_VAT_RATE = "wrong_vat_rate"
    TOTALS_MISMATCH = "totals_mismatch"
    CHANGED_BANK_ACCOUNT = "changed_bank_account"
    SUPPLIER_ID_MISMATCH = "supplier_id_mismatch"
    ORDER_MISSING_OR_CLOSED = "order_missing_or_closed"
    XML_PAGE_MISMATCH = "xml_page_mismatch"
    WRONG_BUYER = "wrong_buyer"


class Oddity(StrEnum):
    """Unusual but acceptable. An invoice with any of these may still be approved."""

    ROUNDING_CENT = "rounding_cent"
    BANK_CHANGE = "bank_change"
    PARTIAL_DELIVERY = "partial_delivery"
    UNUSUAL_VAT = "unusual_vat"
    EXTRA_CHARGE = "extra_charge"
    ALLOWANCE = "allowance"
    TRADING_NAME = "trading_name"
    CALL_OFF = "call_off"
    PRICE_ABOVE = "price_above"
    PRICE_BELOW = "price_below"
    SEVERAL_ORDERS = "several_orders"
    OVER_ORDERED = "over_ordered"
    OVER_RECEIPT = "over_receipt"
    SECOND_DELIVERY = "second_delivery"
    SEVERAL_ACCOUNTS = "several_accounts"
