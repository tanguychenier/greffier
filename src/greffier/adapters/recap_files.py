"""Save a reader's copy without altering Greffier's managed results."""

from __future__ import annotations

from typing import TYPE_CHECKING

from greffier.adapters.private_files import write_private_text

if TYPE_CHECKING:
    from pathlib import Path


def save_recap(target: Path, text: str, data_folder: Path) -> None:
    if target.resolve().is_relative_to(data_folder.resolve()):
        raise ValueError("Choisissez une destination en dehors du dossier de données de Greffier.")
    write_private_text(target, text)
