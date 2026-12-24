import json
import re
import urllib.error
import urllib.request
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlparse

from django.conf import settings
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from horreum import __version__
from inventory.models import EXPIRING_SOON_DAYS, Product, StockLot
from inventory.services import annotate_products, format_quantity, parse_positive_decimal
from shopping.models import ShoppingListItem
from shopping.services import add_shopping_item

from .models import HouseholdSettings, SavedRecipe
from .notifications import validate_http_url
from .services import format_localized_quantity, get_household_settings

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_ANTHROPIC_MODEL = "claude-3-5-haiku-latest"
ANTHROPIC_VERSION = "2023-06-01"

VALID_AI_PROVIDERS = {
    HouseholdSettings.AiProvider.DISABLED,
    HouseholdSettings.AiProvider.OPENAI_COMPATIBLE,
    HouseholdSettings.AiProvider.ANTHROPIC,
}

MEAL_TYPES = {
    "any",
    "breakfast",
    "lunch",
    "dinner",
    "snack",
    "dessert",
}

JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)

# Multilingual synonym groups for local pantry matching (EN + DE)
INGREDIENT_SYNONYMS: dict[str, tuple[str, ...]] = {
    "milk": ("milk", "milch", "oat milk", "hafermilch", "soy milk", "sojamilch", "almond milk", "mandelmilch"),
    "eggs": ("egg", "eggs", "ei", "eier"),
    "butter": ("butter",),
    "cheese": ("cheese", "käse", "kaese", "cheddar", "mozzarella", "gouda", "parmesan", "feta", "emmental", "gruyere"),
    "cream": ("cream", "sahne", "schlagsahne", "crème fraîche", "creme fraiche", "schmand"),
    "yogurt": ("yogurt", "yoghurt", "joghurt", "skyr", "quark"),
    "bread": ("bread", "brot", "toast", "baguette", "roll", "brötchen", "broetchen", "ciabatta", "sourdough", "sauerteig"),
    "flour": ("flour", "mehl", "weizenmehl", "dinkelmehl"),
    "oats": ("oat", "oats", "oatmeal", "hafer", "haferflocken", "porridge", "muesli", "müsli"),
    "pasta": ("pasta", "noodle", "noodles", "nudeln", "spaghetti", "penne", "fusilli", "tagliatelle", "macaroni", "rigatoni"),
    "rice": ("rice", "reis", "basmati", "jasmine", "risotto", "arborio"),
    "potato": ("potato", "potatoes", "kartoffel", "kartoffeln", "sweet potato", "süßkartoffel"),
    "tomato": ("tomato", "tomatoes", "tomate", "tomaten", "passata", "marinara", "tomato sauce", "tomatensauce", "tomatenmark"),
    "onion": ("onion", "onions", "zwiebel", "zwiebeln", "shallot", "schalotte", "leek", "lauch", "porree"),
    "garlic": ("garlic", "knoblauch"),
    "carrot": ("carrot", "carrots", "karotte", "karotten", "möhre", "möhren", "moehre"),
    "spinach": ("spinach", "spinat", "kale", "grünkohl", "chard", "mangold"),
    "pepper": ("bell pepper", "paprika", "capsicum"),
    "zucchini": ("zucchini", "courgette"),
    "broccoli": ("broccoli", "brokkoli", "cauliflower", "blumenkohl"),
    "mushroom": ("mushroom", "mushrooms", "pilz", "pilze", "champignon", "champignons"),
    "lemon": ("lemon", "zitrone", "lime", "limette"),
    "apple": ("apple", "apples", "apfel", "äpfel", "aepfel"),
    "banana": ("banana", "bananas", "banane", "bananen"),
    "berry": ("berry", "berries", "beeren", "strawberry", "erdbeere", "blueberry", "heidelbeere", "raspberry", "himbeere"),
    "chicken": ("chicken", "hähnchen", "haehnchen", "huhn", "poultry", "geflügel"),
    "beef": ("beef", "rind", "rindfleisch", "ground beef", "hackfleisch", "mince", "hack"),
    "tofu": ("tofu", "tempeh"),
    "tuna": ("tuna", "thunfisch", "salmon", "lachs", "fish", "fisch"),
    "beans": ("bean", "beans", "bohnen", "kidney", "black beans", "chickpea", "chickpeas", "kichererbsen"),
    "lentils": ("lentil", "lentils", "linse", "linsen"),
    "oil": ("olive oil", "olivenöl", "oil", "öl", "rapsöl", "rapeseed"),
    "broth": ("broth", "stock", "brühe", "bruehe", "gemüsebrühe", "bouillon"),
    "pesto": ("pesto",),
    "coconut_milk": ("coconut milk", "kokosmilch"),
    "curry": ("curry", "curry paste", "currypaste"),
    "soy_sauce": ("soy sauce", "sojasauce", "sojasoße"),
    "honey": ("honey", "honig", "maple syrup", "ahornsirup", "sugar", "zucker"),
    "chocolate": ("chocolate", "schokolade", "cocoa", "kakao"),
    "tortilla": ("tortilla", "wrap", "wraps", "flatbread", "fladenbrot", "pita"),
    "cucumber": ("cucumber", "gurke"),
    "lettuce": ("lettuce", "salad", "salat", "arugula", "rucola"),
    "ham": ("ham", "schinken", "bacon", "speck"),
}

# Bilingual local recipe templates (matched offline with zero external calls)
LOCAL_RECIPES: list[dict] = [
    {
        "id": "pasta_tomato",
        "title_en": "Quick Garlic Tomato Pasta",
        "title_de": "Schnelle Knoblauch-Tomaten-Pasta",
        "desc_en": "Classic pantry pasta tossed in a fragrant tomato, garlic, and olive oil sauce.",
        "desc_de": "Klassische Vorrats-Pasta in einer würzigen Tomaten-Knoblauch-Sauce.",
        "meal_type": "dinner",
        "prep_minutes": 20,
        "dietary": {"vegetarian", "vegan"},
        "core": ["pasta", "tomato"],
        "optional": ["garlic", "onion", "oil", "cheese"],
        "steps_en": [
            "Boil pasta in salted water until al dente; reserve a splash of cooking water.",
            "Sauté chopped onion and garlic in olive oil until fragrant.",
            "Add tomatoes, simmer 8–10 minutes, season well, and toss with the pasta.",
            "Finish with grated cheese if available.",
        ],
        "steps_de": [
            "Pasta in Salzwasser bissfest kochen; etwas Kochwasser auffangen.",
            "Zwiebel und Knoblauch in Olivenöl glasig dünsten.",
            "Tomaten zugeben, 8–10 Minuten köcheln lassen, abschmecken und mit der Pasta mischen.",
            "Nach Belieben mit geriebenem Käse toppen.",
        ],
    },
    {
        "id": "pantry_pesto_pasta",
        "title_en": "Creamy Pesto Pasta",
        "title_de": "Cremige Pesto-Pasta",
        "desc_en": "Fast weeknight noodles coated in pesto with optional greens or tomatoes.",
        "desc_de": "Schnelle Feierabend-Nudeln mit Pesto und optionalem Gemüse.",
        "meal_type": "dinner",
        "prep_minutes": 15,
        "dietary": {"vegetarian"},
        "core": ["pasta", "pesto"],
        "optional": ["spinach", "tomato", "cheese", "cream"],
        "steps_en": [
            "Cook pasta until al dente and reserve 1/4 cup pasta water.",
            "Toss hot pasta with pesto and a splash of pasta water (or cream).",
            "Fold in spinach or halved tomatoes and finish with cheese.",
        ],
        "steps_de": [
            "Nudeln al dente kochen und etwas Nudelwasser zurückbehalten.",
            "Heiße Nudeln mit Pesto und einem Schuss Nudelwasser (oder Sahne) verrühren.",
            "Spinat oder halbierte Tomaten unterheben und mit Käse servieren.",
        ],
    },
    {
        "id": "veggie_omelette",
        "title_en": "Clean-Out-the-Fridge Omelette",
        "title_de": "Reste-Omelett aus dem Kühlschrank",
        "desc_en": "Fluffy eggs folded around cheese and any vegetables that need using up.",
        "desc_de": "Fluffiges Omelett mit Käse und allem Gemüse, das verbraucht werden sollte.",
        "meal_type": "breakfast",
        "prep_minutes": 12,
        "dietary": {"vegetarian"},
        "core": ["eggs"],
        "optional": ["cheese", "milk", "spinach", "tomato", "onion", "mushroom", "pepper", "ham", "butter"],
        "steps_en": [
            "Whisk eggs with a splash of milk, salt, and pepper.",
            "Sauté chopped vegetables or ham in a little butter until tender.",
            "Pour in eggs, cook gently until almost set, scatter cheese, and fold.",
        ],
        "steps_de": [
            "Eier mit einem Schuss Milch, Salz und Pfeffer verquirlen.",
            "Geschnittenes Gemüse oder Schinken in etwas Butter kurz anbraten.",
            "Eiermasse darübergeben, sanft stocken lassen, Käse aufstreuen und zusammenklappen.",
        ],
    },
    {
        "id": "overnight_oats",
        "title_en": "Warm Porridge or Overnight Oats",
        "title_de": "Warmes Porridge oder Overnight Oats",
        "desc_en": "Comforting oat bowl ideal for using up milk, yogurt, and ripe fruit.",
        "desc_de": "Sättigendes Hafer-Frühstück – perfekt für Milch, Joghurt und reifes Obst.",
        "meal_type": "breakfast",
        "prep_minutes": 10,
        "dietary": {"vegetarian"},
        "core": ["oats"],
        "optional": ["milk", "yogurt", "banana", "apple", "berry", "honey"],
        "steps_en": [
            "Combine oats with milk (about 1:2 ratio) and simmer 5 minutes or chill overnight.",
            "Stir in yogurt if you want extra creaminess.",
            "Top with sliced banana, apple, berries, and a drizzle of honey.",
        ],
        "steps_de": [
            "Haferflocken mit Milch (ca. 1:2) 5 Minuten köcheln oder über Nacht kalt stellen.",
            "Für extra Cremigkeit etwas Joghurt unterrühren.",
            "Mit Banane, Apfel, Beeren und etwas Honig garnieren.",
        ],
    },
    {
        "id": "pancakes",
        "title_en": "Fluffy Pantry Pancakes",
        "title_de": "Fluffige Vorrats-Pfannkuchen",
        "desc_en": "Golden skillet pancakes to rescue open milk, eggs, and soft fruit.",
        "desc_de": "Goldbraune Pfannkuchen – ideal um Milch, Eier und reifes Obst aufzubrauchen.",
        "meal_type": "breakfast",
        "prep_minutes": 20,
        "dietary": {"vegetarian"},
        "core": ["flour", "milk", "eggs"],
        "optional": ["butter", "banana", "apple", "berry", "honey", "yogurt"],
        "steps_en": [
            "Whisk flour, eggs, and milk into a smooth batter (let rest 5 minutes).",
            "Melt a little butter in a pan and ladle in batter.",
            "Cook 2–3 minutes per side and serve with fruit or honey.",
        ],
        "steps_de": [
            "Mehl, Eier und Milch zu einem glatten Teig verquirlen (5 Minuten ruhen lassen).",
            "Etwas Butter in einer Pfanne schmelzen und Teig portionsweise einfüllen.",
            "Von beiden Seiten 2–3 Minuten goldbraun backen und mit Obst oder Honig servieren.",
        ],
    },
    {
        "id": "fried_rice",
        "title_en": "Everything-Goes Fried Rice",
        "title_de": "Gemüse-Bratreis",
        "desc_en": "High-heat skillet rice that turns leftover veggies and eggs into dinner fast.",
        "desc_de": "Schneller Bratreis aus der Pfanne – ideal für Gemüse- und Ei-Reste.",
        "meal_type": "dinner",
        "prep_minutes": 20,
        "dietary": {"vegetarian"},
        "core": ["rice"],
        "optional": ["eggs", "carrot", "onion", "garlic", "pepper", "soy_sauce", "chicken", "tofu", "oil"],
        "steps_en": [
            "Cook rice (or use chilled leftover rice).",
            "Stir-fry chopped vegetables and protein in oil until lightly browned.",
            "Add rice, push aside to scramble eggs, then toss everything with soy sauce.",
        ],
        "steps_de": [
            "Reis kochen (oder kalten Reis vom Vortag verwenden).",
            "Geschnittenes Gemüse und Protein in Öl kräftig anbraten.",
            "Reis zugeben, Eier kurz stocken lassen und alles mit Sojasauce abschmecken.",
        ],
    },
    {
        "id": "lentil_soup",
        "title_en": "Hearty Pantry Lentil Soup",
        "title_de": "Herzhafte Linsensuppe",
        "desc_en": "Warming one-pot lentil soup using pantry staples and root vegetables.",
        "desc_de": "Wärmende Eintopf-Linsensuppe aus Vorräten und Wurzelgemüse.",
        "meal_type": "lunch",
        "prep_minutes": 30,
        "dietary": {"vegetarian", "vegan"},
        "core": ["lentils"],
        "optional": ["carrot", "onion", "garlic", "potato", "tomato", "broth", "spinach", "oil"],
        "steps_en": [
            "Sauté diced onion, carrot, and garlic in oil for 5 minutes.",
            "Add rinsed lentils, chopped tomatoes or potatoes, and broth (or water).",
            "Simmer 20–25 minutes until lentils are tender; wilt in spinach at the end.",
        ],
        "steps_de": [
            "Zwiebel, Karotte und Knoblauch in Öl 5 Minuten anschwitzen.",
            "Gewaschene Linsen, Tomaten oder Kartoffeln und Brühe (oder Wasser) zugeben.",
            "20–25 Minuten weich köcheln und zum Schluss optional Spinat unterheben.",
        ],
    },
    {
        "id": "bean_tomato_stew",
        "title_en": "Spiced Bean & Tomato Skillet",
        "title_de": "Würzige Bohnen-Tomaten-Pfanne",
        "desc_en": "Fast high-protein pantry stew great with bread or rice.",
        "desc_de": "Schnelles, proteinreiches Pfannengericht – super zu Brot oder Reis.",
        "meal_type": "dinner",
        "prep_minutes": 20,
        "dietary": {"vegetarian", "vegan"},
        "core": ["beans", "tomato"],
        "optional": ["onion", "garlic", "pepper", "spinach", "bread", "rice", "cheese"],
        "steps_en": [
            "Soften onion, garlic, and bell pepper in a skillet with a little oil.",
            "Stir in drained beans and tomatoes; simmer 10 minutes until thickened.",
            "Fold in spinach and serve warm with crusty bread or rice.",
        ],
        "steps_de": [
            "Zwiebel, Knoblauch und Paprika in etwas Öl weich braten.",
            "Abgetropfte Bohnen und Tomaten zugeben; 10 Minuten sämig einköcheln.",
            "Optional Spinat unterheben und warm mit Brot oder Reis servieren.",
        ],
    },
    {
        "id": "coconut_curry",
        "title_en": "Pantry Coconut Curry",
        "title_de": "Schnelles Kokos-Curry",
        "desc_en": "Comforting coconut milk curry with whatever vegetables or protein are on hand.",
        "desc_de": "Cremiges Kokosmilch-Curry mit vorhandenem Gemüse oder Protein.",
        "meal_type": "dinner",
        "prep_minutes": 25,
        "dietary": {"vegetarian", "vegan"},
        "core": ["coconut_milk"],
        "optional": ["curry", "rice", "onion", "garlic", "carrot", "spinach", "pepper", "chicken", "tofu", "beans", "lentils"],
        "steps_en": [
            "Sauté onion, garlic, and chopped vegetables or protein in oil.",
            "Stir in curry paste or powder for 1 minute, then pour in coconut milk.",
            "Simmer 12–15 minutes until tender and serve over rice.",
        ],
        "steps_de": [
            "Zwiebel, Knoblauch und Gemüse oder Protein in Öl anbraten.",
            "Currypaste oder -pulver kurz mitrösten und mit Kokosmilch ablöschen.",
            "12–15 Minuten sanft köcheln lassen und mit Reis servieren.",
        ],
    },
    {
        "id": "potato_hash",
        "title_en": "Crispy Potato & Veggie Hash",
        "title_de": "Knusprige Kartoffelpfanne",
        "desc_en": "Skillet potatoes seared golden with onions, veggies, and an optional egg on top.",
        "desc_de": "Goldbraune Bratkartoffeln mit Zwiebeln, Gemüse und optionalem Spiegelei.",
        "meal_type": "lunch",
        "prep_minutes": 25,
        "dietary": {"vegetarian"},
        "core": ["potato"],
        "optional": ["onion", "eggs", "pepper", "mushroom", "ham", "cheese", "oil", "spinach"],
        "steps_en": [
            "Dice potatoes into small cubes so they cook evenly.",
            "Pan-fry in oil until golden and crisp, then add onions and remaining veggies.",
            "Season generously and top with a fried egg or melted cheese.",
        ],
        "steps_de": [
            "Kartoffeln klein würfeln, damit sie schnell gar werden.",
            "In Öl knusprig braten, dann Zwiebeln und übriges Gemüse zugeben.",
            "Kräftig würzen und mit Spiegelei oder Käse toppen.",
        ],
    },
    {
        "id": "grilled_cheese_toast",
        "title_en": "Loaded Pantry Grilled Cheese / Toastie",
        "title_de": "Überbackene Käse-Brote / Toastie",
        "desc_en": "Golden toasted bread filled with melting cheese and savory fridge extras.",
        "desc_de": "Knusprig getoastetes Brot mit geschmolzenem Käse und Kühlschrank-Extras.",
        "meal_type": "lunch",
        "prep_minutes": 10,
        "dietary": {"vegetarian"},
        "core": ["bread", "cheese"],
        "optional": ["butter", "tomato", "onion", "ham", "spinach"],
        "steps_en": [
            "Layer cheese (plus sliced tomato, spinach, or ham) between bread slices.",
            "Lightly butter the outsides and toast in a skillet on medium-low heat.",
            "Flip once golden and cook until the cheese melts through.",
        ],
        "steps_de": [
            "Käse (sowie optional Tomate, Spinat oder Schinken) zwischen Brotscheiben legen.",
            "Außen leicht buttern und in der Pfanne bei mittlerer Hitze anrösten.",
            "Wenden, sobald goldbraun, bis der Käse vollständig geschmolzen ist.",
        ],
    },
    {
        "id": "shakshuka",
        "title_en": "Quick Tomato Egg Shakshuka",
        "title_de": "Schnelle Tomaten-Ei-Shakshuka",
        "desc_en": "Eggs poached gently right inside a spiced tomato-pepper skillet.",
        "desc_de": "Eier sanft pochiert in einer würzigen Tomaten-Paprika-Pfanne.",
        "meal_type": "breakfast",
        "prep_minutes": 20,
        "dietary": {"vegetarian"},
        "core": ["eggs", "tomato"],
        "optional": ["onion", "garlic", "pepper", "bread", "cheese", "spinach"],
        "steps_en": [
            "Cook diced onion, pepper, and garlic in oil until soft.",
            "Add tomatoes and simmer 8 minutes until thick; season well.",
            "Make small wells, crack in eggs, cover, and cook until whites set. Serve with bread.",
        ],
        "steps_de": [
            "Zwiebel, Paprika und Knoblauch in Öl weich dünsten.",
            "Tomaten zugeben und 8 Minuten einköcheln; gut abschmecken.",
            "Mulden drücken, Eier hineingeben, abdecken und stocken lassen. Mit Brot servieren.",
        ],
    },
    {
        "id": "tuna_pasta",
        "title_en": "Pantry Tuna & Lemon Pasta",
        "title_de": "Schnelle Thunfisch-Zitronen-Pasta",
        "desc_en": "Zero-fuss shelf-stable dinner combining tuna, pasta, garlic, and lemon.",
        "desc_de": "Unkompliziertes Vorratsgericht aus Pasta, Thunfisch, Knoblauch und Zitrone.",
        "meal_type": "dinner",
        "prep_minutes": 15,
        "dietary": set(),
        "core": ["pasta", "tuna"],
        "optional": ["lemon", "garlic", "tomato", "oil", "onion", "spinach"],
        "steps_en": [
            "Boil pasta until al dente.",
            "Warm olive oil with sliced garlic and optional tomatoes; flake in drained tuna.",
            "Toss with pasta, a splash of pasta water, and fresh lemon juice.",
        ],
        "steps_de": [
            "Pasta bissfest kochen.",
            "Olivenöl mit Knoblauch und optional Tomaten erhitzen; Thunfisch unterheben.",
            "Mit Pasta, etwas Kochwasser und frischem Zitronensaft vermengen.",
        ],
    },
    {
        "id": "chicken_veggie_pan",
        "title_en": "One-Pan Chicken & Vegetables",
        "title_de": "Einfache Hähnchen-Gemüse-Pfanne",
        "desc_en": "Seared chicken tossed with tender vegetables, great over rice or potatoes.",
        "desc_de": "Gebratenes Hähnchen mit buntem Gemüse – passt zu Reis oder Kartoffeln.",
        "meal_type": "dinner",
        "prep_minutes": 25,
        "dietary": set(),
        "core": ["chicken"],
        "optional": ["pepper", "zucchini", "broccoli", "carrot", "onion", "garlic", "rice", "potato", "cream", "lemon"],
        "steps_en": [
            "Cut chicken into bite-sized pieces, season, and sear in oil until browned.",
            "Add chopped vegetables and sauté 6–8 minutes until tender-crisp.",
            "Deglaze with a splash of broth, cream, or lemon juice; serve with rice or potatoes.",
        ],
        "steps_de": [
            "Hähnchen würfeln, würzen und in Öl goldbraun anbraten.",
            "Geschnittenes Gemüse zugeben und 6–8 Minuten bissfest braten.",
            "Mit Brühe, Sahne oder Zitronensaft ablöschen und mit Reis oder Kartoffeln servieren.",
        ],
    },
    {
        "id": "fresh_salad_bowl",
        "title_en": "Crisp Rescue Salad Bowl",
        "title_de": "Frische Reste-Salat-Bowl",
        "desc_en": "Fresh crunch using greens, cucumber, tomatoes, and whatever protein is left.",
        "desc_de": "Knackiger Salat mit Gurke, Tomaten und vorhandenem Protein.",
        "meal_type": "lunch",
        "prep_minutes": 10,
        "dietary": {"vegetarian"},
        "core": ["cucumber", "tomato"],
        "optional": ["lettuce", "cheese", "eggs", "tuna", "chicken", "beans", "lemon", "oil", "bread"],
        "steps_en": [
            "Chop cucumber, tomatoes, and any greens into a large bowl.",
            "Add protein (beans, cheese, boiled egg, or tuna).",
            "Whisk olive oil, lemon juice, salt, and pepper; toss right before serving.",
        ],
        "steps_de": [
            "Gurke, Tomaten und Salat klein schneiden und in eine Schüssel geben.",
            "Nach Wunsch Bohnen, Käse, gekochtes Ei oder Thunfisch ergänzen.",
            "Aus Olivenöl, Zitronensaft, Salz und Pfeffer ein Dressing rühren und untermischen.",
        ],
    },
    {
        "id": "pantry_wraps",
        "title_en": "Quick Loaded Wraps",
        "title_de": "Schnelle gefüllte Wraps",
        "desc_en": "Warm wraps stuffed with beans or protein, crisp veggies, and yogurt sauce.",
        "desc_de": "Warme Wraps mit Bohnen oder Protein, frischem Gemüse und Joghurt-Dip.",
        "meal_type": "lunch",
        "prep_minutes": 15,
        "dietary": {"vegetarian"},
        "core": ["tortilla"],
        "optional": ["beans", "chicken", "tofu", "cheese", "lettuce", "tomato", "cucumber", "pepper", "yogurt", "onion"],
        "steps_en": [
            "Warm tortillas briefly in a dry pan.",
            "Spread yogurt or cheese and pile in sautéed protein/beans and fresh veggies.",
            "Fold tightly, slice in half, and serve immediately.",
        ],
        "steps_de": [
            "Wraps kurz in einer trockenen Pfanne erwärmen.",
            "Mit Joghurt oder Käse bestreichen und mit Protein/Bohnen und Gemüse füllen.",
            "Fest aufrollen, halbieren und direkt genießen.",
        ],
    },
    {
        "id": "yogurt_fruit_parfait",
        "title_en": "Yogurt & Fruit Snack Bowl",
        "title_de": "Joghurt-Obst-Bowl",
        "desc_en": "Zero-cook snack to rescue open yogurt, berries, bananas, or apples.",
        "desc_de": "Schneller Snack ohne Kochen – ideal für Joghurt und reifes Obst.",
        "meal_type": "snack",
        "prep_minutes": 5,
        "dietary": {"vegetarian"},
        "core": ["yogurt"],
        "optional": ["banana", "apple", "berry", "oats", "honey", "chocolate"],
        "steps_en": [
            "Spoon yogurt into a bowl.",
            "Top with sliced fruit, oats for crunch, and a drizzle of honey.",
        ],
        "steps_de": [
            "Joghurt in eine Schale geben.",
            "Mit geschnittenem Obst, Haferflocken und etwas Honig toppen.",
        ],
    },
    {
        "id": "banana_oat_bites",
        "title_en": "Baked Banana Oat Dessert",
        "title_de": "Gebackenes Bananen-Hafer-Dessert",
        "desc_en": "Simple sweet treat using ripe bananas, oats, and optional chocolate.",
        "desc_de": "Einfaches Dessert aus reifen Bananen, Haferflocken und optional Schokolade.",
        "meal_type": "dessert",
        "prep_minutes": 20,
        "dietary": {"vegetarian", "vegan"},
        "core": ["banana", "oats"],
        "optional": ["chocolate", "honey", "milk", "apple"],
        "steps_en": [
            "Mash ripe bananas and stir in oats (plus a splash of milk if dry).",
            "Fold in chopped chocolate or apple cubes.",
            "Spoon onto a tray and bake 15 minutes at 180°C (350°F).",
        ],
        "steps_de": [
            "Reife Bananen zerdrücken und mit Haferflocken verrühren (ggf. etwas Milch).",
            "Gehackte Schokolade oder Apfelwürfel unterheben.",
            "Portionsweise aufs Blech setzen und bei 180 °C etwa 15 Minuten backen.",
        ],
    },
]


def _default_base_url_for_provider(provider: str) -> str:
    if provider == HouseholdSettings.AiProvider.ANTHROPIC:
        return DEFAULT_ANTHROPIC_BASE_URL
    if provider == HouseholdSettings.AiProvider.OPENAI_COMPATIBLE:
        return DEFAULT_OPENAI_BASE_URL
    return ""


def _default_model_for_provider(provider: str) -> str:
    if provider == HouseholdSettings.AiProvider.ANTHROPIC:
        return DEFAULT_ANTHROPIC_MODEL
    if provider == HouseholdSettings.AiProvider.OPENAI_COMPATIBLE:
        return DEFAULT_OPENAI_MODEL
    return ""


def _is_local_host(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    if not host:
        return False
    if host in ("localhost", "127.0.0.1", "::1", "ollama", "host.docker.internal"):
        return True
    if host.endswith(".local") or host.endswith(".lan") or host.endswith(".internal"):
        return True
    if re.match(r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[0-1])\.)", host):
        return True
    # Single-label Docker service hostname (e.g. "http://llm:11434/v1")
    if "." not in host:
        return True
    return False


def get_effective_ai_config(cfg: HouseholdSettings | None = None) -> dict:
    """Resolve AI provider settings from HouseholdSettings with env-var fallbacks."""
    if cfg is None:
        cfg = get_household_settings()

    db_provider = (cfg.ai_provider or "").strip().lower()
    env_provider = (getattr(settings, "HORREUM_AI_PROVIDER", "") or "").strip().lower()

    if db_provider and db_provider != HouseholdSettings.AiProvider.DISABLED and db_provider in VALID_AI_PROVIDERS:
        provider = db_provider
        source = "settings"
    elif env_provider and env_provider != HouseholdSettings.AiProvider.DISABLED and env_provider in VALID_AI_PROVIDERS:
        provider = env_provider
        source = "env"
    else:
        provider = HouseholdSettings.AiProvider.DISABLED
        source = "none"

    base_url = (
        (cfg.ai_base_url or "").strip().rstrip("/")
        or (getattr(settings, "HORREUM_AI_BASE_URL", "") or "").strip().rstrip("/")
        or _default_base_url_for_provider(provider)
    )
    api_key = (
        (cfg.ai_api_key or "").strip()
        or (getattr(settings, "HORREUM_AI_API_KEY", "") or "").strip()
    )
    model = (
        (cfg.ai_model or "").strip()
        or (getattr(settings, "HORREUM_AI_MODEL", "") or "").strip()
        or _default_model_for_provider(provider)
    )
    dietary_notes = (cfg.ai_dietary_notes or "").strip()

    is_configured = False
    if provider == HouseholdSettings.AiProvider.OPENAI_COMPATIBLE and base_url:
        is_configured = bool(api_key) or _is_local_host(base_url)
    elif provider == HouseholdSettings.AiProvider.ANTHROPIC and base_url:
        is_configured = bool(api_key)

    return {
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "dietary_notes": dietary_notes,
        "source": source,
        "is_configured": is_configured,
    }


def update_ai_settings(cleaned_data: dict) -> HouseholdSettings:
    """Validate and persist AI meal suggestion settings."""
    cfg = get_household_settings()

    provider = (cleaned_data.get("ai_provider") or HouseholdSettings.AiProvider.DISABLED).strip().lower()
    if provider not in VALID_AI_PROVIDERS:
        raise ValueError(_("Select a valid AI provider."))

    base_url = (cleaned_data.get("ai_base_url") or "").strip().rstrip("/")
    if base_url:
        base_url = validate_http_url(base_url).rstrip("/")

    api_key = cfg.ai_api_key
    if cleaned_data.get("clear_ai_api_key"):
        api_key = ""
    elif (cleaned_data.get("ai_api_key") or "").strip():
        api_key = cleaned_data["ai_api_key"].strip()

    model = (cleaned_data.get("ai_model") or "").strip()[:120]
    dietary_notes = (cleaned_data.get("ai_dietary_notes") or "").strip()[:300]

    effective_base_url = base_url or _default_base_url_for_provider(provider)
    effective_key = api_key or (getattr(settings, "HORREUM_AI_API_KEY", "") or "").strip()
    if provider == HouseholdSettings.AiProvider.ANTHROPIC and not effective_key:
        raise ValueError(_("Enter an API key for Anthropic Claude."))
    if (
        provider == HouseholdSettings.AiProvider.OPENAI_COMPATIBLE
        and effective_base_url
        and not _is_local_host(effective_base_url)
        and not effective_key
    ):
        raise ValueError(_("Enter an API key for non-local OpenAI-compatible endpoints."))

    cfg.ai_provider = provider
    cfg.ai_base_url = base_url
    cfg.ai_api_key = api_key
    cfg.ai_model = model
    cfg.ai_dietary_notes = dietary_notes
    cfg.save(
        update_fields=[
            "ai_provider",
            "ai_base_url",
            "ai_api_key",
            "ai_model",
            "ai_dietary_notes",
            "updated_at",
        ]
    )
    return cfg


def build_pantry_context(
    *,
    expiring_days: int = EXPIRING_SOON_DAYS,
    include_expired: bool = False,
    max_items: int = 80,
) -> dict:
    """Aggregate current stock into a structured pantry summary & copyable AI prompt."""
    today = timezone.localdate()
    exp_days = max(0, min(int(expiring_days), 90))
    soon_limit = today + timedelta(days=exp_days)

    grouped: dict[int, dict] = {}
    lots = (
        StockLot.objects.filter(quantity__gt=0)
        .select_related("product", "product__category", "variation", "location")
        .order_by("product__name", "expires_at")
    )
    for lot in lots:
        prod = lot.product
        entry = grouped.setdefault(
            prod.pk,
            {
                "product_id": prod.pk,
                "name": prod.name,
                "category": prod.category.name if prod.category_id else "",
                "quantity": Decimal("0.00"),
                "unit": prod.unit,
                "unit_display": prod.get_unit_display(),
                "variations": set(),
                "locations": set(),
                "earliest_expiry": None,
                "days_until_expiry": None,
                "has_expired": False,
                "has_expiring": False,
            },
        )
        entry["quantity"] += lot.quantity
        if lot.variation_id:
            entry["variations"].add(lot.variation.name)
        if lot.location_id:
            entry["locations"].add(lot.location.name)
        if lot.expires_at is not None:
            if entry["earliest_expiry"] is None or lot.expires_at < entry["earliest_expiry"]:
                entry["earliest_expiry"] = lot.expires_at
                entry["days_until_expiry"] = (lot.expires_at - today).days
            if lot.expires_at < today:
                entry["has_expired"] = True
            elif lot.expires_at <= soon_limit:
                entry["has_expiring"] = True

    serialized: list[dict] = []
    expiring_items: list[dict] = []
    expired_items: list[dict] = []

    for entry in grouped.values():
        item = {
            "product_id": entry["product_id"],
            "name": entry["name"],
            "category": entry["category"],
            "quantity": format_quantity(entry["quantity"]),
            "quantity_display": format_localized_quantity(entry["quantity"]),
            "unit": entry["unit"],
            "unit_display": entry["unit_display"],
            "variations": sorted(entry["variations"]),
            "locations": sorted(entry["locations"]),
            "earliest_expiry": entry["earliest_expiry"].isoformat() if entry["earliest_expiry"] else None,
            "days_until_expiry": entry["days_until_expiry"],
        }
        if entry["has_expired"]:
            expired_items.append(item)
            if include_expired:
                serialized.append(item)
        elif entry["has_expiring"]:
            expiring_items.append(item)
            serialized.append(item)
        else:
            serialized.append(item)

    expiring_items.sort(key=lambda x: (x["days_until_expiry"] if x["days_until_expiry"] is not None else 9999, x["name"].lower()))
    expired_items.sort(key=lambda x: (x["days_until_expiry"] if x["days_until_expiry"] is not None else -9999, x["name"].lower()))
    serialized.sort(
        key=lambda x: (
            0 if (x["days_until_expiry"] is not None and 0 <= x["days_until_expiry"] <= exp_days) else 1,
            x["days_until_expiry"] if (x["days_until_expiry"] is not None and x["days_until_expiry"] >= 0) else 9999,
            x["name"].lower(),
        )
    )
    available_items = serialized[:max_items]

    low_stock_items: list[dict] = []
    for prod in annotate_products(Product.objects.all()).order_by("name"):
        if prod.min_quantity > 0 and prod.total_quantity < prod.min_quantity:
            low_stock_items.append(
                {
                    "product_id": prod.pk,
                    "name": prod.name,
                    "current_quantity": format_quantity(prod.total_quantity),
                    "min_quantity": format_quantity(prod.min_quantity),
                    "unit": prod.unit,
                }
            )

    cfg = get_household_settings()
    prompt_text = _build_external_prompt_text(
        expiring_items=expiring_items,
        available_items=available_items,
        dietary_notes=(cfg.ai_dietary_notes or "").strip(),
    )

    return {
        "generated_at": timezone.now().isoformat(),
        "expiring_days": exp_days,
        "total_products_in_stock": len(grouped),
        "expiring_items": expiring_items,
        "expired_items": expired_items,
        "available_items": available_items,
        "low_stock_items": low_stock_items[:30],
        "prompt_text": prompt_text,
    }


def _format_prompt_item_line(item: dict, *, show_expiry: bool = False) -> str:
    extra = f" ({', '.join(item['variations'])})" if item.get("variations") else ""
    line = f"- {item['name']}{extra}: {item['quantity_display']} {item['unit_display']}"
    if show_expiry and item.get("days_until_expiry") is not None:
        days = item["days_until_expiry"]
        if days == 0:
            line += f" [{_('expires today')}]"
        else:
            line += f" [{_('in %(days)d days') % {'days': days}}]"
    return line


def _build_external_prompt_text(
    *,
    expiring_items: list[dict],
    available_items: list[dict],
    dietary_notes: str = "",
) -> str:
    lines: list[str] = [
        _("Suggest 3 practical recipes I can cook with my current Horreum home inventory."),
    ]
    if dietary_notes:
        lines.append(_("Dietary notes: %(notes)s") % {"notes": dietary_notes})
    if expiring_items:
        lines.append("")
        lines.append(_("Prioritize these soon-to-expire ingredients:"))
        for item in expiring_items[:20]:
            lines.append(_format_prompt_item_line(item, show_expiry=True))
    non_expiring = [i for i in available_items if i not in expiring_items]
    if non_expiring:
        lines.append("")
        lines.append(_("Other available stock:"))
        for item in non_expiring[:40]:
            lines.append(_format_prompt_item_line(item, show_expiry=False))
    lines.append("")
    lines.append(_("For each recipe list prep time, ingredients I already have, any missing ingredients to buy, and short steps."))
    return "\n".join(lines)


def _match_pantry_concepts(items: list[dict]) -> tuple[dict[str, list[dict]], set[str]]:
    """Map pantry items onto canonical ingredient concepts via EN/DE synonyms."""
    concept_items: dict[str, list[dict]] = {}
    matched_names: set[str] = set()

    for item in items:
        haystack = " ".join(
            [item["name"], *item.get("variations", [])]
        ).lower()
        for concept, keywords in INGREDIENT_SYNONYMS.items():
            for kw in keywords:
                if kw in haystack:
                    concept_items.setdefault(concept, []).append(item)
                    matched_names.add(item["name"])
                    break
    return concept_items, matched_names


def _concept_display_name(concept: str, lang: str) -> str:
    labels_en = {
        "milk": "Milk", "eggs": "Eggs", "butter": "Butter", "cheese": "Cheese",
        "cream": "Cream", "yogurt": "Yogurt", "bread": "Bread", "flour": "Flour",
        "oats": "Oats", "pasta": "Pasta", "rice": "Rice", "potato": "Potatoes",
        "tomato": "Tomatoes", "onion": "Onion", "garlic": "Garlic", "carrot": "Carrots",
        "spinach": "Spinach", "pepper": "Bell pepper", "zucchini": "Zucchini",
        "broccoli": "Broccoli", "mushroom": "Mushrooms", "lemon": "Lemon",
        "apple": "Apples", "banana": "Bananas", "berry": "Berries", "chicken": "Chicken",
        "beef": "Beef", "tofu": "Tofu", "tuna": "Tuna", "beans": "Beans",
        "lentils": "Lentils", "oil": "Olive oil", "broth": "Broth", "pesto": "Pesto",
        "coconut_milk": "Coconut milk", "curry": "Curry paste", "soy_sauce": "Soy sauce",
        "honey": "Honey", "chocolate": "Chocolate", "tortilla": "Tortilla wraps",
        "cucumber": "Cucumber", "lettuce": "Lettuce", "ham": "Ham",
    }
    labels_de = {
        "milk": "Milch", "eggs": "Eier", "butter": "Butter", "cheese": "Käse",
        "cream": "Sahne", "yogurt": "Joghurt", "bread": "Brot", "flour": "Mehl",
        "oats": "Haferflocken", "pasta": "Pasta", "rice": "Reis", "potato": "Kartoffeln",
        "tomato": "Tomaten", "onion": "Zwiebel", "garlic": "Knoblauch", "carrot": "Karotten",
        "spinach": "Spinat", "pepper": "Paprika", "zucchini": "Zucchini",
        "broccoli": "Brokkoli", "mushroom": "Pilze", "lemon": "Zitrone",
        "apple": "Äpfel", "banana": "Bananen", "berry": "Beeren", "chicken": "Hähnchen",
        "beef": "Rindfleisch", "tofu": "Tofu", "tuna": "Thunfisch", "beans": "Bohnen",
        "lentils": "Linsen", "oil": "Olivenöl", "broth": "Brühe", "pesto": "Pesto",
        "coconut_milk": "Kokosmilch", "curry": "Currypaste", "soy_sauce": "Sojasauce",
        "honey": "Honig", "chocolate": "Schokolade", "tortilla": "Wraps",
        "cucumber": "Gurke", "lettuce": "Salat", "ham": "Schinken",
    }
    table = labels_de if lang.startswith("de") else labels_en
    return table.get(concept, concept.replace("_", " ").title())


def _suggest_meals_local(
    *,
    pantry: dict,
    meal_type: str = "any",
    max_prep_minutes: int | None = None,
    servings: int = 2,
    dietary_preferences: str = "",
    focus_expiring: bool = True,
    include_missing_ingredients: bool = True,
    count: int = 3,
    lang: str = "en",
) -> list[dict]:
    is_de = lang.startswith("de")
    available = pantry["available_items"]
    expiring = pantry["expiring_items"]
    expiring_names = {item["name"] for item in expiring}

    concept_items, _matched = _match_pantry_concepts(available)
    diet_lower = (dietary_preferences or "").lower()
    want_vegan = any(w in diet_lower for w in ("vegan",))
    want_veg = want_vegan or any(w in diet_lower for w in ("vegetarian", "vegetarisch", "veggie"))

    scored: list[tuple[float, dict]] = []
    for tpl in LOCAL_RECIPES:
        if meal_type != "any" and tpl["meal_type"] != meal_type:
            continue
        if max_prep_minutes is not None and tpl["prep_minutes"] > max_prep_minutes:
            continue
        if want_vegan and "vegan" not in tpl["dietary"]:
            continue
        if want_veg and "vegetarian" not in tpl["dietary"]:
            continue

        core_hits = [c for c in tpl["core"] if c in concept_items]
        opt_hits = [c for c in tpl["optional"] if c in concept_items]
        missing_core = [c for c in tpl["core"] if c not in concept_items]

        if not core_hits and not (focus_expiring and opt_hits):
            continue
        if not include_missing_ingredients and missing_core:
            continue

        have_names: list[str] = []
        exp_used: list[str] = []
        for concept in core_hits + opt_hits:
            for item in concept_items[concept]:
                if item["name"] not in have_names:
                    have_names.append(item["name"])
                if item["name"] in expiring_names and item["name"] not in exp_used:
                    exp_used.append(item["name"])

        missing_list = [
            {"name": _concept_display_name(c, lang), "quantity": "1", "unit": ""}
            for c in missing_core
        ]

        ratio = len(core_hits) / max(len(tpl["core"]), 1)
        score = (len(exp_used) * 4.0 if focus_expiring else 0.0)
        score += len(core_hits) * 3.0 + len(opt_hits) * 1.1 + ratio * 2.5 - len(missing_core) * 2.2
        if not core_hits:
            score -= 4.0

        scored.append(
            (
                score,
                {
                    "title": tpl["title_de"] if is_de else tpl["title_en"],
                    "description": tpl["desc_de"] if is_de else tpl["desc_en"],
                    "meal_type": tpl["meal_type"],
                    "prep_minutes": tpl["prep_minutes"],
                    "servings": servings,
                    "ingredients_have": have_names,
                    "ingredients_missing": missing_list,
                    "expiring_used": exp_used,
                    "steps": list(tpl["steps_de"] if is_de else tpl["steps_en"]),
                },
            )
        )

    scored.sort(key=lambda pair: (-pair[0], pair[1]["prep_minutes"], pair[1]["title"].lower()))
    results = [recipe for _score, recipe in scored[:count]]

    # Dynamic expiring-first rescue skillet if we have expiring items and fewer than requested recipes
    if len(results) < count and (expiring or available):
        rescue_pool = expiring[:6] if expiring else available[:6]
        rescue_names = [i["name"] for i in rescue_pool]
        exp_names = [i["name"] for i in rescue_pool if i["name"] in expiring_names]
        if is_de:
            rescue_title = "Restepfanne / Vorrats-Bowl zum Aufbrauchen"
            rescue_desc = (
                "Flexibles Gericht, um bald ablaufende Zutaten direkt zu verwerten: "
                + ", ".join(rescue_names[:4])
                + "."
            )
            rescue_steps = [
                f"Alle vorhandenen Zutaten vorbereiten und in gleichmäßige Stücke schneiden ({', '.join(rescue_names[:5])}).",
                "Zuerst festere Zutaten in etwas Öl oder Butter anbraten, dann weichere oder bald ablaufende Zutaten zugeben.",
                "Nach Geschmack würzen (z. B. Salz, Pfeffer, Kräuter) und mit einer vorhandenen Beilage servieren.",
            ]
        else:
            rescue_title = "Use-It-Up Pantry Skillet / Bowl"
            rescue_desc = (
                "Flexible rescue meal built around what needs to be used soon: "
                + ", ".join(rescue_names[:4])
                + "."
            )
            rescue_steps = [
                f"Prep and chop your available ingredients into bite-sized pieces ({', '.join(rescue_names[:5])}).",
                "Sauté firmer ingredients first in a little oil or butter, then add tender or expiring items.",
                "Season well (salt, pepper, herbs or spices) and serve warm as a skillet or grain bowl.",
            ]
        results.append(
            {
                "title": rescue_title,
                "description": rescue_desc,
                "meal_type": meal_type if meal_type != "any" else "dinner",
                "prep_minutes": min(max_prep_minutes, 25) if max_prep_minutes else 20,
                "servings": servings,
                "ingredients_have": rescue_names,
                "ingredients_missing": [],
                "expiring_used": exp_names,
                "steps": rescue_steps,
            }
        )

    return results[:count]


def _http_post_json(url: str, payload: dict, headers: dict[str, str], timeout: int = 45) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": f"Horreum/{__version__}",
    }
    req_headers.update(headers)
    req = urllib.request.Request(url, data=body, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:240]
        except Exception:
            pass
        raise ValueError(
            _("AI provider returned HTTP %(status)d: %(detail)s") % {"status": exc.code, "detail": detail or exc.reason}
        ) from exc
    except Exception as exc:
        raise ValueError(_("Could not reach AI provider: %(error)s") % {"error": str(exc)}) from exc

    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(_("AI provider returned invalid JSON.")) from exc


def _call_openai_compatible(config: dict, system_prompt: str, user_prompt: str, timeout: int = 45) -> str:
    url = f"{config['base_url'].rstrip('/')}/chat/completions"
    headers: dict[str, str] = {}
    if config.get("api_key"):
        headers["Authorization"] = f"Bearer {config['api_key']}"
    payload = {
        "model": config["model"],
        "temperature": 0.4,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    data = _http_post_json(url, payload, headers=headers, timeout=timeout)
    choices = data.get("choices") or []
    if not choices:
        raise ValueError(_("AI provider returned an empty response."))
    content = (choices[0].get("message") or {}).get("content", "")
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if not str(content).strip():
        raise ValueError(_("AI provider returned an empty message."))
    return str(content)


def _call_anthropic(config: dict, system_prompt: str, user_prompt: str, timeout: int = 45) -> str:
    base = config["base_url"].rstrip("/")
    url = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
    headers = {
        "x-api-key": config["api_key"],
        "anthropic-version": ANTHROPIC_VERSION,
    }
    payload = {
        "model": config["model"],
        "max_tokens": 1800,
        "system": system_prompt,
        "messages": [
            {"role": "user", "content": user_prompt},
        ],
    }
    data = _http_post_json(url, payload, headers=headers, timeout=timeout)
    content = data.get("content") or []
    parts = [part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text"]
    text = "".join(parts).strip()
    if not text:
        raise ValueError(_("Anthropic returned an empty response."))
    return text


def _call_configured_llm(config: dict, system_prompt: str, user_prompt: str, timeout: int = 45) -> str:
    if config["provider"] == HouseholdSettings.AiProvider.OPENAI_COMPATIBLE:
        return _call_openai_compatible(config, system_prompt, user_prompt, timeout=timeout)
    if config["provider"] == HouseholdSettings.AiProvider.ANTHROPIC:
        return _call_anthropic(config, system_prompt, user_prompt, timeout=timeout)
    raise ValueError(_("No AI provider is configured."))


def _normalize_ingredient_missing(raw_list) -> list[dict]:
    normalized: list[dict] = []
    if not isinstance(raw_list, list):
        return normalized
    for entry in raw_list:
        if isinstance(entry, str):
            name = entry.strip()
            if name:
                normalized.append({"name": name[:160], "quantity": "1", "unit": ""})
        elif isinstance(entry, dict):
            name = str(entry.get("name", "")).strip()
            if name:
                qty = str(entry.get("quantity", "1")).strip() or "1"
                unit = str(entry.get("unit", "")).strip()[:20]
                normalized.append({"name": name[:160], "quantity": qty[:20], "unit": unit})
    return normalized


def _parse_llm_recipes(raw_text: str, *, default_servings: int = 2, max_count: int = 5) -> list[dict]:
    text = (raw_text or "").strip()
    fence_match = JSON_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    parsed = None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
            except json.JSONDecodeError as exc:
                raise ValueError(_("Could not parse recipes JSON from AI response.")) from exc
        else:
            raise ValueError(_("AI response did not contain valid JSON."))

    raw_recipes = parsed.get("recipes") if isinstance(parsed, dict) else parsed
    if not isinstance(raw_recipes, list):
        raise ValueError(_("AI response JSON did not include a recipes list."))

    recipes: list[dict] = []
    for item in raw_recipes[:max_count]:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        if not title:
            continue
        prep = item.get("prep_minutes")
        try:
            prep_int = int(prep) if prep not in (None, "") else None
            if prep_int is not None and prep_int < 1:
                prep_int = None
        except (TypeError, ValueError):
            prep_int = None

        serv = item.get("servings")
        try:
            serv_int = max(1, min(int(serv), 20)) if serv not in (None, "") else default_servings
        except (TypeError, ValueError):
            serv_int = default_servings

        recipes.append(
            {
                "title": title[:160],
                "description": str(item.get("description", "")).strip()[:600],
                "meal_type": str(item.get("meal_type", "dinner")).strip().lower()[:32] or "dinner",
                "prep_minutes": prep_int,
                "servings": serv_int,
                "ingredients_have": [str(x).strip() for x in (item.get("ingredients_have") or []) if str(x).strip()],
                "ingredients_missing": _normalize_ingredient_missing(item.get("ingredients_missing")),
                "expiring_used": [str(x).strip() for x in (item.get("expiring_used") or []) if str(x).strip()],
                "steps": [str(x).strip() for x in (item.get("steps") or []) if str(x).strip()],
            }
        )

    if not recipes:
        raise ValueError(_("AI provider did not return any usable recipes."))
    return recipes


def suggest_meals(
    *,
    meal_type: str = "any",
    max_prep_minutes: int | None = None,
    servings: int = 2,
    dietary_preferences: str = "",
    focus_expiring: bool = True,
    include_missing_ingredients: bool = True,
    count: int = 3,
    custom_prompt: str = "",
    expiring_days: int = EXPIRING_SOON_DAYS,
    mode: str = "auto",
    language: str | None = None,
) -> dict:
    """Generate meal suggestions from current Horreum inventory (LLM or local pantry matcher)."""
    clean_meal_type = (meal_type or "any").strip().lower()
    if clean_meal_type not in MEAL_TYPES:
        clean_meal_type = "any"
    clean_mode = (mode or "auto").strip().lower()
    if clean_mode not in ("auto", "llm", "local"):
        clean_mode = "auto"

    safe_servings = max(1, min(int(servings or 2), 20))
    safe_count = max(1, min(int(count or 3), 6))
    safe_prep = None
    if max_prep_minutes not in (None, "", 0, "0"):
        safe_prep = max(5, min(int(max_prep_minutes), 240))

    lang = (language or translation.get_language() or settings.LANGUAGE_CODE or "en").lower()
    cfg = get_household_settings()
    ai_config = get_effective_ai_config(cfg)
    combined_diet = ", ".join(
        part for part in [(cfg.ai_dietary_notes or "").strip(), (dietary_preferences or "").strip()] if part
    )
    pantry = build_pantry_context(expiring_days=expiring_days)

    use_llm = clean_mode == "llm" or (clean_mode == "auto" and ai_config["is_configured"])
    fallback_reason = ""
    used_source = "local"
    model_used = ""
    recipes: list[dict] = []

    if use_llm:
        if not ai_config["is_configured"]:
            raise ValueError(_("No external AI provider is configured in Settings."))
        lang_name = "German" if lang.startswith("de") else "English"
        system_prompt = (
            "You are Horreum's helpful home kitchen assistant. "
            f"Respond ONLY with valid JSON (no markdown commentary) in {lang_name}. "
            'Schema: {"recipes": [{"title": string, "description": string, "meal_type": string, '
            '"prep_minutes": integer, "servings": integer, "ingredients_have": [string], '
            '"ingredients_missing": [{"name": string, "quantity": string, "unit": string}], '
            '"expiring_used": [string], "steps": [string]}]}.'
        )
        constraints = [
            f"Number of recipes: {safe_count}",
            f"Meal type: {clean_meal_type}",
            f"Servings: {safe_servings}",
            f"Prioritize soon-to-expire stock: {'yes' if focus_expiring else 'no'}",
            f"Allow minor missing ingredients: {'yes' if include_missing_ingredients else 'no (pantry only)'}",
        ]
        if safe_prep:
            constraints.append(f"Max prep time: {safe_prep} minutes")
        if combined_diet:
            constraints.append(f"Dietary preferences: {combined_diet}")
        if (custom_prompt or "").strip():
            constraints.append(f"Extra request: {custom_prompt.strip()}")

        user_prompt = (
            "Constraints:\n"
            + "\n".join(f"- {c}" for c in constraints)
            + "\n\nExpiring soon:\n"
            + json.dumps(pantry["expiring_items"], ensure_ascii=False)
            + "\n\nAvailable pantry stock:\n"
            + json.dumps(pantry["available_items"], ensure_ascii=False)
        )
        try:
            raw_reply = _call_configured_llm(ai_config, system_prompt, user_prompt)
            recipes = _parse_llm_recipes(raw_reply, default_servings=safe_servings, max_count=safe_count)
            used_source = ai_config["provider"]
            model_used = ai_config["model"]
        except ValueError as exc:
            if clean_mode == "llm":
                raise
            fallback_reason = str(exc)

    if not recipes:
        recipes = _suggest_meals_local(
            pantry=pantry,
            meal_type=clean_meal_type,
            max_prep_minutes=safe_prep,
            servings=safe_servings,
            dietary_preferences=combined_diet,
            focus_expiring=focus_expiring,
            include_missing_ingredients=include_missing_ingredients,
            count=safe_count,
            lang=lang,
        )
        used_source = "local"
        model_used = ""

    return {
        "source": used_source,
        "provider_configured": ai_config["is_configured"],
        "model": model_used,
        "fallback_reason": fallback_reason,
        "expiring_count": len(pantry["expiring_items"]),
        "available_count": len(pantry["available_items"]),
        "recipes": recipes,
        "prompt_text": pantry["prompt_text"],
    }


def test_ai_connection(cfg: HouseholdSettings | None = None) -> dict:
    """Send a lightweight connectivity test to the configured AI provider."""
    ai_config = get_effective_ai_config(cfg)
    if not ai_config["is_configured"]:
        raise ValueError(_("Configure and save an AI provider before testing."))
    reply = _call_configured_llm(
        ai_config,
        "Reply with the single word OK.",
        "Connection test from Horreum.",
        timeout=15,
    )
    return {
        "ok": True,
        "provider": ai_config["provider"],
        "model": ai_config["model"],
        "reply": reply.strip()[:120],
    }


def add_missing_ingredients_to_shopping(
    *,
    ingredients: list[dict],
    recipe_title: str = "",
    user=None,
) -> list[ShoppingListItem]:
    """Add missing recipe ingredients to the shopping list, linking matching products if found."""
    created_items: list[ShoppingListItem] = []
    note = (_("For recipe: %(title)s") % {"title": recipe_title.strip()})[:240] if recipe_title.strip() else ""

    for raw in ingredients:
        if isinstance(raw, str):
            name = raw.strip()
            qty_raw = "1"
            unit_raw = ""
        elif isinstance(raw, dict):
            name = str(raw.get("name", "")).strip()
            qty_raw = raw.get("quantity", "1")
            unit_raw = str(raw.get("unit", "")).strip()
        else:
            continue
        if not name:
            continue

        try:
            qty = parse_positive_decimal(qty_raw, default=Decimal("1"))
        except ValueError:
            qty = Decimal("1")

        product = Product.objects.filter(name__iexact=name).first()
        item, _created = add_shopping_item(
            product=product,
            name=name[:160],
            quantity=qty,
            unit=unit_raw[:20],
            source=ShoppingListItem.Source.MANUAL,
            notes=note,
            user=user,
        )
        created_items.append(item)

    if not created_items:
        raise ValueError(_("No valid ingredients provided."))
    return created_items


def save_recipe(*, recipe_data: dict, source_label: str = "", user=None) -> SavedRecipe:
    """Persist a suggested recipe for later reference."""
    title = str(recipe_data.get("title", "")).strip()
    if not title:
        raise ValueError(_("Recipe title is required."))
    prep = recipe_data.get("prep_minutes")
    try:
        prep_val = int(prep) if prep not in (None, "") else None
        if prep_val is not None and prep_val < 1:
            prep_val = None
    except (TypeError, ValueError):
        prep_val = None

    serv = recipe_data.get("servings")
    try:
        serv_val = max(1, min(int(serv), 20)) if serv not in (None, "") else 2
    except (TypeError, ValueError):
        serv_val = 2

    return SavedRecipe.objects.create(
        title=title[:160],
        description=str(recipe_data.get("description", "")).strip(),
        meal_type=str(recipe_data.get("meal_type", "")).strip()[:32],
        prep_minutes=prep_val,
        servings=serv_val,
        ingredients_have=[str(x).strip() for x in (recipe_data.get("ingredients_have") or []) if str(x).strip()],
        ingredients_missing=_normalize_ingredient_missing(recipe_data.get("ingredients_missing")),
        expiring_used=[str(x).strip() for x in (recipe_data.get("expiring_used") or []) if str(x).strip()],
        steps=[str(x).strip() for x in (recipe_data.get("steps") or []) if str(x).strip()],
        source_label=(source_label or "").strip()[:120],
        created_by=user,
    )


def delete_saved_recipe(*, recipe: SavedRecipe) -> None:
    """Delete a saved recipe."""
    recipe.delete()
