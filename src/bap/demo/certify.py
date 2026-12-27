"""``make demo-certificate``: write ``fixtures/demo/calibration.json`` from the dev set.

The file names the software it was made with, and the demo's worker certifies nothing for other
software. Run it again after a change of the code that decides, its prompts, models or
libraries. It reads the recorded dev readings and calls no model.
"""

import json
from collections.abc import Sequence
from pathlib import Path

from bap.demo.files import FIXTURES
from bap.eval import baselines
from bap.risk.calibrate import Certificate, Judged, dial
from bap.risk.release import release

NOTE = (
    "For the demo only: made by bap.risk.calibrate.dial from the dev set, which also picked the "
    "starting thresholds. It certifies nothing about other invoices."
)


def certify(rows: Sequence[baselines.Row], folder: Path = FIXTURES) -> tuple[Certificate, ...]:
    judged = [Judged(r.scored.vetoed, r.scored.score, r.scored.loss) for r in rows]
    certificates = dial(judged, judged)
    report = {
        "note": NOTE,
        "release": release().model_dump(mode="json"),
        "certificates": [c.model_dump(mode="json") for c in certificates],
    }
    (folder / "calibration.json").write_text(json.dumps(report, indent=1) + "\n")
    return certificates


def main() -> None:
    for certificate in certify(baselines.dev_rows()):
        print(f"stop {certificate.stop.alpha}: threshold {certificate.threshold}")


if __name__ == "__main__":
    main()
