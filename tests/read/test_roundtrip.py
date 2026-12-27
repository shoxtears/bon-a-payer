"""Reading what the foundry renders gives back what it meant to say."""

from dataclasses import replace

import pytest

from bap.contracts import FileFormat, History
from bap.foundry import MAIN, generate
from bap.foundry.render import render
from bap.read import open_file, read_xml

XML_ONLY = replace(MAIN, format_facturx=0.75, format_ubl=0.25, format_pdf=0.0, format_scan=0.0)
CHUNK = 25


def values(data: object) -> object:
    """A dumped document without its evidence."""
    if isinstance(data, dict):
        if "evidence" in data:
            return data["value"]
        return {k: values(v) for k, v in data.items()}
    return [values(v) for v in data] if isinstance(data, (list, tuple)) else data


def check(history: History) -> None:
    opened = open_file(render(history).content)
    assert opened.xml is not None
    assert (opened.media_type == "application/pdf") == (history.file_format is FileFormat.FACTURX)
    assert history.xml
    read = read_xml(opened.xml)
    # The type code is in the file only: the generator's documents do not carry it.
    assert read.document_type.value == "380"
    stated = read.model_dump(exclude={"document_type"})
    assert values(stated) == values(history.xml.model_dump()), history.history_id


@pytest.mark.parametrize("start", range(0, 300, CHUNK))
def test_300_histories(start: int) -> None:
    for seed in range(start, start + CHUNK):
        check(generate(seed, XML_ONLY))
