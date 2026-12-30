"""
catalog.py — Catálogos de alimentos por región, leídos de los Excel en catalogos/.

Para cambiar un alimento: edita el Excel y súbelo a GitHub (carpeta catalogos/).
No hace falta tocar código. Se lee la hoja MASTER de cada archivo.

Región por LADA del teléfono:  52 → MX  ·  1 → USA_CAN  ·  otras → MX
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from openpyxl import load_workbook

log = logging.getLogger("nutri.catalog")

FOLDER = Path(__file__).with_name("catalogos")
DEFAULT_REGION = "MX"
REGION_FILES = {"MX": "*_MX_*.xlsx", "USA_CAN": "*_USA_CAN_*.xlsx"}

# Hoja del Excel (columna Grupo7) → grupo interno del motor
GROUP_KEYS = {
    "1_Proteinas_magras": "protein",
    "2_Carbohidratos_fibra": "carb",
    "3_Verduras_volumen": "veg",
    "4_Frutas": "fruit",
    "5_Grasas_saludables": "fat",
    "6_Lacteos": "dairy",
    "7_Gustos_flexibles": "flex",
}
MENU_ORDER = ("protein", "carb", "veg", "fruit", "fat", "dairy", "flex")


@dataclass(frozen=True)
class Food:
    code: str
    group: str
    es: str
    en: str
    grams_per_eq: float | None   # None = libre (o gusto flexible)
    kcal: int
    factor: float                # peso de compra por gramo de porción
    measure_es: str
    measure_en: str

    def name(self, lang: str) -> str:
        return self.en if lang == "en" else self.es


def region_for_phone(phone: str | None) -> str:
    digits = re.sub(r"\D", "", phone or "")
    if digits.startswith("52"):
        return "MX"
    if digits.startswith("1"):
        return "USA_CAN"
    return DEFAULT_REGION


def _num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


@lru_cache
def load(region: str) -> dict[str, list[Food]]:
    """Alimentos de la región, por grupo, en el orden del Excel (máx. 9 por grupo)."""
    region = region if region in REGION_FILES else DEFAULT_REGION
    files = sorted(FOLDER.glob(REGION_FILES[region]))
    if not files:
        raise FileNotFoundError(f"No hay catálogo para {region} en {FOLDER}")
    ws = load_workbook(files[0], read_only=True, data_only=True)["MASTER"]
    rows = ws.iter_rows(values_only=True)
    head = [str(h).strip() if h else "" for h in next(rows)]
    col = {h: i for i, h in enumerate(head)}
    groups: dict[str, list[Food]] = {g: [] for g in MENU_ORDER}
    for r in rows:
        group = GROUP_KEYS.get(r[col["Grupo7"]])
        if not group or not r[col["Código"]]:
            continue
        libre = str(r[col["Libre"]]).strip().lower() in ("sí", "si", "yes")
        grams = _num(r[col["Porción (g)"]])
        groups[group].append(Food(
            code=str(r[col["Código"]]).strip(),
            group=group,
            es=str(r[col["Alimento (ES)"]]).strip(),
            en=str(r[col["Food (EN)"]]).strip(),
            grams_per_eq=None if (libre or group == "flex") else grams,
            kcal=int(_num(r[col["Kcal"]], 0)),
            factor=_num(r[col["Factor compra"]], 1.0) or 1.0,
            measure_es=str(r[col["Medida casera (ES)"]] or ""),
            measure_en=str(r[col["Household measure (EN)"]] or ""),
        ))
    for g, items in groups.items():
        if len(items) > 9:
            log.warning("Catálogo %s: el grupo %s tiene %s alimentos; se usan los primeros 9", region, g, len(items))
            groups[g] = items[:9]
    return groups


def by_code(region: str) -> dict[str, Food]:
    return {f.code: f for items in load(region).values() for f in items}
