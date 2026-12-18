"""Creating a stock item master. Create only: this library never alters or deletes.

The same rule as vouchers, turned around. A voucher must name only masters Tally
already holds; a new stock item must name *nothing* Tally already holds, and must
hang off a group, category and unit that Tally does hold:

    item = StockItem(name="UV 72", group="Digital Lux Meter", unit="Nos",
                     category="Acme", hsn="90278990", selling_price="45000")
    preparation = tally.prepare_stock_item(item)   # the check. sends nothing.
    print(preparation.as_text())
    result = tally.create_stock_item(preparation)  # writes, then reads back

What the check refuses, all at once:

- a name Tally already holds, exactly or once punctuation, case and spaces are
  ignored ("UV-72" against "UV 72"): two items that read alike get billed
  against each other and nothing downstream notices;
- a name with leading, trailing or doubled spaces, or control characters;
- a group, category or unit Tally does not hold. Tally would not refuse these:
  it would create an empty group with no HSN and no GST rate, and every sale of
  the new item would go out untaxed;
- an HSN that is not the one the item will actually get. GST and HSN are taken
  from the stock group (as Tally's own "As per Company/Stock Group" does), so
  the expected HSN must equal the group's; a different HSN means a different
  group, or setting the HSN in Tally by hand.

The item is written in the shape Tally itself gives an item entered by hand:
GST applicable, goods, HSN and GST "As per Company/Stock Group", average cost.
Read back, it is compared with what was intended, including the HSN it ends up
with through its group.

There is no alter. Changing an existing item is done in Tally, by a person.
"""
import re
from dataclasses import dataclass, field
from datetime import date as _date
from decimal import Decimal

from .errors import GateError, NotPrepared, Unreachable, VerificationError
from .masters import normalize, parse_groups
from .money import money
from .xml_util import attr, blocks, esc, tag

_HSN = re.compile(r"^\d{8}$")
_BAD_NAME = re.compile(r"(^\s|\s$|\s{2}|[\x00-\x1f\x7f])")
_REPORT = "All Masters"


@dataclass
class StockItem:
    """A new stock item, as intended. Every master it names must already exist in Tally.

    `hsn` is a check, not a setting: the item takes its HSN and GST from `group`.
    `selling_price` is the standard selling price, excluding tax, per `unit`.
    `applicable_from` (YYYYMMDD) dates the GST, HSN and price details; it defaults
    to the start of the current Indian financial year.
    """

    name: str
    group: str
    unit: str
    category: str | None = None
    description: str | None = None
    hsn: str | None = None
    selling_price: Decimal | str | int | None = None
    applicable_from: str | None = None


@dataclass
class ItemPreparation:
    """A checked stock item. Nothing has been sent; `xml` is the exact body, no credentials."""

    item: StockItem
    group_hsn: str | None = None
    group_gst_rate: str | None = None
    report: list[str] = field(default_factory=list)
    xml: str = ""

    def as_text(self) -> str:
        return "\n".join(self.report)

    def __str__(self) -> str:
        return self.as_text()


def prepare_stock_item(tally, item: StockItem, masters=None) -> ItemPreparation:
    """Check a new stock item against Tally's masters, read fresh. Raises GateError listing every problem."""
    masters = masters if masters is not None else tally.masters(refresh=True)
    report: list[str] = []
    problems: list[str] = []

    name = item.name or ""
    if not name.strip():
        problems.append("the item has no name")
    elif _BAD_NAME.search(name):
        problems.append(f"name {name!r} has leading, trailing or doubled spaces, or a control character")
    else:
        key = normalize(name)
        if name in masters.items:
            problems.append(f"Tally already has a stock item {name!r}")
        else:
            alike = [n for n in masters.items if normalize(n) == key]
            if alike:
                problems.append(f"Tally already has {alike!r}, which reads the same as {name!r} "
                                "(punctuation, case and spaces ignored)")
        clash = [n for n in list(masters.groups) + list(masters.categories) if normalize(n) == key]
        if clash:
            problems.append(f"{name!r} reads the same as the stock group or category {clash!r}")
        if not problems:
            report.append(f"name     {name!r}: not in Tally")

    group = masters.groups.get(item.group)
    if group is None:
        problems.append(f"stock group {item.group!r} is not in Tally{_hint(item.group, masters.groups)}")
    category = item.category
    if category is not None and category not in masters.categories:
        problems.append(f"stock category {category!r} is not in Tally{_hint(category, masters.categories)}")
    if item.unit not in masters.units:
        problems.append(f"unit {item.unit!r} is not in Tally{_hint(item.unit, masters.units)}")

    group_hsn = group_gst = None
    if group is not None:
        group_hsn, group_gst = _group_tax(masters.groups, item.group)
        if not group_hsn:
            problems.append(f"stock group {item.group!r} has no HSN: the item would have none")
        if not group_gst:
            problems.append(f"stock group {item.group!r} has no GST rate: the item would be untaxed")
        if group_hsn and group_gst:
            report.append(f"group    {item.group!r}: HSN {group_hsn}, GST {group_gst}% (the item takes these)")
    if item.hsn is not None:
        if not _HSN.match(str(item.hsn)):
            problems.append(f"HSN {item.hsn!r} is not 8 digits")
        elif group_hsn and str(item.hsn) != group_hsn:
            problems.append(f"HSN {item.hsn} differs from group {item.group!r}'s {group_hsn}: choose the group "
                            "that carries this HSN, or set the HSN in Tally by hand")
    if category is not None and category in masters.categories:
        report.append(f"category {category!r}")
    if item.unit in masters.units:
        report.append(f"unit     {item.unit!r}")

    price = None
    if item.selling_price not in (None, ""):
        try:
            price = money(item.selling_price)
        except Exception:
            problems.append(f"selling price {item.selling_price!r} is not a number")
        else:
            if price <= 0:
                problems.append(f"selling price {price} must be more than zero")
            else:
                report.append(f"price    {price} per {item.unit} (standard selling price, excluding tax)")

    applicable = item.applicable_from or _fy_start(_date.today().strftime("%Y%m%d"))
    if not re.match(r"^\d{8}$", applicable):
        problems.append(f"applicable_from {applicable!r} is not YYYYMMDD")

    if problems:
        raise GateError("Refusing to create the stock item:\n  - " + "\n  - ".join(problems)
                        + "\n\nNothing was sent to Tally.")
    if item.description:
        report.append(f"desc     {item.description!r}")
    return ItemPreparation(item=item, group_hsn=group_hsn, group_gst_rate=group_gst, report=report,
                           xml=build_xml(item, price, applicable))


def build_xml(item: StockItem, price: Decimal | None, applicable_from: str) -> str:
    """The <TALLYMESSAGE> creating `item`, in the shape of an item entered by hand. No credentials."""
    parts = [
        f'<STOCKITEM NAME="{esc(item.name)}" ACTION="Create">',
        f"<NAME.LIST><NAME>{esc(item.name)}</NAME></NAME.LIST>",
        f"<PARENT>{esc(item.group)}</PARENT>",
    ]
    if item.category:
        parts.append(f"<CATEGORY>{esc(item.category)}</CATEGORY>")
    if item.description:
        parts.append(f"<DESCRIPTION>{esc(item.description)}</DESCRIPTION>")
    parts += [
        "<GSTAPPLICABLE>&#4; Applicable</GSTAPPLICABLE>",
        "<GSTTYPEOFSUPPLY>Goods</GSTTYPEOFSUPPLY>",
        "<COSTINGMETHOD>Avg. Cost</COSTINGMETHOD>",
        "<VALUATIONMETHOD>Avg. Price</VALUATIONMETHOD>",
        f"<BASEUNITS>{esc(item.unit)}</BASEUNITS>",
        "<GSTDETAILS.LIST>",
        f"<APPLICABLEFROM>{applicable_from}</APPLICABLEFROM>",
        "<SRCOFGSTDETAILS>As per Company/Stock Group</SRCOFGSTDETAILS>",
        "</GSTDETAILS.LIST>",
        "<HSNDETAILS.LIST>",
        f"<APPLICABLEFROM>{applicable_from}</APPLICABLEFROM>",
        "<SRCOFHSNDETAILS>As per Company/Stock Group</SRCOFHSNDETAILS>",
        "</HSNDETAILS.LIST>",
    ]
    if price is not None:
        parts.append(f"<STANDARDPRICELIST.LIST><DATE>{applicable_from}</DATE>"
                     f"<RATE>{price}/{esc(item.unit)}</RATE></STANDARDPRICELIST.LIST>")
    parts.append("</STOCKITEM>")
    return '<TALLYMESSAGE xmlns:UDF="TallyUDF">' + "".join(parts) + "</TALLYMESSAGE>"


def create_stock_item(tally, preparation, verify: str = "warn") -> dict:
    """Send a prepared stock item, then read it back and compare.

    verify: "warn" (default) returns differences; "strict" raises VerificationError on any;
    "off" trusts CREATED=1, which is not proof. Returns Tally's counters, `created`, `guid`
    and `differences` (empty: Tally holds exactly what was intended).
    """
    if not isinstance(preparation, ItemPreparation):
        raise NotPrepared("create_stock_item() takes what prepare_stock_item() returns, not a raw item.")
    from .posting import _parse_import_result

    raw = tally.import_data(preparation.xml, report_id=_REPORT)
    result = _parse_import_result(raw)
    if result.get("errors") or result.get("exceptions") or result.get("lineerrors"):
        result.update(created=False, differences=["Tally reported errors on import; see lineerrors."])
        return result
    result["created"] = bool(result.get("created"))
    if verify == "off" or not result["created"]:
        result["differences"] = [] if result["created"] else ["Tally did not report the item as created."]
        return result
    try:
        actual = read_stock_item(tally, preparation.item.name)
    except Unreachable as exc:
        result["differences"] = [f"Could not read the item back: {exc}"]
        return result
    differences = compare(preparation, actual)
    result.update(differences=differences, read_back=actual, guid=(actual or {}).get("guid"))
    if differences and verify == "strict":
        raise VerificationError("Stock item created, but reading it back does not match:\n  - "
                                + "\n  - ".join(differences), differences, preparation.item.name)
    return result


def read_stock_item(tally, name: str) -> dict | None:
    """One stock item as Tally holds it now, with the HSN and GST rate it gets from its group."""
    raw = tally.export("List of Accounts", "<ACCOUNTTYPE>Stock Items</ACCOUNTTYPE>")
    groups = parse_groups(raw)
    for block in blocks(raw, "STOCKITEM"):
        if attr(block, "STOCKITEM", "NAME") != name or tag(block, "ISDELETED") == "Yes":
            continue
        price = re.search(r"<STANDARDPRICELIST\.LIST>.*?<RATE>\s*([-\d.]+)\s*/", block, re.S)
        own_hsn = re.search(r"<HSNDETAILS\.LIST>.*?<HSNCODE>\s*(\d+)\s*</HSNCODE>", block, re.S)
        parent = tag(block, "PARENT") or ""
        hsn, gst = _group_tax(groups, parent) if parent in groups else (None, None)
        return {
            "name": name, "guid": tag(block, "GUID"), "group": parent, "category": _applicable(tag(block, "CATEGORY")),
            "unit": tag(block, "BASEUNITS"), "description": tag(block, "DESCRIPTION"),
            "gst_applicable": (tag(block, "GSTAPPLICABLE") or "").replace("\x04", "").strip(),
            "type_of_supply": tag(block, "GSTTYPEOFSUPPLY"),
            "gst_source": tag(block, "SRCOFGSTDETAILS"), "hsn_source": tag(block, "SRCOFHSNDETAILS"),
            "hsn": own_hsn.group(1) if own_hsn else hsn, "gst_rate": gst,
            "selling_price": money(price.group(1)) if price else None,
        }
    return None


def compare(preparation: ItemPreparation, actual: dict | None) -> list[str]:
    """Differences between the intended item and what Tally holds. Empty means they match."""
    if actual is None:
        return ["The item is not in Tally after the import."]
    item = preparation.item
    want = {
        "group": item.group, "unit": item.unit, "category": item.category, "description": item.description,
        "gst_applicable": "Applicable", "type_of_supply": "Goods",
        "gst_source": "As per Company/Stock Group", "hsn_source": "As per Company/Stock Group",
        "hsn": preparation.group_hsn, "gst_rate": preparation.group_gst_rate,
        "selling_price": money(item.selling_price) if item.selling_price not in (None, "") else None,
    }
    return [f"{k}: intended {v!r}, Tally holds {actual.get(k)!r}" for k, v in want.items() if actual.get(k) != v]


# ---------------------------------------------------------------------------------------------------------------- helpers

def _group_tax(groups: dict, name: str) -> tuple[str | None, str | None]:
    """HSN and GST rate a group gives its items, inherited up the group tree where the group has none."""
    hsn = gst = None
    seen = set()
    while name and name in groups and name not in seen:
        seen.add(name)
        g = groups[name]
        hsn = hsn or g.get("hsn")
        gst = gst or g.get("gst_rate")
        name = g.get("parent")
    return hsn, gst


def _applicable(value):
    """Tally writes an unset reference as "\x04 Not Applicable"; that is None."""
    value = (value or "").replace("\x04", "").strip()
    return None if value in ("", "Not Applicable") else value


def _hint(name, table) -> str:
    key = normalize(name or "")
    near = [n for n in table if key and (normalize(n) == key or key in normalize(n) or normalize(n) in key)]
    return f" (did you mean {', '.join(repr(n) for n in near[:5])}?)" if near else ""


def _fy_start(on_date: str) -> str:
    year, month = int(on_date[:4]), int(on_date[4:6])
    return f"{year if month >= 4 else year - 1}0401"
