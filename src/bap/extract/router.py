"""The frozen extraction arm: the text layer where a file has one, the page images for a scan.

Haiku 5.5, thinking off, effort low, long edge 1568: the defaults of ``ModelArm``. The
evaluation, the workflow and the demo read pages with this.
"""

import anthropic

from bap.extract.arms import ModelArm, PageReading, Words
from bap.read.container import open_file
from bap.read.page import page_words


class Router:
    def __init__(self, client: anthropic.Anthropic, words: Words = page_words) -> None:
        self.text = ModelArm("llm-text", client, words=words)
        self.vision = ModelArm("llm-vision", client, words=words)

    def arm_for(self, content: bytes) -> ModelArm:
        return self.text if open_file(content).has_text_layer else self.vision

    def extract(self, content: bytes) -> PageReading:
        return self.arm_for(content).extract(content)
