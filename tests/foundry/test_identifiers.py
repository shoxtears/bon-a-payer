from schwifty import IBAN

from bap.foundry import CLEAN, generate
from bap.foundry import identifiers as ids

# Company numbers are the valid examples in the doctests of python-stdnum (fr.siren, fr.siret,
# fr.tva, de.vat, be.vat, it.iva, es.cif), which cites the official registries. IBANs are the
# examples of the SWIFT IBAN registry.


def test_siren_siret_and_french_vat_match_published_examples() -> None:
    assert ids.siren("40483304") == "404833048"
    assert ids.siret("732829320", "0007") == "73282932000074"
    assert ids.french_vat_id("303265045") == "FR40303265045"


def test_ibans_match_the_swift_registry_examples() -> None:
    assert ids.iban("FR", "20041010050500013M02606") == "FR1420041010050500013M02606"
    assert ids.french_iban("30006", "00001", "12345678901") == "FR7630006000011234567890189"
    assert ids.german_iban("37040044", "0532013000") == "DE89370400440532013000"
    assert ids.belgian_iban("539", "0075470") == "BE68539007547034"
    assert ids.italian_iban("05428", "11101", "000000123456") == "IT60X0542811101000000123456"
    assert ids.spanish_iban("2100", "0418", "0200051332") == "ES9121000418450200051332"


def test_eu_vat_check_digits_match_published_examples() -> None:
    assert ids.german_vat_id("13669597") == "DE136695976"
    assert ids.belgian_vat_id("04287594") == "BE0428759497"
    assert ids.italian_vat_id("0074311015") == "IT00743110157"
    # The CIF control digit does not depend on the leading letter (published as J99216582).
    assert ids.spanish_vat_id("9921658") == "ESB99216582"


def test_generated_identifiers_are_valid() -> None:
    countries: set[str] = set()
    for seed in range(600):
        history = generate(seed, CLEAN)
        supplier = history.records.suppliers[0]
        company = supplier.company
        assert company.vat_id is not None
        countries.add(company.vat_id[:2])
        for account in supplier.accounts:
            IBAN(account.iban, validate_bban=True)
            assert account.iban.startswith(company.vat_id[:2])
        if company.siren is None:
            continue
        assert company.siren.startswith("0")
        assert company.siren == ids.siren(company.siren[:8])
        assert company.vat_id == ids.french_vat_id(company.siren)
        assert all(a.iban[4:6] == "99" for a in supplier.accounts)
        for doc in (history.page, history.xml):
            if doc and doc.supplier.siret.value:
                siret = doc.supplier.siret.value
                assert siret == ids.siret(company.siren, siret[9:13])
    assert countries == {"FR", "DE", "BE", "IT", "ES"}
