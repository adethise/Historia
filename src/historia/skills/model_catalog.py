"""The local models Historia was tested with, and where installed ones are found
(ADR 0016, amendment of 2026-11-30).

Every download is pinned: a fixed llama.cpp release and a fixed Hugging Face revision,
with the exact size and SHA-256 of the file checked on this project's machine. A file
that differs is refused, so the catalog never silently changes what runs.

Any GGUF model can still be used; the catalog only makes the tested ones easy to get.
"""

from __future__ import annotations

import os
import shutil
import string
from dataclasses import dataclass
from pathlib import Path

FOLDER_NAME = "HistoriaModels"
MODELS_DIR = "models"
LLAMA_DIR = "llama.cpp"
DOWNLOADS_DIR = "downloads"
SERVER_EXE = "llama-server.exe"


@dataclass(frozen=True)
class Download:
    name: str  # file name on disk
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class CatalogModel:
    key: str
    title: str
    note: str  # what the fixture evaluation found (docs/plans/phase-3.md §12.1)
    min_vram_gb: int
    download: Download
    recommended: bool = False

    @property
    def file(self) -> str:
        return self.download.name


@dataclass(frozen=True)
class Runtime:
    """A llama.cpp release for Windows: its archives unzip into one folder."""

    tag: str
    archives: tuple[Download, ...]
    note: str

    @property
    def size(self) -> int:
        return sum(a.size for a in self.archives)


def _hf(repo: str, revision: str, file: str, size: int, sha256: str) -> Download:
    return Download(file, f"https://huggingface.co/{repo}/resolve/{revision}/{file}", size, sha256)


def _gh(tag: str, file: str, size: int, sha256: str) -> Download:
    url = f"https://github.com/ggml-org/llama.cpp/releases/download/{tag}/{file}"
    return Download(file, url, size, sha256)


LLAMA_CPP = Runtime(
    tag="b12818",
    archives=(
        _gh(
            "b12818",
            "llama-b12818-bin-win-cuda-13.5-x64.zip",
            232_715_956,
            "6db87a3398af56051e5ad1bc3a93be5db3324d8c0589aaa733201ba5c2737666",
        ),
        _gh(
            "b12818",
            "cudart-llama-bin-win-cuda-13.5-x64.zip",
            426_314_199,
            "c2bf4cc202bfbaaa7a0b75f5082457c3811326947bb216059b72839d844e9cba",
        ),
    ),
    note="llama.cpp b12818 for Windows with NVIDIA CUDA (the server that runs a model)",
)

MODELS: tuple[CatalogModel, ...] = (
    CatalogModel(
        "qwen3.6-27b",
        "Qwen 3.6 27B (Q4_K_M)",
        "Recommended: fewest errors in the tests. About 3 hours for a 4.5-hour session "
        "on an RTX 4090.",
        min_vram_gb=24,
        recommended=True,
        download=_hf(
            "unsloth/Qwen3.6-27B-GGUF",
            "82d411acf4a06cfb8d9b073a5211bf410bfc29bf",
            "Qwen3.6-27B-Q4_K_M.gguf",
            16_817_244_384,
            "5ed60d0af4650a854b1755bd392f9aef4872643dc25a254bc68043fa638392a0",
        ),
    ),
    CatalogModel(
        "gemma4-26b-a4b",
        "Gemma 4 26B-A4B (UD-Q4_K_XL)",
        "About three times faster than Qwen, but more labels to correct.",
        min_vram_gb=24,
        download=_hf(
            "unsloth/gemma-4-26B-A4B-it-GGUF",
            "c099eb48e663fd284577b04978a94ffccb261841",
            "gemma-4-26B-A4B-it-UD-Q4_K_XL.gguf",
            17_010_980_576,
            "ef728c8e0c337fd1067b947af006e38a9ef2419e56feced4fd29b4bf0636e30c",
        ),
    ),
    CatalogModel(
        "mistral-small-3.2-24b",
        "Mistral Small 3.2 24B (Q4_K_M)",
        "Not recommended: weakest at telling in-character from out-of-character speech.",
        min_vram_gb=24,
        download=_hf(
            "unsloth/Mistral-Small-3.2-24B-Instruct-2506-GGUF",
            "b750ec2299225e492f1bd27cab88a0a595fa848f",
            "Mistral-Small-3.2-24B-Instruct-2506-Q4_K_M.gguf",
            14_333_922_848,
            "a3cc56310807ed0d145eaf9f018ccda9ae7ad8edb41ec870aa2454b0d4700b3c",
        ),
    ),
    CatalogModel(
        "gemma4-12b",
        "Gemma 4 12B (Q4_K_M)",
        "For graphics cards with 12–16 GB only: many more errors, review its labels closely.",
        min_vram_gb=12,
        download=_hf(
            "unsloth/gemma-4-12b-it-GGUF",
            "fc034cfff751157913579611efad8462ac1be606",
            "gemma-4-12b-it-Q4_K_M.gguf",
            7_121_861_440,
            "0a270ec9fe6b34f4a0d33992b6135117b484ebc4766ab76b51d4ae8c457e4c42",
        ),
    ),
)


def recommended() -> CatalogModel:
    return next(m for m in MODELS if m.recommended)


def by_file(path: str | Path) -> CatalogModel | None:
    """The catalog entry for a model file, by its name."""
    name = Path(path).name.lower()
    return next((m for m in MODELS if m.file.lower() == name), None)


def gb(size: int) -> str:
    return f"{size / 1e9:.1f} GB"


# -- where models are ----------------------------------------------------------------------


def default_roots() -> list[Path]:
    """Folders Historia looks in: ``%LOCALAPPDATA%\\Historia\\models`` and a
    ``HistoriaModels`` folder at the top of any drive. Nothing is searched deeper."""
    roots = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(Path(local) / "Historia" / "models")
    if os.name == "nt":
        roots += [Path(f"{d}:\\") / FOLDER_NAME for d in string.ascii_uppercase]
    return [r for r in roots if r.is_dir()]


def _fixed_drives() -> list[Path]:
    if os.name != "nt":
        return [Path.home()]
    import ctypes

    drive_fixed = 3
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    return [
        Path(f"{d}:\\")
        for d in string.ascii_uppercase
        if kernel32.GetDriveTypeW(f"{d}:\\") == drive_fixed
    ]


def default_download_root() -> Path:
    """An existing models folder, else ``HistoriaModels`` on the fixed drive with the
    most free space (models take 7–17 GB each)."""
    existing = [r for r in default_roots() if r.name == FOLDER_NAME]
    if existing:
        return existing[0]
    drives = _fixed_drives()
    best = max(drives, key=lambda d: shutil.disk_usage(d).free, default=Path.home())
    return best / FOLDER_NAME


@dataclass(frozen=True)
class Installed:
    models: tuple[Path, ...]  # first part only, for split models
    server_exe: Path | None

    def best_model(self) -> Path | None:
        """The recommended model if present, else another tested one, else any."""
        ranked = sorted(
            self.models,
            key=lambda p: (
                not ((m := by_file(p)) and m.recommended),
                by_file(p) is None,
                str(p).lower(),
            ),
        )
        return ranked[0] if ranked else None


def is_first_part(path: Path) -> bool:
    return "-of-" not in path.stem or path.stem.rsplit("-of-", 1)[0].endswith("00001")


def find_installed(roots: list[Path]) -> Installed:
    """Models in ``<root>`` and ``<root>\\models``; llama-server.exe in ``<root>`` or
    ``<root>\\llama.cpp\\<release>`` (the newest release first)."""
    models: dict[str, Path] = {}
    exes: list[Path] = []
    for root in roots:
        for folder in (root, root / MODELS_DIR):
            if folder.is_dir():
                for p in sorted(folder.glob("*.gguf")):
                    if is_first_part(p) and p.is_file():
                        models.setdefault(str(p).lower(), p)
        if (root / SERVER_EXE).is_file():
            exes.append(root / SERVER_EXE)
        releases = root / LLAMA_DIR
        if releases.is_dir():
            found = [d / SERVER_EXE for d in releases.iterdir() if (d / SERVER_EXE).is_file()]
            exes += sorted(found, key=lambda p: _release_number(p.parent.name), reverse=True)
    return Installed(tuple(models.values()), exes[0] if exes else None)


def _release_number(tag: str) -> int:
    digits = "".join(c for c in tag if c.isdigit())
    return int(digits) if digits else -1


def model_path(root: Path, model: CatalogModel) -> Path:
    return root / MODELS_DIR / model.file


def runtime_dir(root: Path, runtime: Runtime = LLAMA_CPP) -> Path:
    return root / LLAMA_DIR / runtime.tag
