"""
pdf_guide.py — Guía nutricional en PDF horizontal (tamaño Carta).

Se genera en memoria y se envía por WhatsApp: NO se guarda en disco ni en la
base de datos (los datos de salud no salen del servidor).

Estructura (tomada del formato de referencia):
  Página 1: encabezado con logo · alias y título · resumen (kcal, IMC, cintura)
            · tabla de equivalentes AL DÍA / DESAYUNO / COLACIÓN / COMIDA / CENA
            · equivalencias de los alimentos elegidos · ejemplo de menú
  Página 2: lista de compras semanal · gustos flexibles · recomendaciones
  Todas:    pie con aviso de orientación educativa y número de página

Dependencia: pip install fpdf2
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from fpdf import FPDF

from config import get_settings
from nutrition import (
    GROUP_ORDER, MEALS, SELECTABLE, Plan, _foods, _treat_frequency, distribute,
    menu_example, shopping_list,
)

LOGO = Path(__file__).with_name("logo_nutri_ia.png")   # Opcional: sin logo, el PDF sale igual
GREEN = (46, 125, 50)
LIGHT = (232, 245, 233)
GRAY = (90, 90, 90)

L = {
    "es": {
        "subtitle": "Guía de orientación alimentaria educativa",
        "title": "Guía nutricional semanal ({goal})",
        "goal": {"lose": "bajar de peso", "maintain": "mantener peso", "gain": "subir de peso"},
        "energy": "Energía diaria", "bmi": "IMC", "whtr": "Cintura/estatura",
        "repeat": "Repite esta guía cada semana durante tu seguimiento de {weeks} semanas.",
        "date": "Fecha",
        "cols": ("GRUPO", "AL DÍA", "DESAYUNO", "COLACIÓN", "COMIDA", "CENA"),
        "groups": {"veg": "Verduras", "fruit": "Frutas", "carb": "Cereales y tubérculos sin grasa",
                   "legume": "Leguminosas", "protein": "Origen animal (bajo en grasa)",
                   "fat": "Aceites y grasas", "dairy": "Leche y yogur"},
        "equiv": "Equivalencias de tus alimentos (1 porción =)",
        "free": "libre",
        "menu": "EJEMPLO DE MENÚ (un día)",
        "meals": {"breakfast": "DESAYUNO", "snack": "COLACIÓN", "lunch": "COMIDA", "dinner": "CENA"},
        "shop": "LISTA DE COMPRAS SEMANAL",
        "shop_cols": ("ALIMENTO", "PORCIÓN", "PORC. / SEMANA", "COMPRAR", "NOTA"),
        "shop_note": ("Los alimentos de un mismo grupo se reparten en partes iguales. "
                      "* Peso de compra aproximado (crudo o con merma)."),
        "flex": "GUSTOS FLEXIBLES",
        "flex_note": "El día que lo comas, omite los cereales y el aceite de esa comida.",
        "recs": "RECOMENDACIONES",
        "rec_list": ("Agua simple como bebida principal.",
                     "Reparte tus porciones en 3 comidas y 1 colación; las verduras libres se pueden comer a cualquier hora.",
                     "Pesa los alimentos al menos la primera semana para aprender el tamaño de las porciones.",
                     "Una vez por semana, en WhatsApp, toca el botón Seguimiento y escribe tu peso, en ayunas y a la misma hora."),
        "footer": ("Orientación alimentaria educativa basada en El Plato del Bien Comer (NOM-043-SSA2-2012) "
                   "y el Sistema Mexicano de Alimentos Equivalentes. Depende 100 % de la veracidad de los datos "
                   "capturados. Los resultados dependen del seguimiento del usuario, no del documento en sí. No sustituye la consulta con un profesional de la salud."),
        "page": "Página",
    },
    "en": {
        "subtitle": "Educational food guidance",
        "title": "Weekly nutrition guide ({goal})",
        "goal": {"lose": "lose weight", "maintain": "maintain weight", "gain": "gain weight"},
        "energy": "Daily energy", "bmi": "BMI", "whtr": "Waist-to-height",
        "repeat": "Repeat this guide every week during your {weeks}-week follow-up.",
        "date": "Date",
        "cols": ("GROUP", "PER DAY", "BREAKFAST", "SNACK", "LUNCH", "DINNER"),
        "groups": {"veg": "Vegetables", "fruit": "Fruit", "carb": "Grains & tubers (no fat)",
                   "legume": "Legumes", "protein": "Animal protein (low fat)", "fat": "Oils & fats",
                   "dairy": "Dairy"},
        "equiv": "Your food exchanges (1 portion =)",
        "free": "unlimited",
        "menu": "SAMPLE MENU (one day)",
        "meals": {"breakfast": "BREAKFAST", "snack": "SNACK", "lunch": "LUNCH", "dinner": "DINNER"},
        "shop": "WEEKLY SHOPPING LIST",
        "shop_cols": ("FOOD", "PORTION", "PORT. / WEEK", "TO BUY", "NOTE"),
        "shop_note": ("Foods in the same group are split equally. "
                      "* Approximate purchase weight (raw or with waste)."),
        "flex": "FLEXIBLE TREATS",
        "flex_note": "On that day, skip the grains and oil of that meal.",
        "recs": "RECOMMENDATIONS",
        "rec_list": ("Plain water as your main drink.",
                     "Split your portions into 3 meals and 1 snack; unlimited vegetables can be eaten anytime.",
                     "Weigh your food at least during the first week to learn portion sizes.",
                     "Once a week, on WhatsApp, tap the Follow-up button and type your weight, fasting and at the same time."),
        "footer": ("Educational food guidance based on Mexico's Healthy Eating Plate (NOM-043-SSA2-2012) "
                   "and the Mexican Food Exchange System. It depends 100% on the accuracy of the data entered. "
                   "It does not replace a consultation with a health professional."),
        "page": "Page",
    },
}


def _safe(txt: str) -> str:
    """Las fuentes integradas del PDF solo admiten Latin-1 (incluye acentos y ñ)."""
    return str(txt).replace("≈", "aprox.").replace("–", "-").replace("—", "-").encode(
        "latin-1", "replace").decode("latin-1")


def _num(x: float) -> str:
    return "" if not x else f"{x:g}"


class _GuidePDF(FPDF):
    def __init__(self, lang: str):
        super().__init__(orientation="L", unit="mm", format="Letter")
        self.lbl = L[lang]
        self.set_auto_page_break(auto=True, margin=22)
        self.set_margins(15, 12, 15)

    def header(self):
        if LOGO.exists():
            self.image(str(LOGO), x=15, y=8, h=16)
        s = get_settings()
        self.set_xy(150, 9)
        self.set_font("Helvetica", "B", 11)
        self.set_text_color(*GREEN)
        self.cell(0, 5, _safe(self.lbl["subtitle"]), align="R", new_x="LMARGIN", new_y="NEXT")
        self.set_x(150)
        self.set_font("Helvetica", "I", 9)
        self.set_text_color(*GRAY)
        self.cell(0, 5, _safe(s.company_legal_name), align="R", new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(*GREEN)
        self.line(15, 27, self.w - 15, 27)
        self.set_y(30)
        self.set_text_color(0, 0, 0)

    def footer(self):
        self.set_y(-18)
        self.set_font("Helvetica", "", 7)
        self.set_text_color(*GRAY)
        self.multi_cell(self.w - 60, 3.5, _safe(self.lbl["footer"]), new_x="LMARGIN", new_y="NEXT")
        self.set_xy(self.w - 40, -18)
        self.cell(25, 4, f"{self.lbl['page']} {self.page_no()}", align="R")

    def section(self, title: str):
        self.ln(2)
        self.set_font("Helvetica", "B", 11)
        self.set_text_color(*GREEN)
        self.cell(0, 7, _safe(title), new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(0, 0, 0)

    def table(self, headers, rows, widths, left_cols=(0,)):
        self.set_font("Helvetica", "B", 9)
        self.set_fill_color(*LIGHT)
        for h, w in zip(headers, widths):
            self.cell(w, 7, _safe(h), border=1, align="C", fill=True)
        self.ln()
        for row in rows:
            for i, (val, w) in enumerate(zip(row, widths)):
                self.set_font("Helvetica", "B" if i == 0 else "", 9)
                self.cell(w, 6.5, _safe(val), border=1, align="L" if i in left_cols else "C")
            self.ln()


def build_guide_pdf(plan: Plan, lang: str, alias: str | None, weeks: int,
                    issued: date | None = None) -> bytes:
    lbl = L["es" if lang != "en" else "en"]
    pdf = _GuidePDF("es" if lang != "en" else "en")
    pdf.add_page()

    # ---------- Título ----------
    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(0, 9, _safe((alias or "").upper()), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 13)
    pdf.cell(0, 7, _safe(lbl["title"].format(weeks=weeks, goal=lbl["goal"].get(plan.goal, plan.goal))),
             align="C", new_x="LMARGIN", new_y="NEXT")
    summary = f"{lbl['energy']}: {plan.kcal} kcal   |   {lbl['bmi']}: {plan.bmi}"
    if plan.whtr:
        summary += f"   |   {lbl['whtr']}: {plan.whtr}"
    summary += f"   |   {lbl['date']}: {(issued or date.today()).strftime('%d/%m/%Y')}"
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(*GRAY)
    pdf.cell(0, 6, _safe(summary), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "I", 9)
    pdf.cell(0, 5, _safe(lbl["repeat"].format(weeks=weeks)), align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)
    pdf.ln(2)

    # ---------- Tabla de equivalentes por comida ----------
    split = distribute(plan.eq)
    rows = [[lbl["groups"][g], _num(plan.eq[g])] + [_num(split[g][m]) for m in MEALS]
            for g in GROUP_ORDER if g in plan.eq]
    pdf.table(lbl["cols"], rows, (79, 30, 30, 30, 30, 30))

    # ---------- Equivalencias de los alimentos elegidos ----------
    by_code = _foods(plan.region)
    parts = []
    for g in SELECTABLE:
        for c in plan.choices.get(g, []):
            f = by_code.get(c)
            if f:
                name = f.es if lang != "en" else f.en
                parts.append(f"{name} {f.grams_per_eq:g} g" if f.grams_per_eq else f"{name} ({lbl['free']})")
    if parts:
        pdf.ln(1)
        pdf.set_font("Helvetica", "I", 8.5)
        pdf.multi_cell(0, 4.5, _safe(f"{lbl['equiv']}: " + "  ·  ".join(parts)), new_x="LMARGIN", new_y="NEXT")

    # ---------- Ejemplo de menú ----------
    pdf.section(lbl["menu"])
    for meal, items in menu_example(plan, lang).items():
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(28, 5.5, _safe(lbl["meals"][meal] + ":"))
        pdf.set_font("Helvetica", "", 9)
        pdf.multi_cell(0, 5.5, _safe(" + ".join(items)), new_x="LMARGIN", new_y="NEXT")

    # ---------- Página 2: lista de compras ----------
    pdf.add_page()
    pdf.section(lbl["shop"])
    shop = shopping_list(plan, lang)
    pdf.table(lbl["shop_cols"],
              [[r.name, r.portion, _num(r.per_week) or "-", r.total, r.note] for r in shop],
              (68, 26, 34, 34, 87), left_cols=(0, 4))
    pdf.set_font("Helvetica", "I", 8)
    pdf.set_text_color(*GRAY)
    pdf.cell(0, 5, _safe(lbl["shop_note"]), new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(0, 0, 0)

    treats = [by_code[c] for c in plan.choices.get("flex", []) if c in by_code]
    if treats:
        pdf.section(lbl["flex"])
        pdf.set_font("Helvetica", "", 9)
        for tr in treats:
            freq = _treat_frequency(tr, plan.flex_weekly_kcal, len(treats), lang != "en")
            pdf.cell(0, 5, _safe(f"- {tr.es if lang != 'en' else tr.en}: {freq}"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "I", 8.5)
        pdf.cell(0, 5, _safe(lbl["flex_note"]), new_x="LMARGIN", new_y="NEXT")

    pdf.section(lbl["recs"])
    pdf.set_font("Helvetica", "", 9)
    for rec in lbl["rec_list"]:
        pdf.multi_cell(0, 5, _safe(f"- {rec}"), new_x="LMARGIN", new_y="NEXT")

    return bytes(pdf.output())


def guide_filename(alias: str | None) -> str:
    clean = "".join(ch for ch in (alias or "guia") if ch.isalnum())[:20] or "guia"
    return f"Guia_Nutri-IA_{clean}.pdf"


def guide_out(plan: Plan, lang: str, alias: str | None, weeks: int, issued: date | None = None):
    """Mensaje de WhatsApp con la guía en PDF; si el PDF falla, la guía va como texto."""
    from messages import t
    from nutrition import render
    from whatsapp import document

    fallback = render(plan, lang, alias)
    try:
        pdf = build_guide_pdf(plan, lang, alias, weeks, issued)
    except Exception:
        import logging
        logging.getLogger("nutri.pdf").exception("No se pudo generar el PDF")
        from whatsapp import text
        return text(fallback)
    return document(pdf, guide_filename(alias), t("guide_caption", lang), fallback)
