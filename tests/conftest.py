"""Configuracion de rutas para ejecutar pruebas locales de las funciones Lambda."""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
COMMON_LAYER_PYTHON = PROJECT_ROOT / "layers" / "common" / "python"

if str(COMMON_LAYER_PYTHON) not in sys.path:
    sys.path.insert(0, str(COMMON_LAYER_PYTHON))
