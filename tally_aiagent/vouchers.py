"""Voucher shapes.

Sign convention, which Tally documents nowhere obvious and which is the source
of most import bugs:

    negative AMOUNT = debit        positive AMOUNT = credit

A purchase debits the goods and credits the supplier. A sale credits the goods
and debits the customer. A journal must sum to zero.

MATURITY — read before using this in anger:

    purchase()  Verified against real vouchers, to the paisa, in daily use.
    sales()     Follows the documented shape. NOT verified against a real
                Tally sales voucher. Post one to a test company first.
    journal()   Follows the documented shape. NOT verified against a real
                Tally journal voucher. Post one to a test company first.

The gate and the read-back verification apply identically to all three, which
is what makes trying the unverified ones survivable: prepare() will refuse
unknown names, and post(verify=...) reads the voucher back and tells you
whether Tally stored what you meant.
"""
import warnings
from dataclasses import dataclass, field
from decimal import Decimal

from .money import exact, money
from .xml_util import esc

UNVERIFIED = (
    "{kind}() has not been verified against a real Tally voucher. "
    "Post to a test company first and check the read-back report. "
    "See the MATURITY note in tally_aiagent/vouchers.py."
)


@dataclass
class Line:
    """One inventory line.

    Give either `rate` (already in the company's base currency) or
    `unit_cost` + `currency_rate` for a foreign-currency purchase.

    `item` is whatever your system calls it. The gate resolves it against
    Tally's master list and writes Tally's spelling, not yours.
    """

    item: str
    qty: Decimal | int | str
    rate: Decimal | int | str | None = None
    unit_cost: Decimal | int | str | None = None
    currency_rate: Decimal | int | str | None = None
    unit: str | None = None
    discount_pct: Decimal | int | str | None = None  # a sale's trade discount, as Tally's Disc % column

    # filled in by prepare()
    tally_item: str | None = None
    resolved_rate: Decimal | None = None
    amount: Decimal | None = None
    resolved_unit: str | None = None

    def compute(self) -> tuple[Decimal, Decimal]:
        """Return (rate, amount). Rate is rounded before multiplying — see money.py."""
        if self.rate is not None:
            rate = money(self.rate)
        elif self.unit_cost is not None and self.currency_rate is not None:
            rate = money(exact(self.unit_cost) * exact(self.currency_rate))
        else:
            raise ValueError(
                f"Line {self.item!r} needs either rate, or unit_cost plus currency_rate."
            )
        if self.discount_pct in (None, ""):
            return rate, money(rate * exact(self.qty))
        discount = exact(self.discount_pct)
        if not Decimal("0") <= discount < Decimal("100"):
            raise ValueError(f"Line {self.item!r}: discount must be from 0 to under 100 per cent.")
        # Tally's own arithmetic: rate x qty, less the discount, rounded once (as a typed sale reads back)
        return rate, money(rate * exact(self.qty) * (Decimal("100") - discount) / Decimal("100"))


@dataclass
class Party:
    """Who is billed, or where the goods go, as printed on a GST invoice.

    `state` is the state's name as Tally spells it ("Maharashtra"). For the
    buyer, these are the voucher's own party details (PARTYGSTIN, STATENAME,
    ADDRESS.LIST); for the consignee, the ship-to block. Tally copies the
    buyer's from the ledger when a person types the invoice, but an imported
    voucher holds only what it is sent, and GST returns read the voucher.
    """

    name: str
    address: list[str] = field(default_factory=list)
    state: str | None = None
    gstin: str | None = None
    pincode: str | None = None
    country: str = "India"
    registration_type: str | None = None  # Regular, Composition, Unregistered/Consumer: as Tally names it


@dataclass
class Registration:
    """Your own GST registration the sale is made under, as Tally names it
    (e.g. "Maharashtra Registration"), with its GSTIN and state."""

    name: str
    gstin: str
    state: str
    registration_type: str = "Regular"


@dataclass
class Charge:
    """A non-inventory ledger line — freight, handling, insurance, a discount.

    `amount` is always positive; the voucher kind decides which side it lands on.
    """

    ledger: str
    amount: Decimal | int | str
    tally_ledger: str | None = None
    # A GST duty ledger (Output CGST/SGST/IGST): its amount is also written as the amount Tally itself
    # computes (VATEXPAMOUNT), as a typed invoice stores it. Without it Tally treats the tax as typed over
    # and marks the voucher's GST status "uncertain", which GSTR-1 leaves out (a live sale read back so).
    tax: bool = False


@dataclass
class Entry:
    """One side of a journal voucher."""

    ledger: str
    amount: Decimal | int | str
    side: str  # "debit" or "credit"
    tally_ledger: str | None = None

    def __post_init__(self):
        if self.side not in ("debit", "credit"):
            raise ValueError(f"side must be 'debit' or 'credit', got {self.side!r}")


@dataclass
class Voucher:
    """A voucher waiting to be gated, priced and posted.

    Build one with Voucher.purchase(), .sales() or .journal() rather than
    constructing it directly.
    """

    kind: str
    voucher_number: str
    date: str  # YYYYMMDD
    voucher_type: str  # the voucher type name as spelled in Tally

    party: str | None = None
    lines: list[Line] = field(default_factory=list)
    charges: list[Charge] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)

    item_ledger: str | None = None  # Purchase Accounts / Sales Accounts
    reference: str = ""
    reference_date: str | None = None
    narration: str = ""
    country: str | None = None

    round_off_ledger: str | None = None
    invoice_total: Decimal | int | str | None = None

    # GST invoice details (sales); all optional, and nothing is written for those left out
    buyer: Party | None = None
    consignee: Party | None = None
    place_of_supply: str | None = None
    registration: Registration | None = None
    bill_reference: str | None = None  # a bill-wise "New Ref" on the party, under this name

    # filled in by prepare()
    tally_party: str | None = None
    tally_item_ledger: str | None = None
    goods: Decimal = Decimal("0.00")
    charges_total: Decimal = Decimal("0.00")
    round_off: Decimal = Decimal("0.00")
    party_total: Decimal = Decimal("0.00")
    prepared: bool = False

    @classmethod
    def purchase(
        cls,
        voucher_number: str,
        date: str,
        party: str,
        lines: list[Line],
        item_ledger: str,
        voucher_type: str = "Purchase",
        charges: list[Charge] | None = None,
        reference: str = "",
        reference_date: str | None = None,
        narration: str = "",
        country: str | None = None,
        round_off_ledger: str | None = None,
        invoice_total=None,
    ) -> "Voucher":
        """A purchase (supplier bill). Debits stock and the purchase ledger,
        credits the supplier.

        `item_ledger` is YOUR chart of accounts — whatever the purchase ledger is
        called in your Tally, e.g. "Purchase Accounts". There is deliberately no
        default: a wrong-but-plausible default would be posted without anyone
        noticing.

        `invoice_total` plus `round_off_ledger` pins the party total to the
        supplier's own invoice and books the residue as rounding.
        """
        return cls(
            kind="purchase",
            voucher_number=voucher_number,
            date=date,
            voucher_type=voucher_type,
            party=party,
            lines=list(lines),
            charges=list(charges or []),
            item_ledger=item_ledger,
            reference=reference,
            reference_date=reference_date,
            narration=narration,
            country=country,
            round_off_ledger=round_off_ledger,
            invoice_total=invoice_total,
        )

    @classmethod
    def sales(
        cls,
        voucher_number: str,
        date: str,
        party: str,
        lines: list[Line],
        item_ledger: str,
        voucher_type: str = "Sales",
        charges: list[Charge] | None = None,
        reference: str = "",
        reference_date: str | None = None,
        narration: str = "",
        round_off_ledger: str | None = None,
        invoice_total=None,
        buyer: Party | None = None,
        consignee: Party | None = None,
        place_of_supply: str | None = None,
        registration: Registration | None = None,
        bill_reference: str | None = None,
    ) -> "Voucher":
        """A sale (customer invoice). Credits stock and the sales ledger,
        debits the customer.

        For a GST invoice give `buyer` (bill to), `consignee` (ship to; defaults
        to nothing, not to the buyer), `place_of_supply` (a state name),
        `registration` (your own) and, for a bill-wise party ledger,
        `bill_reference` (usually the invoice number). GST itself goes in as
        charges on your output tax ledgers: the amounts are yours, not
        recomputed by Tally on import.

        NOT verified against a real Tally sales voucher — see MATURITY above.
        """
        warnings.warn(UNVERIFIED.format(kind="sales"), UserWarning, stacklevel=2)
        return cls(
            kind="sales",
            voucher_number=voucher_number,
            date=date,
            voucher_type=voucher_type,
            party=party,
            lines=list(lines),
            charges=list(charges or []),
            item_ledger=item_ledger,
            reference=reference,
            reference_date=reference_date,
            narration=narration,
            round_off_ledger=round_off_ledger,
            invoice_total=invoice_total,
            buyer=buyer,
            consignee=consignee,
            place_of_supply=place_of_supply,
            registration=registration,
            bill_reference=bill_reference,
        )

    @classmethod
    def journal(
        cls,
        voucher_number: str,
        date: str,
        entries: list[Entry],
        voucher_type: str = "Journal",
        narration: str = "",
        reference: str = "",
    ) -> "Voucher":
        """A journal voucher — ledger entries only, no inventory.

        Debits must equal credits; prepare() refuses an unbalanced voucher.

        NOT verified against a real Tally journal voucher — see MATURITY above.
        """
        warnings.warn(UNVERIFIED.format(kind="journal"), UserWarning, stacklevel=2)
        return cls(
            kind="journal",
            voucher_number=voucher_number,
            date=date,
            voucher_type=voucher_type,
            entries=list(entries),
            narration=narration,
            reference=reference,
        )

    # ------------------------------------------------------------------ XML

    def body(self) -> str:
        """The <TALLYMESSAGE> for this voucher. Contains no credentials, so it
        is safe to print, log, diff or hand to an agent for review.

        Element order follows a voucher shape verified in production against a
        real Tally. Tally appears to parse these header fields by name rather
        than by position, but "appears to" is not a reason to reorder working
        XML, so the proven sequence is kept deliberately.
        """
        if not self.prepared:
            from .errors import NotPrepared

            raise NotPrepared(
                "Voucher has not passed the gate. Call tally.prepare(voucher) "
                "first — it resolves every name against Tally and computes the "
                "money. Nothing should ever be built from unresolved names."
            )
        invoice = self.kind != "journal"
        parts = [
            f'<VOUCHER VCHTYPE="{esc(self.voucher_type)}" ACTION="Create"'
            + (' OBJVIEW="Invoice Voucher View">' if invoice else ">"),
            f"<DATE>{self.date}</DATE>",
            f"<EFFECTIVEDATE>{self.date}</EFFECTIVEDATE>",
        ]
        if self.reference_date:
            parts.append(f"<REFERENCEDATE>{self.reference_date}</REFERENCEDATE>")
        if self.reference:
            parts.append(f"<REFERENCE>{esc(self.reference)}</REFERENCE>")
        parts.append(f"<NARRATION>{esc(self.narration)}</NARRATION>")
        parts.append(f"<VOUCHERTYPENAME>{esc(self.voucher_type)}</VOUCHERTYPENAME>")
        parts.append(f"<VOUCHERNUMBER>{esc(self.voucher_number)}</VOUCHERNUMBER>")

        if invoice:
            parts.extend(
                [
                    f"<PARTYNAME>{esc(self.tally_party)}</PARTYNAME>",
                    f"<PARTYLEDGERNAME>{esc(self.tally_party)}</PARTYLEDGERNAME>",
                    f"<BASICBASEPARTYNAME>{esc(self.tally_party)}</BASICBASEPARTYNAME>",
                ]
            )
            if self.country:
                parts.append(f"<COUNTRYOFRESIDENCE>{esc(self.country)}</COUNTRYOFRESIDENCE>")
            parts.extend(self._gst_details())
            parts.extend(
                [
                    "<PERSISTEDVIEW>Invoice Voucher View</PERSISTEDVIEW>",
                    "<VCHENTRYMODE>Item Invoice</VCHENTRYMODE>",
                    "<ISINVOICE>Yes</ISINVOICE>",
                ]
            )
        parts.append("<ISDELETED>No</ISDELETED>")
        parts.append("<ISCANCELLED>No</ISCANCELLED>")

        parts.extend(self._journal_entries() if not invoice else self._invoice_body())
        parts.append("</VOUCHER>")
        return '<TALLYMESSAGE xmlns:UDF="TallyUDF">' + "".join(parts) + "</TALLYMESSAGE>"

    def _gst_details(self) -> list[str]:
        """Party, consignee, place of supply and own registration, in the
        element names a real Tally sales voucher exports. Empty when none is
        given, so a purchase is byte-for-byte what it always was."""
        parts = []
        reg = self.registration
        if reg:
            parts.extend(
                [
                    f'<GSTREGISTRATION TAXTYPE="GST" TAXREGISTRATION="{esc(reg.gstin)}">{esc(reg.name)}</GSTREGISTRATION>',
                    f"<CMPGSTIN>{esc(reg.gstin)}</CMPGSTIN>",
                    f"<CMPGSTREGISTRATIONTYPE>{esc(reg.registration_type)}</CMPGSTREGISTRATIONTYPE>",
                    f"<CMPGSTSTATE>{esc(reg.state)}</CMPGSTSTATE>",
                ]
            )
        b = self.buyer
        if b:
            parts.append(_address_list("ADDRESS.LIST", "ADDRESS", b.address))
            parts.append(f"<PARTYMAILINGNAME>{esc(b.name)}</PARTYMAILINGNAME>")
            if b.registration_type:
                parts.append(f"<GSTREGISTRATIONTYPE>{esc(b.registration_type)}</GSTREGISTRATIONTYPE>")
            if b.state:
                parts.append(f"<STATENAME>{esc(b.state)}</STATENAME>")
            if any(l.discount_pct not in (None, "") for l in self.lines):
                parts.append("<DISCOUNTFORMAT>Percentage</DISCOUNTFORMAT>")
            if not self.country and b.country:
                parts.append(f"<COUNTRYOFRESIDENCE>{esc(b.country)}</COUNTRYOFRESIDENCE>")
            if b.gstin:
                parts.append(f"<PARTYGSTIN>{esc(b.gstin)}</PARTYGSTIN>")
            if b.pincode:
                parts.append(f"<PARTYPINCODE>{esc(b.pincode)}</PARTYPINCODE>")
        c = self.consignee
        if c:
            parts.append(_address_list("BASICBUYERADDRESS.LIST", "BASICBUYERADDRESS", c.address))
            parts.append(f"<BASICBUYERNAME>{esc(c.name)}</BASICBUYERNAME>")
            parts.append(f"<CONSIGNEEMAILINGNAME>{esc(c.name)}</CONSIGNEEMAILINGNAME>")
            if c.gstin:
                parts.append(f"<CONSIGNEEGSTIN>{esc(c.gstin)}</CONSIGNEEGSTIN>")
            if c.state:
                parts.append(f"<CONSIGNEESTATENAME>{esc(c.state)}</CONSIGNEESTATENAME>")
            if c.pincode:
                parts.append(f"<CONSIGNEEPINCODE>{esc(c.pincode)}</CONSIGNEEPINCODE>")
            if c.country:
                parts.append(f"<CONSIGNEECOUNTRYNAME>{esc(c.country)}</CONSIGNEECOUNTRYNAME>")
        if self.place_of_supply:
            parts.append(f"<PLACEOFSUPPLY>{esc(self.place_of_supply)}</PLACEOFSUPPLY>")
        return parts

    def _invoice_body(self) -> list[str]:
        buying = self.kind == "purchase"
        # Goods: debit on a purchase (negative), credit on a sale (positive).
        goods_sign = "-" if buying else ""
        deemed_positive = "Yes" if buying else "No"
        parts = []
        for line in self.lines:
            unit = line.resolved_unit or "Nos"
            parts.append(
                "<ALLINVENTORYENTRIES.LIST>"
                f"<STOCKITEMNAME>{esc(line.tally_item)}</STOCKITEMNAME>"
                f"<ISDEEMEDPOSITIVE>{deemed_positive}</ISDEEMEDPOSITIVE>"
                f"<ISLASTDEEMEDPOSITIVE>{deemed_positive}</ISLASTDEEMEDPOSITIVE>"
                "<ISAUTONEGATE>No</ISAUTONEGATE>"
                f"<RATE>{line.resolved_rate}/{esc(unit)}</RATE>"
                + (f"<DISCOUNT>{_plain(line.discount_pct)}</DISCOUNT>" if line.discount_pct not in (None, "") else "")
                + f"<AMOUNT>{goods_sign}{line.amount}</AMOUNT>"
                f"<ACTUALQTY> {line.qty} {esc(unit)}</ACTUALQTY>"
                f"<BILLEDQTY> {line.qty} {esc(unit)}</BILLEDQTY>"
                "<ACCOUNTINGALLOCATIONS.LIST>"
                f"<LEDGERNAME>{esc(self.tally_item_ledger)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{deemed_positive}</ISDEEMEDPOSITIVE>"
                f"<AMOUNT>{goods_sign}{line.amount}</AMOUNT>"
                "</ACCOUNTINGALLOCATIONS.LIST>"
                "</ALLINVENTORYENTRIES.LIST>"
            )

        # Party: credited on a purchase (positive), debited on a sale (negative).
        party_sign = "" if buying else "-"
        parts.append(
            "<LEDGERENTRIES.LIST>"
            f"<LEDGERNAME>{esc(self.tally_party)}</LEDGERNAME>"
            f"<ISDEEMEDPOSITIVE>{'No' if buying else 'Yes'}</ISDEEMEDPOSITIVE>"
            "<ISPARTYLEDGER>Yes</ISPARTYLEDGER>"
            f"<AMOUNT>{party_sign}{self.party_total}</AMOUNT>"
            + (
                "<BILLALLOCATIONS.LIST>"
                f"<NAME>{esc(self.bill_reference)}</NAME>"
                "<BILLTYPE>New Ref</BILLTYPE>"
                f"<AMOUNT>{party_sign}{self.party_total}</AMOUNT>"
                "</BILLALLOCATIONS.LIST>"
                if self.bill_reference
                else ""
            )
            + "</LEDGERENTRIES.LIST>"
        )
        for charge in self.charges:
            amount = money(charge.amount)
            if not amount:
                continue
            parts.append(
                "<LEDGERENTRIES.LIST>"
                f"<LEDGERNAME>{esc(charge.tally_ledger)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{deemed_positive}</ISDEEMEDPOSITIVE>"
                "<ISPARTYLEDGER>No</ISPARTYLEDGER>"
                f"<AMOUNT>{goods_sign}{amount}</AMOUNT>"
                + (f"<VATEXPAMOUNT>{goods_sign}{amount}</VATEXPAMOUNT>" if charge.tax else "")
                + "</LEDGERENTRIES.LIST>"
            )
        if self.round_off and self.round_off_ledger:
            # round_off = party total - (goods + charges). On a purchase it sits with
            # the goods (debit side); on a sale with the goods' credit side, so its
            # signed amount is round_off itself. A real Tally sale exports exactly
            # that (positive when rounded up, negative when down), ISDEEMEDPOSITIVE No both ways.
            if buying:
                deemed, amount = ("Yes" if self.round_off < 0 else "No"), -self.round_off
                parts.append(
                    "<LEDGERENTRIES.LIST>"
                    f"<LEDGERNAME>{esc(self.round_off_ledger)}</LEDGERNAME>"
                    f"<ISDEEMEDPOSITIVE>{deemed}</ISDEEMEDPOSITIVE>"
                    "<ISPARTYLEDGER>No</ISPARTYLEDGER>"
                    f"<AMOUNT>{amount}</AMOUNT>"
                    "</LEDGERENTRIES.LIST>"
                )
            else:
                # As a typed sale stores it: rounded to the rupee by Tally's own rule, the amount also given
                # as computed. Without these the round-off reads as typed over, like an untagged tax line.
                parts.append(
                    "<LEDGERENTRIES.LIST>"
                    "<ROUNDTYPE>Normal Rounding</ROUNDTYPE>"
                    f"<LEDGERNAME>{esc(self.round_off_ledger)}</LEDGERNAME>"
                    "<ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>"
                    "<ISPARTYLEDGER>No</ISPARTYLEDGER>"
                    "<ROUNDLIMIT> 1</ROUNDLIMIT>"
                    f"<AMOUNT>{self.round_off}</AMOUNT>"
                    f"<VATEXPAMOUNT>{self.round_off}</VATEXPAMOUNT>"
                    "</LEDGERENTRIES.LIST>"
                )
        return parts

    def _journal_entries(self) -> list[str]:
        """Journal entries use ALLLEDGERENTRIES.LIST — three Ls.

        This is not interchangeable with the LEDGERENTRIES.LIST an invoice uses.
        Send a journal with the two-L tag and Tally does not report a line error:
        it returns EXCEPTIONS=1 with no message and creates nothing. Verified
        against a real journal voucher in a live company.
        """
        parts = []
        for entry in self.entries:
            amount = money(entry.amount)
            debit = entry.side == "debit"
            signed = -amount if debit else amount
            parts.append(
                "<ALLLEDGERENTRIES.LIST>"
                f"<LEDGERNAME>{esc(entry.tally_ledger)}</LEDGERNAME>"
                f"<ISDEEMEDPOSITIVE>{'Yes' if debit else 'No'}</ISDEEMEDPOSITIVE>"
                f"<ISLASTDEEMEDPOSITIVE>{'Yes' if debit else 'No'}</ISLASTDEEMEDPOSITIVE>"
                "<ISPARTYLEDGER>No</ISPARTYLEDGER>"
                "<LEDGERFROMITEM>No</LEDGERFROMITEM>"
                "<REMOVEZEROENTRIES>No</REMOVEZEROENTRIES>"
                f"<AMOUNT>{signed}</AMOUNT>"
                "</ALLLEDGERENTRIES.LIST>"
            )
        return parts


def _address_list(list_tag: str, line_tag: str, lines) -> str:
    inner = "".join(f"<{line_tag}>{esc(x)}</{line_tag}>" for x in (lines or []) if str(x).strip())
    return f'<{list_tag} TYPE="String">{inner}</{list_tag}>'


def _plain(value) -> str:
    """12.50 -> 12.5, 50.00 -> 50: Tally's Disc % as a person types it."""
    d = exact(value)
    text = format(d.normalize(), "f")
    return text
