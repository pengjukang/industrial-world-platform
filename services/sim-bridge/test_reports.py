import io
import tempfile
import unittest
import zipfile
from pathlib import Path

from fastapi import HTTPException
from pydantic import ValidationError

import main
import reports
from datacenter import AiDatacenter

SVG = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 100" width="300" height="100"><text x="10" y="50">800 V</text></svg>'
TEXT = r"""# Bus dip
## Summary
The bus fell to **$V_{dc}$ = 714 V** at 65 °C, with $\eta = \frac{P_{out}}{P_{in}}$.

1. first
- second

| Case | V |
|---|---|
| SAG_60 | 714 |

$$ f = \frac{1}{2\pi\sqrt{LC}} $$

```plot
data/1
```
"""


class ReportTest(unittest.TestCase):
    def setUp(self) -> None:
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.store = reports.Reports(Path(place.name) / "reports")

    def test_markdown_becomes_blocks(self) -> None:
        blocks = reports.parse(TEXT, lambda name: SVG)
        self.assertEqual([b.kind for b in blocks], ["heading", "heading", "text", "item", "item", "table", "picture", "picture"])
        self.assertIn(reports.Run("dc", bold=True, place="sub"), blocks[2].runs)
        self.assertIn("η = (P", "".join(r.text for r in blocks[2].runs))
        self.assertEqual(blocks[5].rows[1], ["SAG_60", "714"])

    def test_names_with_an_underscore_stay_whole_in_formulas(self) -> None:
        self.assertEqual("".join(r.text for r in reports.runs_of(r"$ess\_1$ and $V_{dc\_1}$")), "ess_1 and Vdc_1")

    def test_word_and_pdf_are_written_with_pictures_and_live_values(self) -> None:
        plant = AiDatacenter()
        plant.inject_disturbance(equipment_id="dc_feeder_1")
        live = reports.live_part(plant.step(0.1), {"sst": "normal"}, plant.settings_text())
        word, pdf = self.store.write("Bus dip", TEXT, ["docx", "pdf"], lambda name: SVG, live)
        with zipfile.ZipFile(io.BytesIO(self.store.get(word).read_bytes())) as packed:
            text = packed.read("word/document.xml").decode()
            self.assertEqual(len([n for n in packed.namelist() if n.startswith("word/media/")]), 2)
        for part in ("714 V", "SST 3", "800 V breaker of row 1", "simulation"):
            self.assertIn(part, text)
        self.assertEqual(text.count("Bus dip"), 1)
        self.assertTrue(self.store.get(pdf).read_bytes().startswith(b"%PDF"))

    def test_odd_input_leaves_a_note_and_never_reads_files(self) -> None:
        drawing = '```svg\n<svg xmlns="http://www.w3.org/2000/svg"><image href="/etc/hostname"/></svg>\n```'

        def gone(name: str) -> str:
            raise KeyError(name)

        kinds = [b.kind for b in reports.parse(f"{drawing}\n```plot\ndata/9\n```\n$$ \\nonsense{{ $$\n| a | b |\n|--|--|\n| only one |\n```", gone)]
        self.assertEqual(kinds[:2], ["text", "text"])
        for name in ("../secret.pdf", "20270101-120000-x.pdf", "20270101-120000-x.txt"):
            with self.assertRaises(KeyError):
                self.store.get(name)
        with self.assertRaises(ValueError):
            self.store.write("Empty", "\n\n", ["pdf"], gone, [])

    def test_the_service_writes_and_serves_a_report(self) -> None:
        self.addCleanup(setattr, main, "report_store", main.report_store)
        main.report_store = self.store
        files = main.write_report(main.ReportRequest(title="Power & load: day 1", text="All is well today."))["plots"]
        self.assertEqual(len(files), 2)
        for name in files:
            answer = main.get_report(name.removeprefix("report/"))
            self.assertIn("attachment", answer.headers["content-disposition"])
        with self.assertRaises(HTTPException):
            main.get_report("none.pdf")
        with self.assertRaises(ValidationError):
            main.ReportRequest(title="abc", text="All is well.", plots=["../x"])


if __name__ == "__main__":
    unittest.main()
