"""Fixed dates in the metadata of a PDF."""

import re

from bap.contracts import History

# Both are replaced by a text of the same length, so that the offsets of the file stay right.
# pypdf writes the colon as an octal escape.
PDF_DATE = re.compile(rb"(D(?::|\\072))\d{14}")
XMP_DATE = re.compile(rb"(<xmp:(?:Create|Modify)Date>)\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")


def fix_dates(pdf: bytes, history: History) -> bytes:
    """Date the file at the issue of the invoice, not at the moment of rendering."""
    doc = history.page or history.xml
    assert doc
    assert doc.issue_date.value
    issued = doc.issue_date.value
    pdf = PDF_DATE.sub(rb"\g<1>" + f"{issued:%Y%m%d}080000".encode(), pdf)
    return XMP_DATE.sub(rb"\g<1>" + f"{issued.isoformat()}T08:00:00".encode(), pdf)
