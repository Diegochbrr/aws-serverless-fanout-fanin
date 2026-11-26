"""Construye la capa AWS Lambda de Pillow para Linux x86_64 (Python 3.13) SIN usar Docker.

Ejecucion:
    py -3.13 scripts/build_layer.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LAYER_PYTHON_DIR = PROJECT_ROOT / "layers" / "pillow" / "python"
PILLOW_VERSION = "11.3.0"


def build_pillow_layer() -> None:
    print(f"[1/3] Limpiando directorio destino: {LAYER_PYTHON_DIR}")
    if LAYER_PYTHON_DIR.exists():
        shutil.rmtree(LAYER_PYTHON_DIR)
    LAYER_PYTHON_DIR.mkdir(parents=True, exist_ok=True)

    print(
        "[2/3] Descargando binarios precompilados Linux (manylinux2014_x86_64, cp313) "
        f"para Pillow=={PILLOW_VERSION} sin Docker..."
    )
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "install",
        f"Pillow=={PILLOW_VERSION}",
        "--platform",
        "manylinux2014_x86_64",
        "--implementation",
        "cp",
        "--python-version",
        "3.13",
        "--abi",
        "cp313",
        "--only-binary=:all:",
        "--target",
        str(LAYER_PYTHON_DIR),
        "--no-compile",
        "--quiet",
    ]
    subprocess.run(cmd, check=True)

    print("[3/3] Verificando binarios nativos Linux (.so) y ausencia de binarios Windows (.pyd)...")
    so_files = list((LAYER_PYTHON_DIR / "PIL").glob("*.so"))
    pyd_files = list((LAYER_PYTHON_DIR / "PIL").glob("*.pyd"))

    if not so_files:
        raise RuntimeError("No se encontraron binarios Linux (.so) dentro de layers/pillow/python/PIL")
    if pyd_files:
        raise RuntimeError(f"Se detectaron binarios de Windows (.pyd) no compatibles con Lambda: {pyd_files}")

    print(f"OK -> Capa Linux lista con {len(so_files)} modulos .so ({so_files[0].name}).")


if __name__ == "__main__":
    build_pillow_layer()
