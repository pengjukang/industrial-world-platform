"""Collects the SST's specifications and control code into library/library.json, where the agent looks things up.

    python scripts/build_library.py --model <SST model project> --specs <SST specification project>

Only committed files are read, and neither project is changed. The library stays on this machine: git and the Docker
images leave the folder out, because these documents are not public.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import re
import shutil
import subprocess
import tarfile
import tempfile
from datetime import date
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "library" / "library.json"

STAR = "35 kV star SST, 72 modules of 135 kW (the SST of this data center and of its test cases)"
DELTA = "13.8 kV delta SST, 51 cells of 49 kW, 2.5 MW (another machine: its numbers do not hold for this data center)"
ANY = "any SST (requirements and modelling rules)"

MODEL_DOCS = {"DESIGN_BASIS": "design_basis", "REVIEW": "review", "SPECIFICATION": "module_spec"}
SPEC_DOCS = {
    "01_Design_Spec": ("design_spec", DELTA), "02_Hardware_Design_Doc": ("hardware_design", DELTA),
    "03_Plant_Model_Spec": ("plant_model", DELTA), "04_Controls_Model_Spec": ("controls_model", DELTA),
    "05_Control_Design_Doc": ("control_design", DELTA), "06_Test_Spec": ("test_spec", DELTA),
    "07_Model_Requirement_Spec": ("model_requirements", ANY), "08_Modeling_Standard": ("modeling_standard", ANY),
    "09_Modeling_Specification": ("modeling_spec", ANY),
}
CODE = ("src/c/", "include/", "src/pinn_sst/controllers/", "src/pinn_sst/plant/", "src/pinn_sst/physics/", "src/pinn_sst/sst_params.py")
NOT_CODE = ("pinn_weights.h",)  # only numbers of a neural network


def git(folder: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True).stdout


def sections(name: str, machine: str, text: str, source: str) -> list[dict]:
    """A document cut at its headings, each with the trail of headings above it."""
    found: list[dict] = []
    trail: list[str] = []
    fenced = False
    used: set[str] = set()
    for number, line in enumerate(text.splitlines(), 1):
        fenced ^= line.startswith("```")
        heading = None if fenced else re.match(r"(#{1,6})\s+(.*)", line)
        if heading or not found:
            title = re.sub(r"\\(.)", r"\1", heading[2]).strip() if heading else name
            level = len(heading[1]) if heading else 1
            trail = [*trail[: level - 1], title]
            numbered = re.match(r"(\d+[A-Z]?(?:\.\d+)*[a-z]?)\.?\s", title)
            key = numbered[1] if numbered else re.sub(r"\W+", "-", title.lower()).strip("-")[:40] or "start"
            while key in used:
                key += "+"
            used.add(key)
            found.append({"id": f"{name} {key}", "title": " > ".join(trail[1:] or trail), "machine": machine, "file": source,
                          "line": number, "kind": "document", "text": ""})
        found[-1]["text"] += re.sub(r"\\([_*<>\[\]#~])", r"\1", line) + "\n"
    return [s for s in found if len(s["text"].strip().splitlines()) > 1]


def c_functions(text: str) -> list[tuple[str, int, int]]:
    lines, found = text.splitlines(), []
    for i, line in enumerate(lines):
        start = re.match(r"(?!typedef|#|//)[A-Za-z_][\w\s*]*?\b(\w+)\s*\([^;]*$", line)
        if not start:
            continue
        body = next((j for j in range(i, min(i + 30, len(lines))) if "{" in lines[j] or ";" in lines[j]), None)
        if body is None or "{" not in lines[body]:
            continue
        end = i if lines[body].rstrip().endswith("}") else next((j for j in range(body, len(lines)) if lines[j].startswith("}")), len(lines) - 1)
        found.append((start[1], i + 1, end + 1))
    return found


def python_functions(text: str) -> list[tuple[str, int, int]]:
    found = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef):
                found.append((prefix + child.name, child.lineno, child.end_lineno or child.lineno))
            elif isinstance(child, ast.ClassDef):
                found.append((prefix + child.name, child.lineno, child.lineno + 12))
                visit(child, f"{prefix}{child.name}.")

    visit(ast.parse(text), "")
    return found


def compiler_findings(files: dict[str, bytes]) -> list[str]:
    """What the C compiler's own analysis has to say; nothing is run."""
    gcc = shutil.which("gcc")
    if not gcc:
        return ["gcc is not installed, so the C code was not checked"]
    found: set[str] = set()
    with tempfile.TemporaryDirectory() as folder:
        for name, data in files.items():
            path = Path(folder, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        for name in sorted(n for n in files if n.endswith(".c")):
            run = subprocess.run([gcc, "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Wshadow", "-Wdouble-promotion", "-Wfloat-conversion", "-fanalyzer",
                                  "-Iinclude", "-Isrc/c", "-c", name, "-o", "/dev/null"], cwd=folder, capture_output=True, text=True, timeout=300)
            found |= {line for line in run.stderr.splitlines() if re.search(r": (warning|error|fatal error):", line)}
    return sorted(found) or ["no warnings"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", type=Path, required=True, help="project with docs/DESIGN_BASIS.md and the controller code")
    parser.add_argument("--specs", type=Path, required=True, help="project with docs/01_Design_Spec.md and the other specifications")
    args = parser.parse_args()
    entries: list[dict] = []
    files: dict[str, list[str]] = {}
    commits = {}
    for role, folder in (("model", args.model), ("specs", args.specs)):
        commits[role] = git(folder, "rev-parse", "--short", "HEAD").decode().strip()
    for stem, name in MODEL_DOCS.items():
        source = f"docs/{stem}.md"
        entries += sections(name, STAR, git(args.model, "show", f"HEAD:{source}").decode(), source)
    for stem, (name, machine) in SPEC_DOCS.items():
        source = f"docs/{stem}.md"
        entries += sections(name, machine, git(args.specs, "show", f"HEAD:{source}").decode(), source)
    with tarfile.open(fileobj=io.BytesIO(git(args.model, "archive", "HEAD", "src", "include"))) as tar:
        archive = {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}  # type: ignore[union-attr]
    for source, data in archive.items():
        if not source.startswith(CODE) or source.endswith(NOT_CODE) or not source.endswith((".c", ".h", ".py")) or not data.strip():
            continue
        text = data.decode()
        files[source] = text.splitlines()
        language = "Python, runs the test cases" if source.endswith(".py") else "C, the controller for PSCAD and the DSP"
        for name, start, end in (python_functions if source.endswith(".py") else c_functions)(text):
            above = start - 1
            while above and re.match(r"\s*(//|\*|/\*|#(?!include|define|if|endif))", files[source][above - 1]):
                above -= 1
            entries.append({"id": f"{source}:{name}", "title": f"{name} ({language})", "machine": STAR, "file": source, "line": above + 1,
                            "end": end, "kind": "code", "text": ""})
    library = {"built": date.today().isoformat(), "commits": commits, "entries": entries, "files": files,
               "compiler": compiler_findings({n: d for n, d in archive.items() if n.startswith(("src/c/", "include/"))})}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(library, ensure_ascii=False))
    OUT.chmod(0o600)
    documents = sum(e["kind"] == "document" for e in entries)
    print(f"{OUT}: {documents} sections, {len(entries) - documents} functions in {len(files)} files, "
          f"{len(library['compiler'])} compiler findings, model {commits['model']}, specifications {commits['specs']}")


if __name__ == "__main__":
    main()
