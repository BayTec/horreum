from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional

from ninja import Schema


class StatusOut(Schema):
    status: str
    version: str
    timezone: str
    currency: str
    language: str
    expiring_soon: int
    expired_count: int
    low_stock: int
    total_lots: int
    total_products: int
    locations: int
    shopping_open: int


class CategoryOut(Schema):
    id: int
    name: str
    parent_id: Optional[int] = None
    full_path: str
    sort_order: int


class CategoryCreateIn(Schema):
    name: str
    parent_id: Optional[int] = None
    sort_order: int = 0


class ProductUnitOut(Schema):
    id: int
    name: str
    conversion_factor: Decimal
    is_default_purchase: bool


class ProductVariationOut(Schema):
    id: int
    name: str
    barcode: str
    notes: str


class ProductOut(Schema):
    id: int
    name: str
    category_id: Optional[int] = None
    category_name: str = ""
    unit: str
    min_quantity: Decimal
    total_quantity: Decimal
    lot_count: int
    next_expiry: Optional[date] = None
    default_location_id: Optional[int] = None
    default_location_code: str = ""
    default_shelf_life_days: Optional[int] = None
    barcode: str
    notes: str


class ProductDetailOut(ProductOut):
    purchase_units: List[ProductUnitOut]
    variations: List[ProductVariationOut]


class ProductCreateIn(Schema):
    name: str
    category_id: Optional[int] = None
    unit: str = "pcs"
    min_quantity: Decimal = Decimal("0")
    default_location_id: Optional[int] = None
    default_shelf_life_days: Optional[int] = None
    barcode: str = ""
    notes: str = ""


class ProductUpdateIn(Schema):
    name: Optional[str] = None
    category_id: Optional[int] = None
    unit: Optional[str] = None
    min_quantity: Optional[Decimal] = None
    default_location_id: Optional[int] = None
    default_shelf_life_days: Optional[int] = None
    barcode: Optional[str] = None
    notes: Optional[str] = None


class StockLotOut(Schema):
    id: int
    product_id: int
    product_name: str
    unit: str
    variation_id: Optional[int] = None
    variation_name: str = ""
    location_id: Optional[int] = None
    location_name: str = ""
    location_code: str = ""
    quantity: Decimal
    unit_price: Optional[Decimal] = None
    expires_at: Optional[date] = None
    expiry_status: str
    days_until_expiry: Optional[int] = None
    notes: str


class StockPlaceIn(Schema):
    product_id: int
    quantity: Decimal
    location_id: Optional[int] = None
    expires_at: Optional[date] = None
    notes: str = ""
    variation_id: Optional[int] = None
    variation_name: str = ""
    purchase_unit_id: Optional[int] = None
    price: Optional[Decimal] = None
    price_mode: str = "unit"
    store: str = ""
    merge_existing: bool = True


class StockTakeIn(Schema):
    quantity: Decimal = Decimal("1")


class StockMoveIn(Schema):
    target_location_id: Optional[int] = None
    quantity: Optional[Decimal] = None


class StockAdjustIn(Schema):
    quantity: Decimal
    expires_at: Optional[date] = None
    update_expires_at: bool = False
    notes: Optional[str] = None
    variation_name: Optional[str] = None
    unit_price: Optional[Decimal] = None
    update_unit_price: bool = False


class StockMutationOut(Schema):
    lot: Optional[StockLotOut] = None
    event_id: int
    action: str
    delta: Decimal


class UndoOut(Schema):
    event_id: int
    message: str


class BarcodeLookupOut(Schema):
    barcode: str
    local_match: bool
    match_type: str = ""
    product: Optional[ProductOut] = None
    variation: Optional[ProductVariationOut] = None
    external: Optional[dict] = None


class LocationOut(Schema):
    id: int
    name: str
    parent_id: Optional[int] = None
    kind: str
    row: str
    column: str
    code: str
    full_path: str
    notes: str
    sort_order: int


class LocationDetailOut(LocationOut):
    children: List[LocationOut]
    lots: List[StockLotOut]


class LocationCreateIn(Schema):
    name: str
    parent_id: Optional[int] = None
    kind: str = "spot"
    row: str = ""
    column: str = ""
    code: str = ""
    notes: str = ""
    sort_order: int = 0


class ShoppingItemOut(Schema):
    id: int
    product_id: Optional[int] = None
    product_name: str = ""
    purchase_unit_id: Optional[int] = None
    name: str
    quantity: Decimal
    unit: str
    source: str
    checked: bool
    checked_at: Optional[datetime] = None
    notes: str
    created_at: datetime
    updated_at: datetime


class ShoppingItemCreateIn(Schema):
    name: str = ""
    product_id: Optional[int] = None
    purchase_unit_id: Optional[int] = None
    quantity: Decimal = Decimal("1")
    unit: str = ""
    source: str = "manual"
    notes: str = ""
    merge_unchecked: bool = True


class ShoppingItemUpdateIn(Schema):
    name: Optional[str] = None
    quantity: Optional[Decimal] = None
    unit: Optional[str] = None
    checked: Optional[bool] = None
    notes: Optional[str] = None


class ShoppingPutAwayIn(Schema):
    quantity: Optional[Decimal] = None
    location_id: Optional[int] = None
    expires_at: Optional[date] = None
    notes: str = ""
    unit: str = ""
    variation_name: str = ""
    purchase_unit_id: Optional[int] = None
    price: Optional[Decimal] = None
    price_mode: str = "unit"
    store: str = ""


class ShoppingPutAwayOut(Schema):
    placed_count: int
    discarded_count: int
    created_products: int


class ShoppingClearOut(Schema):
    deleted_count: int


class ShoppingSuggestionOut(Schema):
    product_id: int
    product_name: str
    unit: str
    source: str
    suggested_quantity: Decimal
    reason: str


class MissingIngredientIn(Schema):
    name: str
    quantity: str = "1"
    unit: str = ""


class MealSuggestionIn(Schema):
    meal_type: str = "any"
    max_prep_minutes: Optional[int] = None
    servings: int = 2
    dietary_preferences: str = ""
    focus_expiring: bool = True
    include_missing_ingredients: bool = True
    count: int = 3
    custom_prompt: str = ""
    expiring_days: int = 7
    mode: str = "auto"


class RecipeItemOut(Schema):
    title: str
    description: str
    meal_type: str
    prep_minutes: Optional[int] = None
    servings: int
    ingredients_have: List[str]
    ingredients_missing: List[dict]
    expiring_used: List[str]
    steps: List[str]


class MealSuggestionOut(Schema):
    source: str
    provider_configured: bool
    model: str
    fallback_reason: str
    expiring_count: int
    available_count: int
    recipes: List[RecipeItemOut]
    prompt_text: str


class AddMissingIn(Schema):
    recipe_title: str = ""
    ingredients: List[MissingIngredientIn]


class AddMissingOut(Schema):
    added_count: int
    items: List[ShoppingItemOut]


class SavedRecipeIn(Schema):
    title: str
    description: str = ""
    meal_type: str = ""
    prep_minutes: Optional[int] = None
    servings: int = 2
    ingredients_have: List[str] = []
    ingredients_missing: List[dict] = []
    expiring_used: List[str] = []
    steps: List[str] = []
    source_label: str = ""


class SavedRecipeOut(Schema):
    id: int
    title: str
    description: str
    meal_type: str
    prep_minutes: Optional[int] = None
    servings: int
    ingredients_have: List[str]
    ingredients_missing: List[dict]
    expiring_used: List[str]
    steps: List[str]
    source_label: str
    created_at: datetime
