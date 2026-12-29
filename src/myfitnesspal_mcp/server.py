import asyncio
import datetime
from collections.abc import Callable
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import (
    __version__,
    custom_delete,
    custom_items,
    custom_recipes,
    custom_writes,
    day_completion,
    diary,
    exercise,
    food_logging,
    food_search,
    measurements,
    mfp_client,
    notes,
    quick_add,
    refresh,
    sync,
    water,
)
from .food_ranking import MacroTargets
from .serving_amount import check_quantity_or_amount
from .store import Store, trend_column


class _Server(MCPServer):
    # mcp 2.x reports any exception that isn't a ToolError as a bare "Error
    # executing tool", but ours are written for the model to act on (see
    # no_matching_entry) and never carry cookies or tokens.
    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context | None = None
    ) -> Any:
        try:
            return await super().call_tool(name, arguments, context)
        except UnexpectedToolError as exc:
            if exc.__cause__ is None:
                raise
            raise ToolError(f"Error executing tool {name}: {exc.__cause__}") from exc


mcp = _Server("myfitnesspal", version=__version__)

READS_MFP = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, openWorldHint=True
)
READS_LOCAL = ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, openWorldHint=False
)
ADDS_TO_MFP = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
)
SETS_IN_MFP = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True
)
CHANGES_MFP = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True
)
SETS_LOCAL = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False
)

_store: Store | None = None


def get_store() -> Store:
    global _store
    if _store is None:
        _store = Store()
    return _store


def parse_day(value: str | None) -> datetime.date:
    if value is None:
        return datetime.date.today()
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"dates must be YYYY-MM-DD, got {value!r}") from None


def parse_range(
    start: str | None, end: str | None, span_days: int = 30
) -> tuple[datetime.date, datetime.date]:
    end_day = parse_day(end)
    if start is None:
        start_day = end_day - datetime.timedelta(days=span_days)
    else:
        start_day = parse_day(start)
    if start_day > end_day:
        raise ValueError("start must be on or before end")
    return start_day, end_day


def _reconnect_error(exc: Exception) -> RuntimeError:
    message = mfp_client.RECONNECT_HINT
    if str(exc) != message:
        message = f"{message} (retry after refresh failed: {exc})"
    return RuntimeError(message)


async def run_with_refresh(ctx: Context, op: Callable[[], Any]) -> Any:
    try:
        result = await asyncio.to_thread(op)
    except Exception as exc:
        if not mfp_client.is_auth_error(exc):
            raise
        await ctx.info(
            "MyFitnessPal rejected the session — refreshing credentials and retrying."
        )
        try:
            await asyncio.to_thread(refresh.refresh_session)
        except Exception as refresh_exc:
            await ctx.info("Session refresh failed.")
            raise _reconnect_error(refresh_exc) from refresh_exc
        try:
            result = await asyncio.to_thread(op)
        except Exception as retry_exc:
            if not mfp_client.is_auth_error(retry_exc):
                raise
            await ctx.info("Session refresh failed.")
            raise _reconnect_error(retry_exc) from retry_exc
        await ctx.info("Session refreshed; the retried call succeeded.")
    await asyncio.to_thread(mfp_client.persist_cached_session)
    return result


async def with_session(ctx: Context, op: Callable[[Store, Any], Any]) -> Any:
    """Resolves the client inside the retried call so a refreshed session is
    picked up."""
    return await run_with_refresh(ctx, lambda: op(get_store(), mfp_client.get_client()))


async def refresh_after_write(ctx: Context, day: datetime.date) -> dict:
    def refresh_op(store, client):
        sync.refresh_day(store, client, day)

    try:
        await with_session(ctx, refresh_op)
    except Exception as exc:
        return {
            "refresh_warning": (
                f"the diary change was saved, but refreshing the local copy of "
                f"{day.isoformat()} failed ({exc}); don't repeat the change"
            )
        }
    return {}


async def add_with_session(ctx: Context, op: Callable[[Store, Any], Any]) -> dict:
    try:
        return await with_session(ctx, op)
    except food_logging.UnconfirmedAdd as exc:
        await refresh_after_write(ctx, exc.day)
        raise


@mcp.tool(title="Get day summary", annotations=READS_MFP)
async def fitness_get_day(date: str | None = None, ctx: Context = None) -> dict:
    """Nutrition summary, diary entries, the MyFitnessPal daily note, and the
    local feel note for a day.

    `goals` are the day's MyFitnessPal targets (calories, protein, carbs, fat)
    and `remaining` is goal minus what is logged (negative: over the goal);
    null where MyFitnessPal has no goal.

    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        sync.poll(store, client)
        sync.refresh_day(store, client, day)
        return store.day_record(day.isoformat())

    return await with_session(ctx, op)


@mcp.tool(title="Search foods", annotations=READS_MFP)
async def fitness_search_food(
    query: str, limit: int = 5, with_macros: bool = True, ctx: Context = None
) -> dict:
    """Search MyFitnessPal's food database and return candidate matches.

    Each candidate has name, brand, calories, macros, serving, and the
    food_id + weight_id of its first serving. To log a weight or volume
    ("150 g"), do not use these ids: call fitness_draft_food and log with
    draft_id + option + amount.
    external_id is the id fitness_create_recipe takes for an ingredient.
    """

    def op(store, client):
        return {
            "query": query,
            "results": food_search.search_food(client, query, limit, with_macros),
        }

    return await with_session(ctx, op)


@mcp.tool(title="Draft food entry", annotations=READS_MFP)
async def fitness_draft_food(
    query: str,
    quantity: float = 1.0,
    meal: str = food_logging.DEFAULT_MEAL,
    date: str | None = None,
    min_calories: float | None = None,
    max_calories: float | None = None,
    min_protein: float | None = None,
    max_protein: float | None = None,
    min_carbs: float | None = None,
    max_carbs: float | None = None,
    min_fat: float | None = None,
    max_fat: float | None = None,
    limit: int = 10,
    ctx: Context = None,
) -> dict:
    """Draft a food entry: numbered options to choose from before logging.

    Each option lists every serving size with its calories/protein/carbs/fat
    for the whole entry (serving × quantity) and a suggested_serving. The
    min_/max_ targets (grams; calories in kcal) also apply to the whole
    entry: options that fit come first, near misses follow, flagged
    fits_targets=false. A food you've confirmed before for this query is
    pinned to the top. The order is fixed once drafted.

    Log a choice with fitness_log_food(draft_id=..., option=N, serving=M);
    for "150 g" add amount="150 g" instead of quantity. When quantity is not
    1, each serving shows its `total` (quantity × serving, e.g. "150 g" or
    "150 × 1 slice"): check it is what was asked. Call this again with
    different targets to refine. Drafts last 24 hours.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)
    targets = MacroTargets(
        min_calories=min_calories,
        max_calories=max_calories,
        min_protein=min_protein,
        max_protein=max_protein,
        min_carbs=min_carbs,
        max_carbs=max_carbs,
        min_fat=min_fat,
        max_fat=max_fat,
    )

    def op(store, client):
        return food_logging.draft_food(
            client,
            store,
            query,
            day,
            meal=meal,
            quantity=quantity,
            targets=targets,
            limit=limit,
        )

    return await with_session(ctx, op)


@mcp.tool(title="Log food", annotations=ADDS_TO_MFP)
async def fitness_log_food(
    query: str | None = None,
    meal: str | None = None,
    quantity: float | None = None,
    date: str | None = None,
    draft_id: str | None = None,
    option: int | None = None,
    serving: int | None = None,
    pin: bool = True,
    food_id: str | None = None,
    weight_id: str | None = None,
    amount: str | float | None = None,
    ctx: Context = None,
) -> dict:
    """Log a food to the real MyFitnessPal diary.

    Preferred: pick from a fitness_draft_food draft with draft_id + option
    (+ serving, default the option's suggested_serving). meal, quantity, and
    date default to the draft's. pin=True remembers the choice so logging
    the same query later reuses this food and serving.

    To log by weight or volume ("150 grams"), pass amount="150 g" and leave
    quantity out: quantity is the number of servings, so for a "100 g"
    serving 150 g is quantity 1.5, never 150. With draft_id + option and no
    serving, the first serving measured in the same kind of unit (g, kg, oz,
    lb for weight; ml, l, cup, tbsp, tsp, fl oz for volume) is chosen for you;
    an explicit serving must be one of those. Pass quantity or amount, not
    both. If no serving is measured in g, ml or similar, amount is refused:
    then convert yourself to servings (e.g. 150 g of a "1 slice (30 g)" food
    is quantity 5), or ask the user. Never pass the number of grams as
    quantity.

    With only `query`: logs a pinned food, or the single exact-name match;
    otherwise, or when `amount` can't be converted to that food's serving,
    nothing is logged and a draft is returned (needs_choice=true) to pick
    from.

    With food_id + weight_id (from fitness_search_food): logs exactly that
    item, `query` being its display name. Use it only for whole servings
    (quantity 1, 2...): the server cannot check the size of an unknown
    serving, so quantity=150 here logs 150 servings, which may be 150 cups.
    For grams or ml use draft_id + option + amount instead.

    A logged result has `total` (quantity × serving, e.g. "150 g"): check it
    is what was asked. It lists `added_entries` (meal, name): what
    MyFitnessPal actually put in the diary. MyFitnessPal accepts any food_id,
    so if the names are not the food you meant, delete them. An error saying
    no entry was added means nothing was logged. An error saying the diary
    could not be read back means the food may be logged: check with
    fitness_get_day before logging it again.

    meal: breakfast|lunch|dinner|snacks (default breakfast) or any meal name
    on the account. quantity: number of servings (default 1), never grams or
    ml: for a weight or volume use amount. A quantity that makes the entry
    more than 2.5 kg or 2.5 L (g, oz, ml, cup...) is refused, except with
    food_id + weight_id, which is not checked. date: YYYY-MM-DD (default
    today).
    """
    explicit_day = parse_day(date) if date else None
    day = explicit_day or parse_day(None)
    chosen_meal = meal or food_logging.DEFAULT_MEAL

    def op(store, client):
        if draft_id is not None:
            if option is None:
                raise ValueError("option is required with draft_id")
            return food_logging.log_from_draft(
                client,
                store,
                draft_id,
                option,
                serving=serving,
                quantity=quantity,
                amount=amount,
                meal=meal,
                day=explicit_day,
                pin=pin,
            )
        if food_id is not None and weight_id is not None:
            if amount is not None:
                raise ValueError(
                    "amount needs a serving size, which food_id + weight_id does "
                    "not carry: call fitness_draft_food, then fitness_log_food with "
                    "draft_id + option + amount, or pass quantity (the number of "
                    "servings, never grams)"
                )
            check_quantity_or_amount(quantity)
            food = {
                "food_id": food_id,
                "weight_id": weight_id,
                "name": query or food_id,
            }
            logged = food_logging.log_exact(
                client,
                food,
                day,
                chosen_meal,
                quantity=1.0 if quantity is None else quantity,
            )
            return {**logged, "source": "ids"}
        if query:
            return food_logging.log_by_query(
                client,
                store,
                query,
                day,
                meal=chosen_meal,
                quantity=quantity,
                amount=amount,
            )
        raise ValueError("pass draft_id + option, food_id + weight_id, or query")

    result = await add_with_session(ctx, op)
    if not result.get("logged"):
        return {"ok": True, **result}
    refresh_warning = await refresh_after_write(
        ctx, datetime.date.fromisoformat(result["date"])
    )
    return {
        "ok": True,
        **result,
        **refresh_warning,
        "day": get_store().day_record(result["date"]),
    }


@mcp.tool(title="Quick add calories", annotations=ADDS_TO_MFP)
async def fitness_quick_add(
    calories: float,
    meal: str,
    date: str | None = None,
    carbs: float | None = None,
    fat: float | None = None,
    protein: float | None = None,
    ctx: Context = None,
) -> dict:
    """Quick Add calories (and optionally macros) to a meal in the real
    MyFitnessPal diary, without choosing a food: MyFitnessPal's own "Quick add
    calories". Use it for a rough total, like a restaurant meal; prefer
    fitness_log_food when the food is known.

    calories: kcal, more than 0 and at most 10000.
    meal: breakfast|lunch|dinner|snacks or any meal name on the account.
    date: YYYY-MM-DD (default today).
    carbs, fat, protein: optional grams, 0 to 1000. MyFitnessPal can
    reserve Quick Add macros for Premium; if it refuses them nothing is
    logged, so retry with calories only. A Quick Add can't be given a name.

    Each call adds a new entry, so calling twice logs it twice. The result
    lists `added_entries` (meal, name) read back from the diary; to remove one,
    pass its name, which includes the calories, to fitness_delete_food. An
    error saying the diary could not be read back means the entry may exist:
    check with fitness_get_day before calling again.
    """
    day = parse_day(date)
    amounts = quick_add.validate(calories, carbs=carbs, fat=fat, protein=protein)

    def op(store, client):
        return quick_add.quick_add(client, day, meal, amounts)

    result = await add_with_session(ctx, op)
    refresh_warning = await refresh_after_write(ctx, day)
    return {
        "ok": True,
        **result,
        **refresh_warning,
        "day": get_store().day_record(day.isoformat()),
    }


@mcp.tool(title="List your custom items", annotations=READS_MFP)
async def fitness_list_custom(
    kind: str = "all", query: str | None = None, ctx: Context = None
) -> dict:
    """List your own MyFitnessPal items: custom foods ("My Foods"), saved meals
    and recipes. None of them show up in fitness_search_food.

    kind: all | food | meal | recipe (plural forms also work). query:
    optional case-insensitive name filter. Each item has kind, name, food_id
    and servings [{weight_id, serving}] (these ids also work with
    fitness_log_food), plus an id and nutrition; meals also list their
    ingredients, recipes how many servings they make. `warnings` is a list,
    empty unless nutrition could not be read or several items share a name;
    names and ids still work then. To log one by name, use fitness_log_custom.
    """

    def op(store, client):
        return custom_items.list_custom(client, kind, query)

    return await with_session(ctx, op)


@mcp.tool(title="Get a recipe", annotations=READS_MFP)
async def fitness_get_recipe(
    name: str | None = None,
    recipe_id: str | int | None = None,
    include_other_servings: bool = False,
    ctx: Context = None,
) -> dict:
    """Read one of your recipes in full: its details and every ingredient with
    its serving size and nutrition. List recipes with fitness_list_custom.

    Pass either recipe_id (the `id` fitness_list_custom shows; faster, and
    exact) or name (a unique part of it works). `recipes` has one entry, or
    several when recipes share that exact name.

    Ingredients come in no particular order, because MyFitnessPal shuffles
    them. Each uses `quantity` of `serving` (6 of 0.25 "tsp").
    nutrition_per_serving is for one of that serving, so multiply it by
    quantity for the amount in the recipe; the recipe's own nutrition_total
    adds that up. verified: whether MyFitnessPal marks the food as verified.
    external_id also works in fitness_create_recipe. include_other_servings
    adds other_servings, the food's other sizes, which can double the length:
    one of them has nutrition_multiplier times nutrition_per_serving.

    Nutrition is in grams, except calories; cholesterol, sodium and potassium
    are mg, and *_percent_dv is a percentage of the daily value. A nutrient
    left out is unknown, not zero. source_url (the page the recipe was
    imported from), image_urls, prep_time_minutes, courses, categories,
    cuisines, cooking_methods and dietary_needs appear only when set.
    MyFitnessPal's API returns no cooking instructions.
    """

    def op(store, client):
        return custom_recipes.get_recipe(
            client, name, recipe_id, include_other_servings=include_other_servings
        )

    return await with_session(ctx, op)


@mcp.tool(title="Log a custom item", annotations=ADDS_TO_MFP)
async def fitness_log_custom(
    name: str,
    meal: str = food_logging.DEFAULT_MEAL,
    quantity: float | None = None,
    serving: str | None = None,
    kind: str = "all",
    date: str | None = None,
    amount: str | float | None = None,
    ctx: Context = None,
) -> dict:
    """Log one of your custom foods, saved meals or recipes by name.

    name: the item's name as fitness_list_custom shows it (a unique part of it
    works). A saved meal is logged as its ingredients. serving: one of the
    item's servings by name (default: its first). quantity: how many
    servings, above 0 (default 1), never grams or ml: for a weight or volume
    pass amount="150 g" instead, which uses the first serving measured in the
    same kind of unit unless you name one. A quantity that makes the entry
    more than 2.5 kg or 2.5 L is refused. kind: all | food | meal | recipe
    (plural forms also work), to narrow the name match.
    meal: breakfast|lunch|dinner|snacks (default breakfast) or any meal name
    on the account. date: YYYY-MM-DD (default: today).
    `added_entries` lists the diary entries MyFitnessPal actually added.
    """
    day = parse_day(date)

    def op(store, client):
        return custom_items.log_custom(
            client,
            day,
            meal,
            name,
            kind=kind,
            quantity=quantity,
            amount=amount,
            serving=serving,
        )

    result = await add_with_session(ctx, op)
    return {
        "ok": True,
        **result,
        **await refresh_after_write(ctx, day),
        "day": get_store().day_record(day.isoformat()),
    }


@mcp.tool(title="Create a custom food", annotations=ADDS_TO_MFP)
async def fitness_create_custom_food(
    name: str,
    nutrition: custom_writes.FoodNutrition,
    brand: str | None = None,
    serving_size: custom_writes.PositiveAmount = 1,
    serving_unit: str = "serving",
    serving_amount: str | None = None,
    ctx: Context = None,
) -> dict:
    """Create a private custom food in MyFitnessPal. Log it afterwards with
    fitness_log_custom. Refuses a name your custom foods already use.

    nutrition: for one serving of serving_size x serving_unit (e.g. 1 x
    "bar"), in grams, except calories and sodium (mg). serving_amount: what
    one serving weighs or holds (e.g. "40 g" or "250 ml"), saved as a second
    serving size so the food can also be logged by weight or volume.
    """

    def op(store, client):
        return custom_writes.create_food(
            client,
            name,
            nutrition,
            brand=brand,
            serving_size=serving_size,
            serving_unit=serving_unit,
            serving_amount=serving_amount,
        )

    return {"ok": True, **await with_session(ctx, op)}


@mcp.tool(title="Create a saved meal", annotations=ADDS_TO_MFP)
async def fitness_create_saved_meal(
    name: str, meal: str, date: str | None = None, ctx: Context = None
) -> dict:
    """Save what is logged in one meal of a diary day as a reusable saved meal,
    like the website's "Remember Meal". Log the foods first; log the saved meal
    later with fitness_log_custom. Refuses a name your saved meals already use.

    name: what to call the saved meal. meal: the diary meal to copy,
    breakfast|lunch|dinner|snacks or any meal name on the account.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return custom_writes.create_meal(client, name, day, meal)

    return {"ok": True, **await with_session(ctx, op)}


@mcp.tool(title="Create a recipe", annotations=ADDS_TO_MFP)
async def fitness_create_recipe(
    name: str,
    servings: custom_writes.PositiveAmount,
    ingredients: Annotated[list[custom_writes.RecipeIngredient], Field(min_length=1)],
    ctx: Context = None,
) -> dict:
    """Create a private recipe in MyFitnessPal, which computes its nutrition.
    Log it afterwards with fitness_log_custom. Refuses a name your recipes
    already use.

    servings: how many servings the recipe makes. ingredients: external_id
    comes from a fitness_search_food candidate; serving names one of that
    food's serving sizes (e.g. "cup" or "100 gram"; required when it has
    several); quantity is how many of that serving go in, never grams (150 g
    is quantity 1.5 of "100 gram").
    """

    def op(store, client):
        return custom_writes.create_recipe(client, name, servings, ingredients)

    return {"ok": True, **await with_session(ctx, op)}


@mcp.tool(title="Delete a custom item", annotations=CHANGES_MFP)
async def fitness_delete_custom(name: str, kind: str, ctx: Context = None) -> dict:
    """Delete one of your custom foods, saved meals or recipes. This cannot be
    undone.

    name: the item's exact name as fitness_list_custom shows it (no partial
    matches). kind: food | meal | recipe (plural forms also work). Refuses,
    deleting nothing, when it can't tell which item the name means.
    """

    def op(store, client):
        return custom_delete.delete_custom(client, name, kind)

    return {"ok": True, **await with_session(ctx, op)}


@mcp.tool(title="List remembered foods", annotations=READS_LOCAL)
def fitness_list_food_pins() -> dict:
    """List remembered food choices (query → food and serving) that
    fitness_log_food reuses. Stored locally only."""
    return {"pins": get_store().pins()}


@mcp.tool(title="Forget remembered food", annotations=SETS_LOCAL)
def fitness_clear_food_pin(query: str | None = None, clear_all: bool = False) -> dict:
    """Forget a remembered food choice for `query`, or every choice with
    clear_all=True, so the next log of that query drafts options again."""
    store = get_store()
    if clear_all:
        return {"cleared": store.clear_pins()}
    if not query:
        raise ValueError("pass query, or clear_all=True")
    return {"cleared": int(store.clear_pin(query))}


@mcp.tool(title="Delete food entry", annotations=CHANGES_MFP)
async def fitness_delete_food(
    query: str, meal: str | None = None, date: str | None = None, ctx: Context = None
) -> dict:
    """Remove a food from the MyFitnessPal diary by name match.

    query: text matched against logged entry names (e.g. "banana"). If this
    matches nothing, the error lists what's actually logged that day/meal — use
    that to retry with a better query. If it matches more than one entry (and
    none is an exact name match), the error lists the candidates; narrow `query`
    to pick one. Identical duplicates (same name, including its quantity, in
    the same meal) are interchangeable, so one of them is removed; call again
    to remove another.
    meal: optional breakfast|lunch|dinner|snacks or any meal name on the
    account, to disambiguate duplicates. date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return diary.delete_food(client, day, query, meal)

    result = await with_session(ctx, op)
    return {"ok": True, **result, **await refresh_after_write(ctx, day)}


@mcp.tool(title="Replace food entry", annotations=CHANGES_MFP)
async def fitness_modify_food(
    query: str,
    new_query: str | None = None,
    meal: str = food_logging.DEFAULT_MEAL,
    quantity: float | None = None,
    date: str | None = None,
    draft_id: str | None = None,
    option: int | None = None,
    serving: int | None = None,
    amount: str | float | None = None,
    ctx: Context = None,
) -> dict:
    """Replace a MyFitnessPal diary entry: deletes the match, then adds a food.

    query: the existing entry to replace (name match) within `meal`. If this
    matches nothing, the error lists what's actually logged that day/meal — use
    that to retry with a better query. If it matches more than one entry (and
    none is an exact name match), the error lists the candidates; narrow `query`
    to pick one. Of several identical duplicates, one is replaced.
    new_query: the food to add instead; omit to re-add `query` (e.g. to change
    quantity). The replacement is chosen like fitness_log_food's: a pinned
    food or a single exact-name match is used directly; otherwise, or when
    `amount` can't be converted to that food's serving, nothing is changed and
    a draft comes back (needs_choice=true) — call again with the same query
    plus draft_id + option (and optionally serving).
    meal: breakfast|lunch|dinner|snacks or any meal name on the account,
    used for both the delete and the add. quantity: servings, never grams or
    ml (default 1, or the draft's). amount: a weight or volume such as
    "150 g", converted to servings using the chosen serving (150 g of a
    "100 g" serving is quantity 1.5); pass it instead of quantity. With
    draft_id + option and no serving, a serving in the same kind of unit is
    chosen for you. date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return food_logging.modify_food(
            client,
            store,
            day,
            meal,
            query=query,
            new_query=new_query,
            quantity=quantity,
            amount=amount,
            draft_id=draft_id,
            option=option,
            serving=serving,
        )

    result = await add_with_session(ctx, op)
    if result.get("needs_choice"):
        return {"ok": True, **result}
    return {"ok": True, **result, **await refresh_after_write(ctx, day)}


@mcp.tool(title="Complete diary day", annotations=SETS_IN_MFP)
async def fitness_complete_day(
    complete: bool | None = None, date: str | None = None, ctx: Context = None
) -> dict:
    """Report whether a MyFitnessPal diary day is marked complete, or mark it
    complete (the Food tab's "Complete This Entry") or reopen it.

    complete: omit (default) to only report the state; true to mark the day
    complete; false to reopen it ("Make Additional Entries").
    date: YYYY-MM-DD (default: today). `complete` is null when the diary page
    has no completion section. On a complete day, `message` is MyFitnessPal's
    text under the button: its five-week weight projection, or a warning that
    the day is under the calorie minimum; otherwise it is null.
    """
    day = parse_day(date)

    def op(store, client):
        if complete is None:
            return day_completion.day_state(client, day)
        return day_completion.set_day_complete(client, day, complete)

    return {"ok": True, **await with_session(ctx, op)}


@mcp.tool(title="Log weight", annotations=SETS_IN_MFP)
async def fitness_log_weight(
    weight: float,
    date: str | None = None,
    unit: str | None = None,
    ctx: Context = None,
) -> dict:
    """Log a weight measurement to MyFitnessPal.

    unit: g, kg, oz or lb (default: your MyFitnessPal account's display unit,
    or lb if that is stones). The result is in the account's display unit.
    Logging twice for the same date updates that day's measurement.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        result = measurements.set_weight(client, day, weight, unit)
        store.upsert_nutrition(day.isoformat(), weight=result["weight"])
        return {"ok": True, **result}

    return await with_session(ctx, op)


@mcp.tool(title="Log water", annotations=CHANGES_MFP)
async def fitness_log_water(
    amount: float,
    unit: str = "cup",
    replace: bool = False,
    date: str | None = None,
    ctx: Context = None,
) -> dict:
    """Log water to the real MyFitnessPal water tracker.

    amount: quantity to add to the day's total. unit: cup | fl_oz | ml | l
    (common spellings like "cups", "oz", "fl oz", "milliliters", "litres" are
    accepted). replace: set the day's total to `amount` instead of adding —
    use it to correct a mislogged total (amount=0 clears the day).
    Returns previous_ml; to undo a mistake, call again with
    amount=previous_ml, unit="ml", replace=True.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        result = water.log_water(client, day, amount, unit, replace=replace)
        store.upsert_nutrition(day.isoformat(), water_ml=result["water_ml"])
        return {"ok": True, **result}

    return await with_session(ctx, op)


@mcp.tool(title="Get exercise diary", annotations=READS_MFP)
async def fitness_get_exercise(date: str | None = None, ctx: Context = None) -> dict:
    """Read the MyFitnessPal exercise diary (cardio + strength) for a day.

    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return exercise.get_exercise(client, day)

    return await with_session(ctx, op)


@mcp.tool(title="List exercise entries", annotations=READS_MFP)
async def fitness_get_exercise_entries(
    date: str | None = None, ctx: Context = None
) -> dict:
    """List a day's cardio and strength exercise-diary entries.

    Each entry has its section, name, and that section's columns (cardio:
    minutes, calories_burned; strength: sets, reps_set, weight_set). entry_id
    is informational only — fitness_delete_exercise deletes by name match.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        doc, _ = exercise.exercise_page(client, day)
        return {"day": day.isoformat(), "entries": exercise.exercise_entries(doc)}

    return await with_session(ctx, op)


@mcp.tool(title="Delete exercise entry", annotations=CHANGES_MFP)
async def fitness_delete_exercise(
    query: str,
    date: str | None = None,
    all_matches: bool = False,
    ctx: Context = None,
) -> dict:
    """Remove exercise-diary entries by name match (case-insensitive).

    query: text matched against logged exercise names. By default deletes
    exactly one entry, like fitness_delete_food: an exact name match wins;
    otherwise several matches raise an error listing the candidates, and no
    match raises an error listing what's actually logged. Of several identical
    rows (same name and columns), one is removed.
    all_matches: delete every entry whose name contains `query` — for
    cleaning up syncs that log one workout as several same-named rows
    (e.g. Garmin's "Aerobics, general"). Check fitness_get_exercise_entries
    first; a short query can match many entries.
    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        return exercise.delete_exercise(client, day, query, all_matches=all_matches)

    return await with_session(ctx, op)


@mcp.tool(title="Get daily note", annotations=READS_MFP)
async def fitness_get_note(date: str | None = None, ctx: Context = None) -> dict:
    """Read the MyFitnessPal daily diary note (the free-text 'Notes' box at the
    bottom of the day) straight from your account.

    date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        body = notes.get_note(client, day)
        store.set_note(day.isoformat(), body)
        return {"day": day.isoformat(), "note": body}

    return await with_session(ctx, op)


@mcp.tool(title="Write daily note", annotations=CHANGES_MFP)
async def fitness_log_note(
    text: str, date: str | None = None, append: bool = False, ctx: Context = None
) -> dict:
    """Write the MyFitnessPal daily diary note (the free-text 'Notes' box at the
    bottom of the day). This is your real MFP note, synced to your account —
    distinct from the local-only fitness_log_feel.

    text: the note body. append: add to the existing note on a new line instead
    of replacing it. date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)

    def op(store, client):
        result = notes.push_note(client, day, text, append=append)
        store.set_note(day.isoformat(), result["note"])
        return {"ok": True, **result}

    return await with_session(ctx, op)


@mcp.tool(title="Save feel note", annotations=SETS_LOCAL)
def fitness_log_feel(
    note: str | None = None, rating: int | None = None, date: str | None = None
) -> dict:
    """Save a 'how I feel today' note. Stored locally only — never sent to
    MyFitnessPal.

    rating: optional 1-5. date: YYYY-MM-DD (default: today).
    """
    day = parse_day(date)
    return get_store().set_feel(day.isoformat(), note, rating)


@mcp.tool(title="Get metric trend", annotations=READS_MFP)
async def fitness_get_trends(
    metric: str, start: str | None = None, end: str | None = None, ctx: Context = None
) -> dict:
    """A single metric over a date range, for charts/analysis.

    metric: weight | calories_in | protein | carbs | fat.
    start/end: YYYY-MM-DD (default: last 30 days).
    Returns {metric, points: [{day, value}, ...]} with nulls omitted.
    """
    trend_column(metric)
    start_day, end_day = parse_range(start, end)

    def op(store, client):
        sync.poll(store, client)
        return {
            "metric": metric,
            "points": store.trend(metric, start_day.isoformat(), end_day.isoformat()),
        }

    return await with_session(ctx, op)


@mcp.tool(title="Export date range", annotations=READS_MFP)
async def fitness_bulk_export(
    start: str | None = None,
    end: str | None = None,
    sync_first: bool = False,
    ctx: Context = None,
) -> dict:
    """Export a whole date range at once for analysis: per-day nutrition
    totals, goals and remaining, food entries with macros, the MyFitnessPal
    daily note, and local feel notes. Read-only.

    start/end: YYYY-MM-DD (default: last 30 days ending today).
    sync_first: gap-fill from MyFitnessPal before exporting. Off by default so
    large historical exports stay fast on cached data.
    """
    start_day, end_day = parse_range(start, end)

    def op():
        store = get_store()
        if sync_first:
            sync.backfill(store, mfp_client.get_client(), start_day, end_day)
        days = store.export_range(start_day.isoformat(), end_day.isoformat())
        return {
            "start": start_day.isoformat(),
            "end": end_day.isoformat(),
            "count": len(days),
            "days": days,
        }

    return await run_with_refresh(ctx, op)
