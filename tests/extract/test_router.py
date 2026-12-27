import anthropic

from bap.contracts import FileFormat
from bap.eval import data
from bap.extract.router import Router


def test_a_scan_goes_to_vision_and_a_text_layer_to_text() -> None:
    router = Router(anthropic.Anthropic(api_key="dummy"))
    wanted = {
        FileFormat.SCAN: "llm-vision",
        FileFormat.PDF: "llm-text",
        FileFormat.FACTURX: "llm-text",
    }
    for item in data.dataset("dev"):
        if name := wanted.pop(item.history.file_format, None):
            assert router.arm_for(item.content).name == name
        if not wanted:
            break
    assert not wanted
