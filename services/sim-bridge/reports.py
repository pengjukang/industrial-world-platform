"""Reports in Word and PDF, from the Markdown that the agent writes: headings, lists, tables, formulas and the plots of the
chat. The live values at the time of writing are added here, from the simulation itself and not from the agent's text."""

from __future__ import annotations

import io
import logging
import re
import threading
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

import docx
import matplotlib
import resvg_py
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from fpdf import FPDF, FontFace

logger = logging.getLogger("uvicorn.error")
FONTS = Path(matplotlib.get_data_path()) / "fonts/ttf"
FORMATS = ("docx", "pdf")
KEPT = 100
LIMITS = ("The data center is a simulation. Its layout, battery, cooling and limits are assumed values. SST test cases come from a separate "
          "50 Hz, 9.3 MW model. Text by the AI agent; check it before you act on it.")
SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "Delta": "Δ", "epsilon": "ε", "eta": "η", "theta": "θ", "lambda": "λ", "mu": "µ", "pi": "π",
    "rho": "ρ", "sigma": "σ", "tau": "τ", "phi": "φ", "varphi": "φ", "omega": "ω", "Omega": "Ω", "zeta": "ζ", "cdot": "·", "times": "×", "approx": "≈",
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "pm": "±", "degree": "°", "circ": "°", "infty": "∞", "rightarrow": "→", "to": "→",
    "quad": " ", "sum": "Σ", "int": "∫", "partial": "∂", "Phi": "Φ", "Sigma": "Σ", "%": "%",
}


class Run(NamedTuple):
    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    place: str = ""  # sub or sup


class Block(NamedTuple):
    kind: str  # heading, text, item, table, code, picture
    runs: list[Run] = []
    level: int = 0
    mark: str = ""
    rows: list[list[str]] = []
    picture: bytes = b""


def _math(source: str) -> Iterator[Run]:
    """A formula inside a sentence, as text with subscripts and superscripts."""
    inner = r"\{((?:[^{}]|\{[^{}]*\})*)\}"
    s = re.sub(r"\\d?frac" + inner + inner, r"(\1)/(\2)", source)
    s = re.sub(r"\\sqrt\{([^{}]*)\}", r"√(\1)", s)
    s = re.sub(r"\\(?:text|mathrm|mathbf|operatorname)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\^\{?\\circ\}?", "°", s)
    s = re.sub(r"\\([,;:! ])", " ", s)
    s = re.sub(r"\\([A-Za-z]+|%)", lambda m: SYMBOLS.get(m[1], m[1]), s)
    s = s.replace(r"\_", "\0")  # an underscore that is part of a name
    for m in re.finditer(r"([_^])(?:\{([^{}]*)\}|(\S))|([^_^]+)", s):
        if m[4]:
            yield Run(m[4].replace("{", "").replace("}", "").replace("\0", "_"), italic=True)
        else:
            yield Run((m[2] or m[3] or "").replace("\0", "_"), place="sub" if m[1] == "_" else "sup")


def runs_of(text: str) -> list[Run]:
    found: list[Run] = []
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text).replace(r"\(", "$").replace(r"\)", "$")
    for part in re.split(r"(\*\*.+?\*\*|`[^`]+`|\$[^$\n]+\$|(?<![\w*])\*[^*\s][^*]*\*(?!\w))", text):
        if not part:
            continue
        if part.startswith("**") and len(part) > 4:
            found += [r._replace(bold=True) for r in runs_of(part[2:-2])]
        elif part[0] == "`" and len(part) > 2:
            found.append(Run(part[1:-1], code=True))
        elif part[0] == "$" and len(part) > 2:
            found += _math(part[1:-1])
        elif part[0] == "*" and part[-1] == "*" and len(part) > 2:
            found.append(Run(part[1:-1], italic=True))
        else:
            found.append(Run(part))
    return found


def plain(text: str) -> str:
    return "".join(r.text for r in runs_of(text)).strip()


def png_of(svg: str) -> bytes:
    if re.search(r"<image|href|url\(\s*['\"]?(?!#)", svg.replace("url(#", "")):
        raise ValueError("a drawing may not load other files")
    return bytes(resvg_py.svg_to_bytes(svg_string=svg, zoom=2, background="#ffffff", skip_system_fonts=True, font_dirs=[str(FONTS)],
                                       font_family="DejaVu Sans", sans_serif_family="DejaVu Sans"))


def _formula(source: str) -> bytes:
    from matplotlib import mathtext

    out = io.BytesIO()
    one_line = " ".join(source.split()).replace(r"\text", r"\mathrm").replace(r"\dfrac", r"\frac")
    mathtext.math_to_image(f"${one_line}$", out, dpi=220, format="png")
    return out.getvalue()


def parse(markdown: str, plot: Callable[[str], str]) -> list[Block]:
    """`plot` gives the picture (SVG) of a plot's name."""
    blocks: list[Block] = []
    lines = markdown.replace("\r\n", "\n").split("\n")
    n = 0

    def picture(make: Callable[[], bytes], otherwise: str) -> None:
        try:
            blocks.append(Block("picture", picture=make()))
        except Exception as exc:  # noqa: BLE001 - a report with a gap is better than none
            logger.warning("A picture of a report could not be drawn: %s", exc)
            blocks.append(Block("text", [Run(otherwise, italic=True)]))

    while n < len(lines):
        line = lines[n].strip()
        n += 1
        if not line:
            continue
        if line.startswith("```"):
            body = []
            while n < len(lines) and not lines[n].strip().startswith("```"):
                body.append(lines[n])
                n += 1
            n += 1
            language, text = line[3:].strip().lower(), "\n".join(body)
            if language == "plot":
                for name in filter(None, map(str.strip, body)):
                    picture(lambda name=name: png_of(plot(name)), f"[The plot {name} is not kept any more]")
            elif language == "svg":
                picture(lambda text=text: png_of(text), "[A drawing could not be put here]")
            elif language == "mermaid":
                blocks.append(Block("text", [Run("[A diagram is shown in the chat only]", italic=True)]))
            else:
                blocks.append(Block("code", [Run(text, code=True)]))
        elif line.startswith("$$"):
            formula = line[2:]
            while not formula.rstrip().endswith("$$") and n < len(lines):
                formula += "\n" + lines[n]
                n += 1
            formula = formula.rstrip().removesuffix("$$").strip()
            picture(lambda formula=formula: _formula(formula), "".join(r.text for r in _math(formula)))
        elif m := re.match(r"(#{1,6})\s+(.*)", line):
            blocks.append(Block("heading", runs_of(m[2].rstrip("# ")), level=min(3, len(m[1]))))
        elif line.startswith("|") and n < len(lines) and re.fullmatch(r"\|?[\s:|-]*-[\s:|-]*\|?", lines[n].strip()):
            rows = [line]
            n += 1
            while n < len(lines) and lines[n].strip().startswith("|"):
                rows.append(lines[n].strip())
                n += 1
            cells = [[plain(c.replace(r"\|", "|")) for c in re.split(r"(?<!\\)\|", r.strip().strip("|"))] for r in rows]
            width = len(cells[0])
            blocks.append(Block("table", rows=[(r + [""] * width)[:width] for r in cells]))
        elif m := re.match(r"([-*+]|\d+[.)])\s+(.*)", line):
            blocks.append(Block("item", runs_of(m[2]), mark="•" if m[1] in "-*+" else m[1], level=(len(lines[n - 1]) - len(lines[n - 1].lstrip())) // 2))
        elif re.fullmatch(r"[-*_]{3,}", line):
            continue
        else:
            while n < len(lines) and lines[n].strip() and not re.match(r"\s*(#|[-*+]\s|\d+[.)]\s|\||```|\$\$)", lines[n]):
                line += " " + lines[n].strip()
                n += 1
            blocks.append(Block("text", runs_of(line.lstrip("> "))))
    return blocks


def live_part(frame: Mapping[str, Any], findings: Mapping[str, str], settings: str) -> list[Block]:
    """The plant as it was when the report was written."""
    d = frame["datacenter"]
    rows = [["", "Plant", *(f"SST {s['sst']}" for s in d["ssts"])]]
    for name, key, unit in (("Grid power", "grid_mw", "MW"), ("SST power", "sst_mw", "MW"), ("Battery power, + gives", "battery_mw", "MW"), ("Load", "load_mw", "MW"),
                            ("Load served", "served_pct", "%"), ("SST losses", "loss_kw", "kW"), ("800 V bus", "bus_v", "V"), ("Hottest junction", "junction_c", "°C"),
                            ("Battery charge", "soc_pct", "%"), ("Hottest coolant", "coolant_c", "°C")):
        rows.append([name, *(f"{s[key]} {unit}" for s in (d, *d["ssts"]))])
    alarms = [Block("item", [Run(f"{a['severity']}: {a['message']}")], mark="•") for a in frame["alarms"][:20]] or [Block("text", [Run("No alarms.")])]
    families = {"sst": "SSTs", "dcdc": "Battery converters", "bms": "Batteries", "cdu": "Coolant units"}
    return [Block("heading", [Run("Data when this report was written")], level=1),
            Block("text", [Run("Read from the live simulation by the report writer, not by the AI agent. " + settings)]),
            Block("table", rows=rows), Block("heading", [Run("Alarms")], level=2), *alarms,
            *([Block("heading", [Run("Condition")], level=2), Block("table", rows=[["Machines", "Finding"], *([families.get(k, k), v] for k, v in findings.items())])]
              if findings else [])]


def _docx(title: str, made: str, blocks: list[Block]) -> bytes:
    d = docx.Document()
    d.core_properties.title, d.core_properties.author = title, "ForgeWorld agent"
    for section in d.sections:
        section.page_width, section.page_height = Cm(21), Cm(29.7)
        section.left_margin = section.right_margin = Cm(2.2)
        section.top_margin = section.bottom_margin = Cm(2)
    d.styles["Normal"].font.name, d.styles["Normal"].font.size = "Calibri", Pt(11)

    def put(paragraph: Any, runs: list[Run]) -> None:
        for r in runs:
            run = paragraph.add_run(r.text)
            run.bold, run.italic = r.bold or None, r.italic or None
            run.font.subscript, run.font.superscript = r.place == "sub" or None, r.place == "sup" or None
            if r.code:
                run.font.name, run.font.size = "Consolas", Pt(9.5)

    d.add_heading(title, 0)
    d.add_paragraph().add_run(made).font.color.rgb = RGBColor(0x59, 0x63, 0x70)
    for b in blocks:
        if b.kind == "heading":
            put(d.add_heading(level=b.level), b.runs)
        elif b.kind == "item":
            p = d.add_paragraph(style="List Bullet") if b.mark == "•" else d.add_paragraph()
            if b.mark != "•":
                p.paragraph_format.left_indent, p.paragraph_format.first_line_indent = Cm(0.9), Cm(-0.6)
                p.add_run(f"{b.mark} ")
            if b.level:
                p.paragraph_format.left_indent = Cm(0.9 + 0.6 * b.level)
            put(p, b.runs)
        elif b.kind == "table":
            t = d.add_table(rows=0, cols=len(b.rows[0]), style="Light Grid Accent 1")
            for n, row in enumerate(b.rows):
                for cell, value in zip(t.add_row().cells, row, strict=True):
                    run = cell.paragraphs[0].add_run(value)
                    run.font.size, run.bold = Pt(9.5), n == 0
            head = OxmlElement("w:tblHeader")  # repeated on every page
            head.set(qn("w:val"), "true")
            t.rows[0]._tr.get_or_add_trPr().append(head)  # noqa: SLF001
            d.add_paragraph()
        elif b.kind == "picture":
            inches = _inches(b.picture)
            d.add_picture(io.BytesIO(b.picture), width=Cm(min(16.5, inches * 2.54)))
            d.paragraphs[-1].alignment = WD_ALIGN_PARAGRAPH.CENTER
        else:
            put(d.add_paragraph(), b.runs)
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def _inches(png: bytes) -> float:
    """Width for the page: pictures are drawn with about 200 points per inch."""
    return int.from_bytes(png[16:20], "big") / 200


def _height_mm(png: bytes, widest: float) -> float:
    return min(widest, _inches(png) * 25.4) * int.from_bytes(png[20:24], "big") / int.from_bytes(png[16:20], "big")


class _Pdf(FPDF):
    def footer(self) -> None:
        self.set_y(-12)
        self.set_font("sans", size=8)
        self.set_text_color(110)
        self.cell(0, 6, f"{self.page_no()} / {{nb}}", align="C")
        self.set_text_color(20)


def _pdf(title: str, made: str, blocks: list[Block]) -> bytes:
    p = _Pdf(format="A4")
    for style, name in (("", "DejaVuSans"), ("B", "DejaVuSans-Bold"), ("I", "DejaVuSans-Oblique"), ("BI", "DejaVuSans-BoldOblique")):
        p.add_font("sans", style, FONTS / f"{name}.ttf")
    p.add_font("mono", "", FONTS / "DejaVuSansMono.ttf")
    p.set_title(title)
    p.set_author("ForgeWorld agent")
    p.set_margins(20, 18)
    p.set_auto_page_break(True, 18)
    p.add_page()

    def put(runs: list[Run], size: float, height: float, bold: bool = False) -> None:
        def font(r: Run) -> None:
            if r.code:
                p.set_font("mono", size=size * 0.92)
            else:
                p.set_font("sans", ("B" if r.bold or bold else "") + ("I" if r.italic else ""), size)
            p.char_vpos = {"sub": "SUB", "sup": "SUP"}.get(r.place, "LINE")

        words: list[list[Run]] = [[]]  # a word may have parts in different styles, such as an index
        for r in runs:
            for piece in re.findall(r"\s+|\S+", r.text):
                if piece.isspace():
                    words += [[r._replace(text=" ")], []]
                else:
                    words[-1].append(r._replace(text=piece))
        for word in filter(None, words):
            wide = 0.0
            for r in word:
                font(r)
                wide += p.get_string_width(r.text)
            if p.x > p.l_margin and p.x + wide > p.w - p.r_margin - 1:
                p.ln(height)
            if word[0].text == " " and p.x <= p.l_margin:
                continue
            for r in word:
                font(r)
                p.write(height, r.text)
        p.char_vpos = "LINE"
        p.ln(height)

    p.set_font("sans", "B", 18)
    p.multi_cell(0, 9, title, align="L", new_x="LMARGIN", new_y="NEXT")
    p.set_font("sans", size=9)
    p.set_text_color(90)
    p.multi_cell(0, 5, made, align="L", new_x="LMARGIN", new_y="NEXT")
    p.set_text_color(20)
    p.ln(3)
    for b, following in zip(blocks, [*blocks[1:], None], strict=True):
        if b.kind == "heading":
            p.ln(3)
            if p.will_page_break(12 + _height_mm(following.picture, p.epw) if following and following.picture else 24):
                p.add_page()
            put(b.runs, {1: 14, 2: 12}.get(b.level, 10.5), 7, bold=True)
            p.ln(1)
        elif b.kind == "item":
            left = p.l_margin
            p.set_font("sans", size=10)
            p.set_x(left + 3 + 5 * b.level)
            p.cell(7, 5.5, b.mark)
            p.set_left_margin(left + 10 + 5 * b.level)
            put(b.runs, 10, 5.5)
            p.set_left_margin(left)
            p.set_x(left)
        elif b.kind == "table":
            p.set_font("sans", size=8.5)
            with p.table(text_align="LEFT", line_height=5, padding=1, headings_style=FontFace(emphasis="BOLD", fill_color=(226, 235, 245))) as table:
                for row in b.rows:
                    table.row(row)
            p.ln(3)
        elif b.kind == "picture":
            p.image(io.BytesIO(b.picture), w=min(p.epw, _inches(b.picture) * 25.4), x="C")
            p.ln(3)
        elif b.kind == "code":
            p.set_font("mono", size=8.5)
            p.multi_cell(0, 4.5, b.runs[0].text, align="L", fill=False, new_x="LMARGIN", new_y="NEXT")
            p.ln(2)
        else:
            put(b.runs, 10, 5.5)
            p.ln(1.5)
    return bytes(p.output())


WRITERS = {"docx": _docx, "pdf": _pdf}


class Reports:
    def __init__(self, folder: Path) -> None:
        self.folder, self._lock = folder, threading.Lock()

    def write(self, title: str, markdown: str, formats: list[str], plot: Callable[[str], str], live: list[Block]) -> list[str]:
        """Names of the files."""
        now = datetime.now().astimezone()
        title = " ".join(title.split())
        body = parse(markdown, plot)
        if body and body[0].kind == "heading" and "".join(r.text for r in body[0].runs).strip().lower() == title.lower():
            body = body[1:]  # the agent wrote the title once more
        if not body:
            raise ValueError("The report has no text")
        made = f"Written by the ForgeWorld agent on {now:%d %B %Y, %H:%M %Z}. {LIMITS}"
        name = f"{now:%Y%m%d-%H%M%S}-{re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:50] or 'report'}"
        files = {f"{name}.{kind}": WRITERS[kind](title, made, [*body, *live]) for kind in formats}
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            for file, data in files.items():
                (self.folder / file).write_bytes(data)
            for old in sorted((f for f in self.folder.iterdir() if f.suffix[1:] in FORMATS), key=lambda f: f.stat().st_mtime)[:-KEPT]:
                old.unlink(missing_ok=True)
        return list(files)

    def get(self, name: str) -> Path:
        if not re.fullmatch(r"[\d]{8}-[\d]{6}-[a-z0-9-]+\.(docx|pdf)", name) or not (self.folder / name).is_file():
            raise KeyError(name)
        return self.folder / name
