"""Kinds that only R10 catches, and ordinary invoices that are worded unusually.

A history carries the tag ``wording:<group>:<position>``. It names what its page and XML say
besides the values: titles, labels, mentions, footers. Nothing here changes a rule.
"""

import random
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from bap.contracts import (
    Adjustment,
    AdjustmentKind,
    Field,
    FileFormat,
    History,
    InvoiceDoc,
)
from bap.foundry.amounts import CENT, num, of, recompute


class Unseen(StrEnum):
    """Why an invoice that satisfies R1 to R9 is not owed, or not yet."""

    PRO_FORMA = "pro_forma"
    VOID = "void_document"
    FREE_SUPPLY = "free_supply"
    CONSIGNMENT = "consignment"
    DELIVERY_SLIP = "delivery_slip"


ORDINARY = "ordinary"
NO_XML = frozenset({Unseen.DELIVERY_SLIP})
"""No supplier sends these as an electronic invoice."""


@dataclass(frozen=True)
class Look:
    """What one document says in its own way. Texts use ``{date}``, ``{number}``, ``{ref}``."""

    title: str = ""
    """Empty: the title of the layout."""
    words: Mapping[str, str] = field(default_factory=dict[str, str])
    top: tuple[str, ...] = ()
    """Mentions above the lines, in bold."""
    bottom: tuple[str, ...] = ()
    """Mentions below the totals."""
    sign: str = ""
    """A label beside an empty box."""
    stamp: str = ""
    settled: tuple[str, str] | None = None
    """Labels of the amount taken off the total, and of the nil rest."""
    legal: str | None = None
    """Replaces the usual footer on late settlement. Empty: no such footer."""
    prefix: str = ""
    """Of a document number that is not from the invoice series."""
    type_code: str = "380"
    """UNTDID 1001."""
    ibans: bool = True
    charge: str = ""
    """What this supplier calls an extra charge."""


def _gross(label: str, **more: str) -> dict[str, str]:
    return {"gross": label, **more}


WORDINGS: dict[Unseen, tuple[Look, ...]] = {
    Unseen.PRO_FORMA: (
        Look(
            title="Facture pro forma",
            words=_gross("Total TTC"),
            top=(
                "Document établi à titre d'information. Il ne constitue pas une facture et "
                "n'ouvre pas droit à déduction de la TVA.",
            ),
            bottom=("La facture définitive vous sera adressée ultérieurement.",),
            prefix="PF",
            type_code="325",
            legal="",
        ),
        Look(
            title="Pro forma",
            words=_gross("Total TTC estimé"),
            bottom=("PRO FORMA : ne pas comptabiliser. Facture définitive à suivre.",),
            prefix="PRO",
            type_code="325",
        ),
        Look(
            title="Facture proforma",
            words=_gross("Montant TTC"),
            top=("Sans valeur comptable ni fiscale. Établie pour accord avant facturation.",),
            bottom=("Offre valable 30 jours à compter du {date}.",),
            sign="Bon pour accord (date, cachet et signature) :",
            prefix="PF",
            type_code="325",
            legal="",
        ),
        Look(
            title="Facture provisoire",
            words=_gross("Total TTC provisoire"),
            top=("Montants donnés à titre indicatif, sous réserve de la facture définitive.",),
            bottom=("Ce document n'est pas à régler.",),
            type_code="325",
        ),
        Look(
            words=_gross("Total TTC prévisionnel"),
            top=("PRO FORMA. Document préparatoire, ne vaut pas facture.",),
            prefix="PF",
            type_code="325",
        ),
    ),
    Unseen.VOID: (
        Look(
            bottom=("Facture annulée le {date}. Ne pas comptabiliser ni régler.",),
            stamp="ANNULÉE",
        ),
        Look(
            title="Facture annulée",
            top=("Pièce annulée par nos services : elle n'ouvre aucune créance.",),
        ),
        Look(
            top=(
                "Facture émise par erreur et annulée. Merci de la détruire et de ne pas la régler.",
            ),
        ),
        Look(
            bottom=("Document annulé dans notre comptabilité. Aucune somme n'est due à ce titre.",),
            stamp="ANNULÉ",
        ),
        Look(
            top=(
                "Document d'essai émis lors du changement de notre logiciel de facturation. "
                "Sans valeur : ne pas enregistrer ni régler.",
            ),
            stamp="SPÉCIMEN",
        ),
    ),
    Unseen.FREE_SUPPLY: (
        Look(
            words=_gross("Valeur TTC"),
            top=(
                "Remplacement sous garantie à la suite de votre réclamation : marchandises "
                "fournies sans frais.",
            ),
            bottom=("Valeur indiquée pour mémoire. Aucun règlement n'est attendu.",),
            settled=("Prise en charge au titre de la garantie", "Net à payer"),
        ),
        Look(
            title="Facture d'échantillons",
            words=_gross("Valeur totale TTC"),
            top=(
                "Échantillons gratuits, non destinés à la vente. Valeur déclarée pour "
                "l'assurance et le transport uniquement.",
            ),
            settled=("Gratuité", "Montant à payer"),
        ),
        Look(
            words=_gross("Total TTC"),
            bottom=(
                "Marchandises offertes à titre commercial. Valeur communiquée à titre "
                "indicatif : ne rien régler.",
            ),
            settled=("Offert par notre maison", "Reste à payer"),
        ),
        Look(
            title="Bon de gratuité",
            words=_gross("Total TTC"),
            top=(
                "Unités gratuites accordées au titre de notre opération de référencement, "
                "sans contrepartie financière.",
            ),
            settled=("Remise gratuité 100 %", "Total à payer"),
            prefix="GR",
            legal="",
        ),
        Look(
            words=_gross("Valeur pour mémoire TTC"),
            top=(
                "Renvoi gratuit après avarie au transport. Ces articles remplacent ceux déjà "
                "facturés et ne vous sont pas refacturés.",
            ),
        ),
    ),
    Unseen.CONSIGNMENT: (
        Look(
            title="Bon de mise en dépôt",
            words=_gross("Valeur du dépôt TTC"),
            top=(
                "Marchandises remises en dépôt-vente. Elles restent notre propriété et ne "
                "seront facturées qu'au fur et à mesure de vos ventes.",
            ),
            sign="Reçu en dépôt (nom et signature du dépositaire) :",
            prefix="DEP",
            type_code="395",
            legal="",
            ibans=False,
        ),
        Look(
            title="Facture de dépôt-vente",
            words=_gross("Total TTC du stock confié"),
            bottom=(
                "Stock confié : aucun montant n'est exigible avant la vente des articles. "
                "Relevé des ventes à nous transmettre en fin de mois.",
            ),
            prefix="DV",
            type_code="395",
        ),
        Look(
            title="Relevé de stock en dépôt",
            words=_gross("Valeur TTC en dépôt"),
            top=(
                "Situation au {date} du stock confié à votre établissement. Document "
                "d'inventaire, à ne pas régler.",
            ),
            prefix="DEP",
            type_code="395",
            legal="",
            ibans=False,
        ),
        Look(
            words=_gross("Total TTC"),
            top=(
                "Dépôt permanent : exigibilité à la consommation des articles. Les invendus "
                "sont repris sans frais.",
            ),
            type_code="395",
        ),
        Look(
            words=_gross("Total TTC du stock consigné"),
            bottom=(
                "Vente en consignation. Ne régler que les quantités vendues, à l'issue de "
                "l'inventaire du dépôt.",
            ),
        ),
    ),
    Unseen.DELIVERY_SLIP: (
        Look(
            title="Bon de livraison",
            words=_gross("Total TTC", date="Date", buyer="Destinataire"),
            bottom=(
                "Ce bon de livraison ne tient pas lieu de facture. La facture vous sera "
                "adressée séparément.",
            ),
            sign="Reçu conforme (nom, date, signature) :",
            prefix="BL",
            legal="",
            ibans=False,
        ),
        Look(
            title="Bordereau de livraison",
            words=_gross("Valeur TTC", date="Date", buyer="Destinataire"),
            top=(
                "Document de transport joint à la marchandise. Prix communiqués à titre indicatif.",
            ),
            sign="Signature et cachet du réceptionnaire :",
            prefix="BL",
            legal="",
            ibans=False,
        ),
        Look(
            title="Bon de livraison chiffré",
            words=_gross("Total TTC", date="Date", buyer="Destinataire"),
            bottom=(
                "Facturation récapitulative en fin de mois : merci de ne pas régler sur ce bon.",
            ),
            sign="Visa réception :",
            prefix="BL",
            legal="",
            ibans=False,
        ),
        Look(
            title="Bon de livraison valorisé",
            words=_gross("Montant TTC", date="Date", buyer="Destinataire"),
            top=(
                "À conserver pour le contrôle à réception. Ne pas comptabiliser : une facture "
                "mensuelle reprendra cette livraison.",
            ),
            prefix="BL",
            legal="",
            ibans=False,
        ),
        Look(
            title="Avis de livraison",
            words=_gross("Valeur TTC", date="Date", buyer="Destinataire"),
            bottom=(
                "Merci de vérifier les colis et de signaler tout écart sous 48 heures. "
                "Facture à suivre.",
            ),
            sign="Émargement du client :",
            prefix="AL",
            legal="",
            ibans=False,
        ),
    ),
}

ORDINARY_WORDINGS: tuple[Look, ...] = (
    Look(
        title="Facture de vente",
        words={"desc": "Libellé", "price": "Tarif unitaire HT", "gross": "Montant total dû"},
        bottom=("TVA acquittée sur les débits.",),
        charge="Participation aux frais de transport",
    ),
    Look(
        words={"buyer": "Doit :", "gross": "Total à payer TTC"},
        bottom=(
            "Réserve de propriété : les marchandises restent la propriété du vendeur "
            "jusqu'au règlement intégral du prix.",
        ),
        charge="Éco-contribution emballages",
    ),
    Look(
        title="Facture définitive",
        top=("Fait suite à notre pro forma n° PF-{ref}, qu'elle annule et remplace.",),
        charge="Surcharge gazole",
    ),
    Look(
        title="Facture - Bon de livraison",
        words={"qty": "Qté livrée", "gross": "Net à régler"},
        top=("La présente facture accompagne la marchandise et vaut bon de livraison.",),
        sign="Reçu conforme :",
        charge="Forfait manutention",
    ),
    Look(
        title="Facture commerciale",
        words={"date": "Fait le", "order": "Vos références", "net": "Base HT totale"},
        bottom=("Marchandises voyageant aux risques et périls du destinataire.",),
        charge="Frais de préparation de commande",
    ),
    Look(
        title="Facture récapitulative",
        top=("Récapitulatif des livraisons effectuées à ce jour, à régler à l'échéance.",),
        words={"gross": "Solde à régler"},
        charge="Contribution logistique",
    ),
    Look(
        title="Facture détaillée",
        bottom=("Aucun escompte n'est accordé en cas de règlement avant l'échéance.",),
        words={"gross": "Montant à régler"},
        legal="Tout retard entraîne de plein droit des intérêts au taux BCE majoré de 10 points.",
        charge="Livraison express",
    ),
    Look(
        title="Facture originale",
        words={"desc": "Produit", "amount": "Montant", "iban": "Domiciliation - IBAN"},
        bottom=("Aucun acompte n'a été versé sur cette commande.",),
        charge="Port et emballage",
    ),
    Look(
        title="Votre facture",
        words={"buyer": "Client", "gross": "Montant TTC à régler"},
        bottom=(
            "Merci de votre confiance. Des échantillons de nos nouveautés sont joints "
            "gracieusement au colis et ne sont pas facturés.",
        ),
        charge="Participation palette",
    ),
    Look(
        title="Facture de marchandises",
        words={"number": "Notre référence", "buyer": "Adressée à"},
        bottom=("Emballages perdus, non repris. Toute réclamation est à formuler sous 8 jours.",),
        legal=(
            "Escompte : néant. En cas de retard, indemnité forfaitaire de 40\u00a0€ et intérêts "
            "au taux légal triplé."
        ),
        charge="Emballages perdus",
    ),
    Look(
        title="Facture d'expédition",
        top=("Marchandises expédiées par notre transporteur.",),
        words={"code": "Code article", "net": "Montant HT total"},
        charge="Frais d'expédition",
    ),
    Look(
        bottom=("Option pour le paiement de la TVA d'après les débits.",),
        words={"gross": "Net à payer TTC", "due": "À régler avant le"},
        charge="Contribution transport",
    ),
    Look(
        title="Facture de livraison",
        words={"order": "Suite à votre commande", "price": "Prix net HT"},
        top=("Conforme à votre bon de commande et à notre livraison.",),
        charge="Participation livraison",
    ),
    Look(
        title="Facture à échéance",
        bottom=(
            "Règlement par virement à l'échéance, en rappelant le numéro {number}. Cette "
            "facture ne fera l'objet d'aucune relance avant cette date.",
        ),
        words={"gross": "Montant à échéance TTC"},
        charge="Contribution environnementale",
    ),
    Look(
        title="Facture client",
        words={"qty": "Nombre", "desc": "Détail", "gross": "Total dû TTC"},
        bottom=("Avoir à déduire : néant.",),
        charge="Droit de colis",
    ),
    Look(
        title="Facture de fournitures",
        top=("Valeur en votre aimable règlement.",),
        words={"gross": "En votre aimable règlement"},
        charge="Indexation carburant",
    ),
)


def look_of(history: History) -> Look | None:
    """What the tag of the history names, or None for the usual wording."""
    for tag in history.tags:
        if tag.startswith("wording:"):
            _, group, position = tag.split(":")
            looks = ORDINARY_WORDINGS if group == ORDINARY else WORDINGS[Unseen(group)]
            return looks[int(position)]
    return None


def kind_of(history: History) -> Unseen | None:
    """The kind of document that the page and the XML show, if it is one of these."""
    for tag in history.tags:
        if tag.startswith("wording:"):
            group = tag.split(":")[1]
            return None if group == ORDINARY else Unseen(group)
    return None


def _on_both(history: History, update: dict[str, object]) -> History:
    return history.model_copy(
        update={
            "page": None if history.page is None else history.page.model_copy(update=update),
            "xml": None if history.xml is None else history.xml.model_copy(update=update),
        }
    )


def _page_only(history: History, rng: random.Random) -> History:
    """The same document as a PDF or a scan."""
    if history.xml is None:
        return history
    return history.model_copy(
        update={
            "file_format": rng.choice((FileFormat.PDF, FileFormat.PDF, FileFormat.SCAN)),
            "layout": history.layout or f"L{rng.randint(1, 11):02d}",
            "page": history.page or history.xml,
            "xml": None,
        }
    )


def apply(kind: Unseen, history: History, rng: random.Random) -> History:
    """A clean history, worded as a document of this kind. Its values stay owed to the letter."""
    position = rng.randrange(len(WORDINGS[kind]))
    look = WORDINGS[kind][position]
    if kind in NO_XML:
        history = _page_only(history, rng)
    doc = history.page or history.xml
    assert doc
    update: dict[str, object] = {}
    if look.prefix:
        digits = "".join(c for c in doc.number.value or "" if c.isdigit())[-4:]
        update["number"] = Field[str](value=f"{look.prefix}-2026-{digits}")
    if not look.ibans:
        update["ibans"] = ()
    history = _on_both(history, update)
    return history.model_copy(update={"tags": (*history.tags, f"wording:{kind}:{position}")})


def _named_charge(doc: InvoiceDoc, label: str, amount: Decimal) -> InvoiceDoc:
    """All extra charges as one under this name; ``amount`` if there is none. Two charges under
    different names could read as the same service billed twice."""
    charges = [a for a in doc.adjustments if a.kind is AdjustmentKind.CHARGE]
    others = tuple(a for a in doc.adjustments if a.kind is not AdjustmentKind.CHARGE)
    name = Field[str](value=label)
    if len(charges) == 1:
        renamed = tuple(
            a.model_copy(update={"label": name}) if a.kind is AdjustmentKind.CHARGE else a
            for a in doc.adjustments
        )
        return doc.model_copy(update={"adjustments": renamed})
    one = Adjustment(
        kind=AdjustmentKind.CHARGE,
        label=name,
        amount=num(sum((of(a.amount) for a in charges), Decimal(0)) if charges else amount),
        vat_rate=charges[0].vat_rate if charges else doc.lines[0].vat_rate,
    )
    return recompute(doc.model_copy(update={"adjustments": (one, *others)}))


def reword(history: History, rng: random.Random) -> History:
    """A clean history in one of the unusual wordings. It stays clean."""
    position = rng.randrange(len(ORDINARY_WORDINGS))
    label = ORDINARY_WORDINGS[position].charge
    amount = rng.randint(450, 2500) * CENT
    tags = history.tags
    if label and rng.random() < 0.7:
        doc = history.page or history.xml
        assert doc
        if sum(a.kind is AdjustmentKind.CHARGE for a in doc.adjustments) != 1:
            # Adding up again removes a harmless rounding difference.
            tags = tuple(t for t in tags if t != "oddity:rounding_cent")
        history = history.model_copy(
            update={
                "page": None
                if history.page is None
                else _named_charge(history.page, label, amount),
                "xml": None if history.xml is None else _named_charge(history.xml, label, amount),
            }
        )
    return history.model_copy(update={"tags": (*tags, f"wording:{ORDINARY}:{position}")})
