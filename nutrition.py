"""
nutrition.py — Motor de cálculo nutricional (reglas matemáticas, sin IA).

1. Gasto basal: Mifflin-St Jeor
     Hombre: 10·peso(kg) + 6.25·estatura(cm) − 5·edad + 5
     Mujer:  10·peso(kg) + 6.25·estatura(cm) − 5·edad − 161
2. Gasto total = basal × factor de actividad.
3. Ajuste por meta: bajar −20 % (máx. −500 kcal) · subir +10 % (máx. +300 kcal).
4. Piso calórico de seguridad por sexo (variables MIN_DAILY_KCAL_*).
5. Distribución 50 % HCO / 20 % proteína / 30 % lípidos, convertida a
   equivalentes del SMAE (Sistema Mexicano de Alimentos Equivalentes) y luego
   a gramos de cada alimento elegido.

Los gramos por equivalente son aproximaciones del SMAE (peso cocido salvo
indicación). Revísalos con un nutriólogo antes de producción.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from catalog import DEFAULT_REGION, Food, by_code as catalog_by_code

ACTIVITY_FACTORS = {
    # Rangos semanales definidos en messages.py → ask_activity
    "sedentary": 1.2,    # < 60 min de ejercicio a la semana
    "light": 1.375,      # 1 a 3 h
    "moderate": 1.55,    # 3 a 5 h
    "intense": 1.725,    # > 6 h de entrenamiento pesado
}
SPLIT_CHO, SPLIT_PRO, SPLIT_FAT = 0.50, 0.20, 0.30
FLEX_SHARE = 0.10  # 10 % de la energía semanal reservada a gustos flexibles

# Composición por equivalente SMAE: (kcal, HCO g, proteína g, lípidos g)
EQ = {
    "veg": (25, 4, 2, 0),
    "fruit": (60, 15, 0, 0),
    "legume": (120, 20, 8, 1),
    "carb": (70, 15, 2, 0),       # Cereales y tubérculos sin grasa
    "protein": (55, 0, 7, 3),     # Alimentos de origen animal, bajo aporte de grasa
    "fat": (45, 0, 0, 5),         # Aceites y grasas sin proteína
    "dairy": (95, 12, 9, 2),      # Leche descremada / yogur natural
}


Treat = Food   # Los gustos flexibles son alimentos del grupo "flex" del catálogo


def _foods(region: str) -> dict[str, Food]:
    return catalog_by_code(region or DEFAULT_REGION)


def bmi(weight_kg: float, height_cm: float) -> float:
    return weight_kg / (height_cm / 100) ** 2


def bmr_mifflin(sex: str, weight_kg: float, height_cm: float, age: int) -> float:
    base = 10 * weight_kg + 6.25 * height_cm - 5 * age
    return base + 5 if sex == "male" else base - 161


def _up(x: float, minimum: int) -> int:
    """Porciones enteras, redondeadas hacia arriba (decisión V.2.2)."""
    return max(minimum, math.ceil(round(x, 6)))


def _g5(x: float) -> int:
    """Redondea gramos al múltiplo de 5 más cercano."""
    return int(5 * round(x / 5))


@dataclass
class Plan:
    bmr: int
    tee: int
    kcal: int
    floor_applied: bool
    bmi: float
    whtr: float | None          # Índice cintura/estatura
    goal: str
    eq: dict[str, float]        # Equivalentes diarios por grupo
    choices: dict[str, list[str]]
    flex_weekly_kcal: int
    start_weight: float | None = None   # Peso al generar la guía (base del seguimiento)
    region: str = DEFAULT_REGION         # Catálogo usado (MX o USA_CAN)


def calculate(
    *, sex: str, age: int, weight_kg: float, height_cm: float, waist_cm: float | None,
    activity: str, goal: str, choices: dict[str, list[str]], kcal_floor: int,
) -> Plan:
    bmr = bmr_mifflin(sex, weight_kg, height_cm, age)
    tee = bmr * ACTIVITY_FACTORS[activity]

    if goal == "lose":
        kcal = tee - min(tee * 0.20, 500)
    elif goal == "gain":
        kcal = tee + min(tee * 0.10, 300)
    else:
        kcal = tee

    floor_applied = kcal < kcal_floor
    kcal = max(kcal, kcal_floor)

    region = choices.get("_region") or DEFAULT_REGION

    # Grupos fijos (Plato del Bien Comer): verduras, fruta, leguminosas y lácteos
    eq = {"veg": 4, "fruit": 2 if kcal < 1800 else 3, "legume": 1,
          "dairy": 1 if kcal < 1800 else 2}

    # Cereales cubren el HCO restante
    cho_left = kcal * SPLIT_CHO / 4 - sum(eq[g] * EQ[g][1] for g in ("veg", "fruit", "legume", "dairy"))
    eq["carb"] = _up(cho_left / EQ["carb"][1], 3)

    # Origen animal cubre la proteína restante
    pro_left = kcal * SPLIT_PRO / 4 - sum(eq[g] * EQ[g][2] for g in ("veg", "legume", "carb", "dairy"))
    eq["protein"] = _up(pro_left / EQ["protein"][2], 3)

    # Grasas cubren los lípidos restantes
    fat_left = kcal * SPLIT_FAT / 9 - sum(eq[g] * EQ[g][3] for g in ("protein", "legume", "dairy"))
    eq["fat"] = _up(fat_left / EQ["fat"][3], 2)

    return Plan(
        bmr=round(bmr),
        tee=round(tee),
        kcal=int(10 * round(kcal / 10)),
        floor_applied=floor_applied,
        bmi=round(bmi(weight_kg, height_cm), 1),
        whtr=round(waist_cm / height_cm, 2) if waist_cm else None,
        goal=goal,
        eq=eq,
        choices={k: list(v) for k, v in choices.items() if not k.startswith("_")},
        flex_weekly_kcal=round(kcal * 7 * FLEX_SHARE),
        start_weight=weight_kg,
        region=region,
    )


def _treat_frequency(treat: Treat, budget: int, n_treats: int, es: bool) -> str:
    per_week = budget / max(n_treats, 1) / treat.kcal
    if per_week >= 1:
        k = min(math.floor(per_week), 3)
        return f"hasta {k} {'vez' if k == 1 else 'veces'} por semana" if es else f"up to {k}x per week"
    if per_week >= 0.5:
        return "1 vez cada 2 semanas" if es else "once every 2 weeks"
    return "1 vez al mes" if es else "once a month"


def render(plan: Plan, lang: str, alias: str | None) -> str:
    """Texto final de la guía para WhatsApp."""
    es = lang == "es"
    tr = (lambda a, b: a) if es else (lambda a, b: b)
    by_code = _foods(plan.region)
    lines: list[str] = []

    lines.append(tr(f"🥗 *Tu Guía Nutri-IA* — {alias or ''}", f"🥗 *Your Nutri-IA Guide* — {alias or ''}"))
    lines.append(tr(
        f"🔥 Energía diaria: *{plan.kcal} kcal*\n(gasto estimado {plan.tee} kcal · basal {plan.bmr} kcal, Mifflin-St Jeor)",
        f"🔥 Daily energy: *{plan.kcal} kcal*\n(estimated expenditure {plan.tee} kcal · resting {plan.bmr} kcal, Mifflin-St Jeor)",
    ))
    if plan.floor_applied:
        lines.append(tr("🛡️ Ajustada al mínimo de seguridad.", "🛡️ Adjusted to the safety minimum."))
    body = tr(f"📊 IMC: {plan.bmi}", f"📊 BMI: {plan.bmi}")
    if plan.whtr:
        body += tr(f" · Cintura/estatura: {plan.whtr}", f" · Waist-to-height: {plan.whtr}")
        if plan.whtr >= 0.5:
            body += tr(" ⚠️ (≥0.5 se asocia a mayor riesgo cardiometabólico)",
                       " ⚠️ (≥0.5 is linked to higher cardiometabolic risk)")
    lines.append(body)
    lines.append("")
    lines.append(tr("*Porciones diarias* (peso cocido salvo indicación):",
                    "*Daily portions* (cooked weight unless noted):"))

    def food_block(header: str, cat: str) -> None:
        eq = plan.eq[cat]
        lines.append("")
        lines.append(header.format(eq=f"{eq:g}"))
        for code in plan.choices.get(cat, []):
            f = by_code.get(code)
            if not f:
                continue
            name = f.name(lang)
            if f.grams_per_eq is None:
                lines.append(tr(f"• {name}: *libre* 🟢", f"• {name}: *unlimited* 🟢"))
            else:
                measure = f.measure_es if es else f.measure_en
                lines.append(f"• {name}: *{_g5(eq * f.grams_per_eq)} g*" + (f" ({eq:g} × {measure})" if measure else ""))

    food_block(tr("🥩 *Proteína* — {eq} porciones. Son intercambiables: elige una o combínalas proporcionalmente.",
                  "🥩 *Protein* — {eq} portions. Interchangeable: pick one or combine proportionally."), "protein")
    food_block(tr("🌾 *Cereales y tubérculos* — {eq} porciones (intercambiables):",
                  "🌾 *Grains & tubers* — {eq} portions (interchangeable):"), "carb")
    lines.append("")
    lines.append(tr(f"🫘 *Leguminosas* — {plan.eq['legume']:g} porción: frijol, lenteja o garbanzo cocidos, 90 g (½ taza)",
                    f"🫘 *Legumes* — {plan.eq['legume']:g} portion: cooked beans, lentils or chickpeas, 90 g (½ cup)"))
    food_block(tr("🥒 *Verduras* — mínimo {eq} porciones (las libres, ideales para colaciones):",
                  "🥒 *Vegetables* — at least {eq} portions (unlimited ones are great snacks):"), "veg")
    food_block(tr("🍎 *Fruta* — {eq} porciones (intercambiables):",
                  "🍎 *Fruit* — {eq} portions (interchangeable):"), "fruit")
    food_block(tr("🫒 *Grasas* — {eq} porciones (intercambiables):",
                  "🫒 *Fats* — {eq} portions (interchangeable):"), "fat")
    if "dairy" in plan.eq:
        food_block(tr("🥛 *Lácteos* — {eq} porciones (intercambiables):",
                      "🥛 *Dairy* — {eq} portions (interchangeable):"), "dairy")
    lines.append(tr("💧 Agua simple como bebida principal.", "💧 Plain water as your main drink."))

    treats = [by_code[c] for c in plan.choices.get("flex", []) if c in by_code]
    if treats:
        lines.append("")
        lines.append(tr(f"🍔 *Gustos flexibles* (presupuesto semanal ≈ {plan.flex_weekly_kcal} kcal):",
                        f"🍔 *Flexible treats* (weekly budget ≈ {plan.flex_weekly_kcal} kcal):"))
        for treat in treats:
            freq = _treat_frequency(treat, plan.flex_weekly_kcal, len(treats), es)
            lines.append(f"• {treat.name(lang)}: {freq}")
        lines.append(tr("El día que lo comas, omite los cereales y el aceite de esa comida.",
                        "On that day, skip the grains and oil of that meal."))

    lines.append("")
    lines.append(tr("🕒 Reparte en 3 comidas y hasta 2 colaciones de verduras libres.",
                    "🕒 Split into 3 meals and up to 2 snacks of unlimited veggies."))
    lines.append("")
    lines.append(tr(
        "ℹ️ Orientación alimentaria educativa y de hábitos de bienestar, basada en El Plato del Bien Comer "
        "(NOM-043-SSA2-2012), el SMAE y literatura de referencia en nutrición (Krause; Williams). Depende 100 % "
        "de la veracidad de los datos que capturaste. No sustituye la consulta con un profesional de la salud.",
        "ℹ️ Educational food guidance and wellness habits, based on Mexico's Healthy Eating Plate (NOM-043-SSA2-2012), "
        "the Mexican Food Exchange System and reference nutrition literature (Krause; Williams). It depends 100% on "
        "the accuracy of the data you entered. It does not replace a consultation with a health professional.",
    ))
    return "\n".join(lines)


# =====================================================================
# Distribución por tiempo de comida y lista de compras (para el PDF)
# =====================================================================
MEALS = ("breakfast", "snack", "lunch", "dinner")

# Qué parte de los equivalentes diarios de cada grupo va en cada comida
MEAL_SPLIT = {
    "veg":     (0.25, 0.25, 0.25, 0.25),
    "fruit":   (0.50, 0.50, 0.00, 0.00),
    "legume":  (0.00, 0.00, 1.00, 0.00),
    "carb":    (0.30, 0.10, 0.35, 0.25),
    "protein": (0.30, 0.15, 0.35, 0.20),
    "fat":     (0.25, 0.15, 0.35, 0.25),
    "dairy":   (0.50, 0.50, 0.00, 0.00),
}
GROUP_ORDER = ("veg", "fruit", "carb", "legume", "protein", "dairy", "fat")

LEGUME_G_PER_EQ = 90       # g cocidos
LEGUME_PURCHASE = 0.40     # 90 g cocidos ≈ 36 g crudos
SELECTABLE = ("protein", "carb", "veg", "fruit", "fat", "dairy")


def distribute(eq: dict[str, float]) -> dict[str, dict[str, float]]:
    """Reparte las porciones diarias de cada grupo entre las 4 comidas, en
    porciones enteras, cuidando que la suma siga siendo la del día.
    (Guías anteriores a V.2.2 con medias porciones se reparten en medias.)"""
    result = {g: {m: 0 for m in MEALS} for g in GROUP_ORDER}
    for g in GROUP_ORDER:
        value = eq.get(g, 0)
        step = 1 if float(value).is_integer() else 0.5
        units = round(value / step)
        raw = [units * p for p in MEAL_SPLIT[g]]
        base = [math.floor(x) for x in raw]
        # Las porciones que faltan van a las comidas con mayor residuo
        order = sorted(range(4), key=lambda i: raw[i] - base[i], reverse=True)
        for i in order[: units - sum(base)]:
            base[i] += 1
        result[g] = {m: (base[i] * step if step == 0.5 else int(base[i])) for i, m in enumerate(MEALS)}
    return result


def _fmt_weight(grams: float) -> str:
    grams = 10 * round(grams / 10)
    return f"{grams / 1000:.2f} kg".replace(".00 kg", " kg") if grams >= 1000 else f"{int(grams)} g"


@dataclass
class ShopRow:
    group: str
    name: str
    portion: str        # tamaño de 1 porción
    per_week: float     # porciones por semana
    total: str          # cantidad a comprar por semana
    note: str = ""


def shopping_list(plan: Plan, lang: str) -> list[ShopRow]:
    """Cantidades semanales a comprar según las porciones de la guía.
    Los alimentos de un mismo grupo se reparten en partes iguales."""
    es = lang == "es"
    by_code = _foods(plan.region)
    rows: list[ShopRow] = []

    for group in SELECTABLE:
        if group not in plan.eq:
            continue
        weekly_eq = plan.eq[group] * 7
        foods = [by_code[c] for c in plan.choices.get(group, []) if c in by_code]
        measured = [f for f in foods if f.grams_per_eq is not None]
        for f in foods:
            name = f.name(lang)
            if f.grams_per_eq is None:
                rows.append(ShopRow(group, name, "-", 0,
                                    "Al gusto" if es else "As desired",
                                    "Libre" if es else "Unlimited"))
                continue
            per_week = math.ceil(round(weekly_eq / len(measured), 6))   # Enteras, hacia arriba
            grams = per_week * f.grams_per_eq * f.factor
            measure = f.measure_es if es else f.measure_en
            note = f"{per_week} × {measure}" if measure else ""
            if f.factor != 1.0:
                note += " *"   # * = peso de compra aproximado (crudo o con merma)
            rows.append(ShopRow(group, name, f"{f.grams_per_eq:g} g", per_week, _fmt_weight(grams), note))

    leg_wk = plan.eq["legume"] * 7
    rows.append(ShopRow("legume", "Frijol, lenteja o garbanzo" if es else "Beans, lentils or chickpeas",
                        f"{LEGUME_G_PER_EQ} g cocido" if es else f"{LEGUME_G_PER_EQ} g cooked", leg_wk,
                        _fmt_weight(leg_wk * LEGUME_G_PER_EQ * LEGUME_PURCHASE),
                        "peso crudo aprox." if es else "approx. dry weight"))
    return rows


def menu_example(plan: Plan, lang: str) -> dict[str, list[str]]:
    """Ejemplo de menú de un día: combina los alimentos elegidos en cada comida."""
    es = lang == "es"
    by_code = _foods(plan.region)
    split = distribute(plan.eq)
    picks = {g: [by_code[c] for c in plan.choices.get(g, []) if c in by_code] for g in SELECTABLE}
    menu: dict[str, list[str]] = {}
    for i, meal in enumerate(MEALS):
        items: list[str] = []
        for g in ("protein", "carb", "veg", "fruit", "dairy", "fat"):
            eq = split.get(g, {}).get(meal, 0)
            if eq <= 0 or not picks[g]:
                continue
            f = picks[g][i % len(picks[g])]
            name = f.name(lang)
            if f.grams_per_eq is None:
                items.append(f"{name} {'al gusto' if es else 'as desired'}")
            else:
                items.append(f"{_g5(eq * f.grams_per_eq)} g {'de' if es else 'of'} {name.lower()}")
        if split["legume"][meal]:
            items.append(f"{_g5(split['legume'][meal] * LEGUME_G_PER_EQ)} g "
                         + ("de frijol, lenteja o garbanzo" if es else "of beans, lentils or chickpeas"))
        menu[meal] = items
    return menu
