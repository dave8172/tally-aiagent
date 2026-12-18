"""Creating a stock item: the check, the shape, the read-back. A fake Tally; nothing real is touched."""
from decimal import Decimal

import pytest

from tally_aiagent import GateError, ItemPreparation, NotPrepared, StockItem, Tally, VerificationError
from tally_aiagent.stock_items import build_xml

GROUPS = """
<STOCKGROUP NAME="Test Instruments"><HSNDETAILS.LIST><HSNCODE>90304000</HSNCODE></HSNDETAILS.LIST>
  <GSTDETAILS.LIST><RATEDETAILS.LIST><GSTRATEDUTYHEAD>CGST</GSTRATEDUTYHEAD><GSTRATE> 9</GSTRATE></RATEDETAILS.LIST>
  <RATEDETAILS.LIST><GSTRATEDUTYHEAD>IGST</GSTRATEDUTYHEAD><GSTRATEVALUATIONTYPE>Based on Value</GSTRATEVALUATIONTYPE>
  <GSTRATE> 18</GSTRATE></RATEDETAILS.LIST></GSTDETAILS.LIST></STOCKGROUP>
<STOCKGROUP NAME="Probes"><PARENT>Test Instruments</PARENT></STOCKGROUP>
<STOCKGROUP NAME="Untaxed"><HSNDETAILS.LIST><HSNCODE>49119990</HSNCODE></HSNDETAILS.LIST></STOCKGROUP>
<STOCKCATEGORY NAME="Acme"></STOCKCATEGORY>
<UNIT NAME="Nos"></UNIT><UNIT NAME="Pcs"></UNIT>
<STOCKITEM NAME="Widget A"><GUID>g-001</GUID><PARENT>Test Instruments</PARENT><BASEUNITS>Nos</BASEUNITS></STOCKITEM>
<STOCKITEM NAME="PSU 500H"><GUID>g-004</GUID><PARENT>Test Instruments</PARENT><BASEUNITS>Nos</BASEUNITS></STOCKITEM>
"""

CREATED = """<STOCKITEM NAME="Meter X1"><GUID>g-new</GUID><PARENT>Probes</PARENT><CATEGORY>Acme</CATEGORY>
<GSTAPPLICABLE>&#4; Applicable</GSTAPPLICABLE><DESCRIPTION>Acme meter</DESCRIPTION><GSTTYPEOFSUPPLY>Goods</GSTTYPEOFSUPPLY>
<BASEUNITS>Nos</BASEUNITS><GSTDETAILS.LIST><SRCOFGSTDETAILS>As per Company/Stock Group</SRCOFGSTDETAILS></GSTDETAILS.LIST>
<HSNDETAILS.LIST><HSNCODE/><SRCOFHSNDETAILS>As per Company/Stock Group</SRCOFHSNDETAILS></HSNDETAILS.LIST>
<STANDARDPRICELIST.LIST><DATE>20260401</DATE><RATE>45000.00/Nos</RATE></STANDARDPRICELIST.LIST></STOCKITEM>"""


class FakeTally(Tally):
    def __init__(self, created=CREATED):
        super().__init__(host="fake", company="Test Co")
        self.sent, self.created, self.done = [], created, False
        self.import_response = "<ENVELOPE><CREATED>1</CREATED><ERRORS>0</ERRORS><EXCEPTIONS>0</EXCEPTIONS></ENVELOPE>"

    def _send(self, xml, timeout):
        self.sent.append(xml)
        if "<TALLYREQUEST>Import</TALLYREQUEST>" in xml:
            self.done = True
            return self.import_response
        if "Stock Items" in xml:
            return "<ENVELOPE>" + GROUPS + (self.created if self.done else "") + "</ENVELOPE>"
        return "<ENVELOPE><LEDGER NAME=\"Cash\"><GUID>l-1</GUID></LEDGER></ENVELOPE>"

    @property
    def writes(self):
        return [x for x in self.sent if "<TALLYREQUEST>Import</TALLYREQUEST>" in x]


def _item(**kw):
    return StockItem(**({"name": "Meter X1", "group": "Probes", "unit": "Nos", "category": "Acme",
                         "description": "Acme meter", "hsn": "90304000", "selling_price": "45000",
                         "applicable_from": "20260401"} | kw))


def test_masters_carry_groups_categories_units():
    m = FakeTally().masters()
    assert m.groups["Test Instruments"] == {"parent": "", "hsn": "90304000", "gst_rate": "18"}
    assert m.groups["Probes"]["parent"] == "Test Instruments" and m.categories == {"Acme"} and m.units == {"Nos", "Pcs"}


def test_prepare_sends_nothing_and_reports_what_the_group_gives():
    tally = FakeTally()
    p = tally.prepare_stock_item(_item())
    assert not tally.writes
    assert (p.group_hsn, p.group_gst_rate) == ("90304000", "18")      # inherited from the parent group
    assert "HSN 90304000, GST 18%" in p.as_text() and "USERID" not in p.xml and "PASSWORD" not in p.xml


@pytest.mark.parametrize("name, why", [
    ("Widget A", "already has a stock item"),
    ("widget-a", "reads the same"),
    ("PSU-500 H", "reads the same"),
    (" Meter X1", "spaces"),
    ("Meter  X1", "spaces"),
    ("Meter\tX1", "control"),
    ("", "no name"),
    ("probes", "stock group or category"),
])
def test_refuses_a_name_tally_holds_or_a_bad_name(name, why):
    tally = FakeTally()
    with pytest.raises(GateError, match=why):
        tally.prepare_stock_item(_item(name=name))
    assert not tally.writes


def test_refuses_every_missing_master_at_once():
    with pytest.raises(GateError) as e:
        FakeTally().prepare_stock_item(_item(group="Probe", category="ACME Ltd", unit="Box"))
    msg = str(e.value)
    assert "stock group 'Probe' is not in Tally (did you mean 'Probes'?)" in msg
    assert "stock category 'ACME Ltd' is not in Tally" in msg and "unit 'Box' is not in Tally" in msg


def test_refuses_an_hsn_the_item_would_not_get_and_an_untaxed_group():
    with pytest.raises(GateError, match="differs from group 'Probes''s 90304000"):
        FakeTally().prepare_stock_item(_item(hsn="90318000"))
    with pytest.raises(GateError, match="not 8 digits"):
        FakeTally().prepare_stock_item(_item(hsn="9030"))
    with pytest.raises(GateError, match="no GST rate"):
        FakeTally().prepare_stock_item(_item(group="Untaxed", hsn=None))


@pytest.mark.parametrize("price", ["0", "-5", "abc"])
def test_refuses_a_bad_price(price):
    with pytest.raises(GateError, match="selling price"):
        FakeTally().prepare_stock_item(_item(selling_price=price))


def test_the_shape_of_an_item_entered_by_hand():
    xml = build_xml(_item(name="A & B <1>"), Decimal("45000.00"), "20260401")
    assert '<STOCKITEM NAME="A &amp; B &lt;1&gt;" ACTION="Create">' in xml
    for part in ("<PARENT>Probes</PARENT>", "<CATEGORY>Acme</CATEGORY>", "<BASEUNITS>Nos</BASEUNITS>",
                 "<GSTAPPLICABLE>&#4; Applicable</GSTAPPLICABLE>", "<GSTTYPEOFSUPPLY>Goods</GSTTYPEOFSUPPLY>",
                 "<SRCOFGSTDETAILS>As per Company/Stock Group</SRCOFGSTDETAILS>",
                 "<SRCOFHSNDETAILS>As per Company/Stock Group</SRCOFHSNDETAILS>",
                 "<STANDARDPRICELIST.LIST><DATE>20260401</DATE><RATE>45000.00/Nos</RATE></STANDARDPRICELIST.LIST>"):
        assert part in xml
    assert "ALTER" not in xml.upper().replace("ALTERID", "") and "DELETE" not in xml.upper()
    assert "STANDARDCOSTLIST" not in xml and "OPENING" not in xml


def test_create_writes_to_all_masters_then_reads_back_clean():
    tally = FakeTally()
    result = tally.create_stock_item(tally.prepare_stock_item(_item()))
    assert len(tally.writes) == 1 and "<ID>All Masters</ID>" in tally.writes[0]
    assert result["created"] and result["differences"] == [] and result["guid"] == "g-new"
    assert result["read_back"]["hsn"] == "90304000" and result["read_back"]["gst_rate"] == "18"


def test_read_back_differences_are_reported_and_strict_raises():
    bad = CREATED.replace("45000.00", "40000.00").replace("&#4; Applicable", "")
    tally = FakeTally(created=bad)
    result = tally.create_stock_item(tally.prepare_stock_item(_item()))
    assert any(d.startswith("selling_price") for d in result["differences"])
    assert any(d.startswith("gst_applicable") for d in result["differences"])
    tally = FakeTally(created=bad)
    with pytest.raises(VerificationError):
        tally.create_stock_item(tally.prepare_stock_item(_item()), verify="strict")


def test_item_missing_after_import_and_import_errors():
    tally = FakeTally(created="")
    assert tally.create_stock_item(tally.prepare_stock_item(_item()))["differences"] == ["The item is not in Tally after the import."]
    tally = FakeTally()
    tally.import_response = "<ENVELOPE><CREATED>0</CREATED><ERRORS>1</ERRORS><LINEERROR>Bad</LINEERROR></ENVELOPE>"
    r = tally.create_stock_item(tally.prepare_stock_item(_item()))
    assert r["created"] is False and r["lineerrors"] == ["Bad"]


def test_only_a_preparation_can_be_created():
    with pytest.raises(NotPrepared):
        FakeTally().create_stock_item(_item())
    assert isinstance(FakeTally().prepare_stock_item(_item()), ItemPreparation)


def test_there_is_no_alter_or_delete():
    import tally_aiagent.stock_items as si
    assert not [n for n in dir(si) if any(w in n.lower() for w in ("alter", "delete", "update", "remove"))]


def test_vouchers_still_import_under_their_own_id():
    """Adding report_id to import_data must not change the voucher envelope Metrix posts."""
    from tally_aiagent import Line, Voucher
    from tests.conftest import FakeTally as VoucherFake
    tally = VoucherFake()
    v = Voucher.purchase(voucher_number="PUR-1", date="20260909", party="Acme Supplies Pvt Ltd",
                         item_ledger="Purchase Accounts", lines=[Line(item="Widget A", qty=1, rate="10")])
    tally.post(tally.prepare(v), verify="off")
    writes = [x for x in tally.sent if "<TALLYREQUEST>Import</TALLYREQUEST>" in x]
    assert len(writes) == 1 and "<ID>Vouchers</ID>" in writes[0]
