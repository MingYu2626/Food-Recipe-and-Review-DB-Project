"""
HTTP routes for the Food Recipe Search app.

The ingredient "list" (the user's selected ingredients to search by) is
held in Flask's signed-cookie session under `session["cart"]` as a list
of ingredient_id ints.
"""
from __future__ import annotations

from typing import Iterable

from flask import (
    Flask, abort, flash, redirect, render_template, request, session, url_for,
)

from . import queries as Q


# ---------------------------------------------------------------------------
# Cart helpers (session-backed ingredient list)
# ---------------------------------------------------------------------------
CART_KEY = "cart"


def _cart() -> list[int]:
    return [int(x) for x in session.get(CART_KEY, [])]


def _save_cart(items: Iterable[int]) -> None:
    # de-dupe while preserving order
    seen: set[int] = set()
    out: list[int] = []
    for x in items:
        x = int(x)
        if x not in seen:
            seen.add(x)
            out.append(x)
    session[CART_KEY] = out
    session.modified = True


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------
def register(app: Flask) -> None:

    # Make the cart available to every template (size + items).
    @app.context_processor
    def inject_cart():
        cart_ids = _cart()
        cart_items = Q.get_ingredients_by_ids(cart_ids) if cart_ids else []
        return {"cart_items": cart_items, "cart_size": len(cart_items)}

    # ---- Home -----------------------------------------------------------
    @app.route("/")
    def home():
        # Cheap landing snippets so the home page looks alive.
        popular = Q.popular_recipes(min_reviews=50, limit=8)
        dietary = Q.list_dietary_tags()[:12]
        return render_template("index.html",
                               popular=popular, dietary=dietary)

    # ---- Ingredient picker + cart ---------------------------------------
    @app.route("/ingredients")
    def ingredients():
        q = (request.args.get("q") or "").strip()
        items = Q.list_ingredients(q=q if q else None, limit=200)
        return render_template("ingredients.html", items=items, q=q)

    @app.post("/ingredients/add")
    def ingredients_add():
        try:
            iid = int(request.form["ingredient_id"])
        except (KeyError, ValueError):
            abort(400)
        cart = _cart()
        cart.append(iid)
        _save_cart(cart)
        # Stay on the page they came from (the ingredient browser by
        # default), but bounce to /search if they explicitly came from
        # the cart bar.
        next_url = request.form.get("next") or url_for("ingredients",
                                                      q=request.form.get("q") or "")
        return redirect(next_url)

    @app.post("/ingredients/remove")
    def ingredients_remove():
        try:
            iid = int(request.form["ingredient_id"])
        except (KeyError, ValueError):
            abort(400)
        _save_cart([x for x in _cart() if x != iid])
        return redirect(request.form.get("next") or url_for("ingredients"))

    @app.post("/ingredients/clear")
    def ingredients_clear():
        session.pop(CART_KEY, None)
        return redirect(request.form.get("next") or url_for("ingredients"))

    # ---- Search ---------------------------------------------------------
    @app.route("/search")
    def search():
        title = (request.args.get("q") or "").strip()
        max_minutes = request.args.get("max_minutes", type=int)
        sort = request.args.get("sort", "name")
        page = max(1, request.args.get("page", default=1, type=int))

        # Tag IDs come in via repeated `tag` query params (checkboxes).
        try:
            tag_ids = [int(t) for t in request.args.getlist("tag")]
        except ValueError:
            tag_ids = []

        # Ingredient IDs: from the session cart (never from URL —
        # that would let people forge huge OR clauses).
        ingredient_ids = _cart() or None

        rows, total = Q.search_recipes(
            title=title or None,
            max_minutes=max_minutes,
            tag_ids=tag_ids or None,
            ingredient_ids=ingredient_ids,
            sort=sort,
            page=page,
            per_page=25,
        )

        dietary_tags = Q.list_dietary_tags()
        return render_template(
            "results.html",
            rows=rows,
            total=total,
            page=page,
            per_page=25,
            title=title,
            max_minutes=max_minutes,
            sort=sort,
            tag_ids=tag_ids,
            dietary_tags=dietary_tags,
        )

    # ---- Popular --------------------------------------------------------
    @app.route("/popular")
    def popular():
        min_reviews = request.args.get("min_reviews", default=20, type=int)
        rows = Q.popular_recipes(min_reviews=min_reviews, limit=50)
        return render_template("popular.html",
                               rows=rows, min_reviews=min_reviews)

    # ---- Recipe detail --------------------------------------------------
    @app.route("/recipe/<int:recipe_id>")
    def recipe(recipe_id: int):
        r = Q.recipe_detail(recipe_id)
        if not r:
            abort(404)
        ctx = {
            "r":            r,
            "ingredients":  Q.recipe_ingredients(recipe_id),
            "tags":         Q.recipe_tags(recipe_id),
            "steps":        Q.recipe_steps(recipe_id),
            "review_stats": Q.recipe_review_summary(recipe_id),
            "reviews":      Q.recipe_reviews(recipe_id, limit=25),
        }
        return render_template("recipe.html", **ctx)

    # ---- Errors ---------------------------------------------------------
    @app.errorhandler(404)
    def _404(_):
        return render_template("error.html",
                               code=404, message="Recipe not found."), 404

    @app.errorhandler(500)
    def _500(_):
        return render_template("error.html",
                               code=500, message="Server error."), 500
