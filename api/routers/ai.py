from typing import List

from django.shortcuts import get_object_or_404
from ninja import Router

from api.routers.shopping import serialize_shopping_item
from api.schemas import (
    AddMissingIn,
    AddMissingOut,
    MealSuggestionIn,
    MealSuggestionOut,
    SavedRecipeIn,
    SavedRecipeOut,
)
from core.ai_services import (
    add_missing_ingredients_to_shopping,
    build_pantry_context,
    delete_saved_recipe,
    save_recipe,
    suggest_meals,
)
from core.models import SavedRecipe
from shopping.models import ShoppingListItem

router = Router(tags=["AI & Meals"])


def serialize_saved_recipe(recipe: SavedRecipe) -> dict:
    return {
        "id": recipe.pk,
        "title": recipe.title,
        "description": recipe.description,
        "meal_type": recipe.meal_type,
        "prep_minutes": recipe.prep_minutes,
        "servings": recipe.servings,
        "ingredients_have": recipe.ingredients_have,
        "ingredients_missing": recipe.ingredients_missing,
        "expiring_used": recipe.expiring_used,
        "steps": recipe.steps,
        "source_label": recipe.source_label,
        "created_at": recipe.created_at,
    }


@router.get("/pantry-context")
def pantry_context(request, expiring_days: int = 7, include_expired: bool = False):
    return build_pantry_context(expiring_days=expiring_days, include_expired=include_expired)


@router.post("/meal-suggestions", response=MealSuggestionOut)
def meal_suggestions(request, payload: MealSuggestionIn):
    return suggest_meals(
        meal_type=payload.meal_type,
        max_prep_minutes=payload.max_prep_minutes,
        servings=payload.servings,
        dietary_preferences=payload.dietary_preferences,
        focus_expiring=payload.focus_expiring,
        include_missing_ingredients=payload.include_missing_ingredients,
        count=payload.count,
        custom_prompt=payload.custom_prompt,
        expiring_days=payload.expiring_days,
        mode=payload.mode,
    )


@router.post("/meal-suggestions/add-missing", response=AddMissingOut)
def add_missing(request, payload: AddMissingIn):
    created = add_missing_ingredients_to_shopping(
        ingredients=[ing.model_dump() for ing in payload.ingredients],
        recipe_title=payload.recipe_title,
        user=request.user,
    )
    ids = [i.pk for i in created]
    items = ShoppingListItem.objects.filter(pk__in=ids).select_related("product", "purchase_unit")
    return {
        "added_count": len(created),
        "items": [serialize_shopping_item(item) for item in items],
    }


@router.get("/saved-recipes", response=List[SavedRecipeOut])
def list_saved_recipes(request):
    return [serialize_saved_recipe(r) for r in SavedRecipe.objects.all()]


@router.post("/saved-recipes", response={201: SavedRecipeOut})
def create_saved_recipe(request, payload: SavedRecipeIn):
    recipe = save_recipe(
        recipe_data=payload.model_dump(),
        source_label=payload.source_label,
        user=request.user,
    )
    return 201, serialize_saved_recipe(recipe)


@router.delete("/saved-recipes/{recipe_id}", response={204: None})
def remove_saved_recipe(request, recipe_id: int):
    recipe = get_object_or_404(SavedRecipe, pk=recipe_id)
    delete_saved_recipe(recipe=recipe)
    return 204, None
