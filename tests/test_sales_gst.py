"""Sales with GST invoice details (0.4.0): buyer, consignee, place of supply, own registration, bill-wise reference,
trade discount, and the round-off on the right side of a sale. Shapes follow a real Tally Prime sales voucher's export.
Fake Tally only."""
import warnings
from decimal import Decimal

from tally_aiagent import Charge, Line, Party, Registration, Voucher
from tally_aiagent.masters import _party_details


def sale(**kw):
    args = dict(
        voucher_number="S-001/2627", date="20261217", party="Beta Traders & Co", item_ledger="Sales Accounts",
        lines=[Line(item="Widget A", qty=1, rate="8400", discount_pct="25"), Line(item="Widget B", qty=3, rate="99.99")],
        charges=[Charge(ledger="Freight Inward", amount="1100.00", tax=True)],
        buyer=Party(name="Beta Traders & Co", address=["1 Test Road", "Pune"], state="Maharashtra",
                    gstin="27ABCDE1234F1Z5", pincode="560 001", registration_type="Regular"),
        consignee=Party(name="Site & Store", address=["2 Plant Road"], state="Gujarat", pincode="380001"),
        place_of_supply="Maharashtra",
        registration=Registration(name="Maharashtra Registration", gstin="27AAAAA0000A1Z5", state="Maharashtra"),
        bill_reference="S-001/2627", round_off_ledger="Round Off", invoice_total="7700",
    )
    args.update(kw)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return Voucher.sales(**args)


def test_discount_is_taken_off_the_line_as_tally_does(tally):
    v = sale()
    tally.prepare(v)
    assert v.lines[0].amount == Decimal("6300.00")            # 8400 x 1 less 25%
    assert v.lines[1].amount == Decimal("299.97")
    xml = tally.prepare(sale()).xml
    assert "<RATE>8400.00/Nos</RATE><DISCOUNT>25</DISCOUNT><AMOUNT>6300.00</AMOUNT>" in xml


def test_discount_rounds_once_on_the_line():
    line = Line(item="x", qty=3, rate="999", discount_pct="7.5")
    assert line.compute()[1] == Decimal("2772.23")              # 2772.225 -> .23, not 3 x 924.08


def test_discount_out_of_range_is_refused():
    import pytest
    with pytest.raises(ValueError):
        Line(item="x", qty=1, rate="1", discount_pct="100").compute()


def test_gst_details_are_written_under_tallys_own_names(tally):
    xml = tally.prepare(sale()).xml
    for piece in (
        '<GSTREGISTRATION TAXTYPE="GST" TAXREGISTRATION="27AAAAA0000A1Z5">Maharashtra Registration</GSTREGISTRATION>',
        "<CMPGSTIN>27AAAAA0000A1Z5</CMPGSTIN>",
        '<ADDRESS.LIST TYPE="String"><ADDRESS>1 Test Road</ADDRESS><ADDRESS>Pune</ADDRESS></ADDRESS.LIST>',
        "<PARTYMAILINGNAME>Beta Traders &amp; Co</PARTYMAILINGNAME>",
        "<STATENAME>Maharashtra</STATENAME>", "<PARTYGSTIN>27ABCDE1234F1Z5</PARTYGSTIN>",
        "<PARTYPINCODE>560 001</PARTYPINCODE>", "<GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE>",
        '<BASICBUYERADDRESS.LIST TYPE="String"><BASICBUYERADDRESS>2 Plant Road</BASICBUYERADDRESS></BASICBUYERADDRESS.LIST>',
        "<BASICBUYERNAME>Site &amp; Store</BASICBUYERNAME>", "<CONSIGNEEMAILINGNAME>Site &amp; Store</CONSIGNEEMAILINGNAME>",
        "<CONSIGNEESTATENAME>Gujarat</CONSIGNEESTATENAME>", "<PLACEOFSUPPLY>Maharashtra</PLACEOFSUPPLY>",
    ):
        assert piece in xml, piece
    assert "<CONSIGNEEGSTIN>" not in xml                         # left out, so not written


def test_bill_reference_rides_on_the_party_with_its_amount(tally):
    xml = tally.prepare(sale()).xml
    assert ("<AMOUNT>-7700.00</AMOUNT><BILLALLOCATIONS.LIST><NAME>S-001/2627</NAME><BILLTYPE>New Ref</BILLTYPE>"
            "<AMOUNT>-7700.00</AMOUNT></BILLALLOCATIONS.LIST></LEDGERENTRIES.LIST>") in xml


def test_round_off_on_a_sale_has_the_sign_tally_exports(tally):
    # goods 6300 + 299.97, freight 1100 -> 7699.97; invoiced 7700 -> +0.03, credited like the goods
    v = sale()
    xml = tally.prepare(v).xml
    assert v.round_off == Decimal("0.03")
    assert ("<ROUNDTYPE>Normal Rounding</ROUNDTYPE><LEDGERNAME>Round Off</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>"
            "<ISPARTYLEDGER>No</ISPARTYLEDGER><ROUNDLIMIT> 1</ROUNDLIMIT><AMOUNT>0.03</AMOUNT><VATEXPAMOUNT>0.03</VATEXPAMOUNT>") in xml
    v = sale(invoice_total="7699")                              # rounded down: debited
    xml = tally.prepare(v).xml
    assert "<ROUNDLIMIT> 1</ROUNDLIMIT><AMOUNT>-0.97</AMOUNT><VATEXPAMOUNT>-0.97</VATEXPAMOUNT>" in xml
    # and the voucher balances: party debit = goods + charges + round-off credits
    goods = sum(l.amount for l in v.lines)
    assert goods + Decimal("1100.00") + v.round_off == v.party_total


def _register(gstin="27ABCDE1234F1Z5", pos="Maharashtra", bill="S-001/2627"):
    return (
        "<ENVELOPE><VOUCHER><VOUCHERNUMBER>S-001/2627</VOUCHERNUMBER><GUID>v-1</GUID><DATE>20261217</DATE>"
        "<PARTYLEDGERNAME>Beta Traders &amp; Co</PARTYLEDGERNAME><STATENAME>Maharashtra</STATENAME>"
        f"<PARTYGSTIN>{gstin}</PARTYGSTIN><PLACEOFSUPPLY>{pos}</PLACEOFSUPPLY><CMPGSTIN>27AAAAA0000A1Z5</CMPGSTIN>"
        "<CONSIGNEEMAILINGNAME>Site &amp; Store</CONSIGNEEMAILINGNAME>"
        "<ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Widget A</STOCKITEMNAME><AMOUNT>6300.00</AMOUNT></ALLINVENTORYENTRIES.LIST>"
        "<ALLINVENTORYENTRIES.LIST><STOCKITEMNAME>Widget B</STOCKITEMNAME><AMOUNT>299.97</AMOUNT></ALLINVENTORYENTRIES.LIST>"
        "<LEDGERENTRIES.LIST><LEDGERNAME>Beta Traders &amp; Co</LEDGERNAME><ISPARTYLEDGER>Yes</ISPARTYLEDGER>"
        f"<AMOUNT>-7700.00</AMOUNT><BILLALLOCATIONS.LIST><NAME>{bill}</NAME><BILLTYPE>New Ref</BILLTYPE>"
        "<AMOUNT>-7700.00</AMOUNT></BILLALLOCATIONS.LIST></LEDGERENTRIES.LIST>"
        "</VOUCHER></ENVELOPE>"
    )


def test_read_back_agrees_when_tally_kept_the_gst_details(tally):
    tally.voucher_register_xml = _register()
    result = tally.post(tally.prepare(sale()))
    assert result["differences"] == []


def test_read_back_catches_a_dropped_place_of_supply_or_gstin_or_bill(tally):
    tally.voucher_register_xml = _register(gstin="", pos="Gujarat", bill="other")
    diffs = tally.post(tally.prepare(sale()))["differences"]
    assert any("party GSTIN" in d for d in diffs)
    assert any("place of supply" in d for d in diffs)
    assert any("bill reference" in d for d in diffs)


def test_a_sale_without_gst_details_writes_none_of_them(tally):
    xml = tally.prepare(sale(buyer=None, consignee=None, place_of_supply=None, registration=None,
                             bill_reference=None)).xml
    for t in ("PARTYGSTIN", "PLACEOFSUPPLY", "BILLALLOCATIONS", "CMPGSTIN", "BASICBUYERNAME", "ADDRESS.LIST"):
        assert t not in xml


def test_party_details_take_the_latest_dated_record():
    block = (
        '<LEDGER NAME="Beta"><PARENT>Sundry Debtors</PARENT><ISBILLWISEON>Yes</ISBILLWISEON><OPENINGBALANCE>-99</OPENINGBALANCE>'
        "<LEDMAILINGDETAILS.LIST><ADDRESS.LIST><ADDRESS>Old Road</ADDRESS></ADDRESS.LIST><APPLICABLEFROM>20200401</APPLICABLEFROM>"
        "<MAILINGNAME>Beta Old</MAILINGNAME><STATE>Gujarat</STATE></LEDMAILINGDETAILS.LIST>"
        "<LEDMAILINGDETAILS.LIST><ADDRESS.LIST><ADDRESS>1 New Road</ADDRESS><ADDRESS>Pune</ADDRESS></ADDRESS.LIST>"
        "<APPLICABLEFROM>20250401</APPLICABLEFROM><PINCODE>560 001</PINCODE><MAILINGNAME>Beta &amp; Co</MAILINGNAME>"
        "<STATE>Maharashtra</STATE><COUNTRY>India</COUNTRY></LEDMAILINGDETAILS.LIST>"
        "<LEDGSTREGDETAILS.LIST><APPLICABLEFROM>20250401</APPLICABLEFROM><GSTREGISTRATIONTYPE>Regular</GSTREGISTRATIONTYPE>"
        "<GSTIN>27ABCDE1234F1Z5</GSTIN></LEDGSTREGDETAILS.LIST></LEDGER>"
    )
    d = _party_details(block)
    assert d == {"mailing_name": "Beta & Co", "address": ["1 New Road", "Pune"], "state": "Maharashtra",
                 "pincode": "560 001", "country": "India", "gstin": "27ABCDE1234F1Z5", "registration_type": "Regular",
                 "billwise": True}
    assert "-99" not in repr(d)                                 # never a balance


def test_a_tax_line_carries_the_computed_amount_and_others_do_not(tally):
    xml = tally.prepare(sale(charges=[Charge(ledger="Freight Inward", amount="1100.00", tax=True),
                                      Charge(ledger="Purchase Accounts", amount="5.00")])).xml
    assert "<AMOUNT>1100.00</AMOUNT><VATEXPAMOUNT>1100.00</VATEXPAMOUNT>" in xml
    assert "<AMOUNT>5.00</AMOUNT></LEDGERENTRIES.LIST>" in xml
    assert "<DISCOUNTFORMAT>Percentage</DISCOUNTFORMAT>" in xml


def test_read_back_reports_an_uncertain_gst_status(tally):
    tally.voucher_register_xml = _register().replace("<VOUCHERNUMBER>", "<VCHGSTSTATUSISUNCERTAIN>Yes</VCHGSTSTATUSISUNCERTAIN><VOUCHERNUMBER>")
    result = tally.post(tally.prepare(sale()))
    assert result["gst_uncertain"] is True and result["differences"] == []
