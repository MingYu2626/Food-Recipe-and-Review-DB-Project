"""
SQL query layer for the Food Recipe Search app.

Each function takes simple Python args, runs a parameterized query
through `app.query()`, and returns dict rows. Routes consume these
without knowing any SQL.

All filters in `search_recipes` are optional and combine with AND.
"""
from __future__ import annotations

from typing import Iterable

from . import query


# ---------------------------------------------------------------------------
# Ingredient picker
# ---------------------------------------------------------------------------
def list_ingredients(q: str | None = None, limit: int = 200) -> list[dict]:
    """Browse ingredients, optionally filtered by substring match."""
    if q:
        return query(
            """
            SELECT i.ingredient_id,
                   i.ingredient_name,
                   COUNT(ri.recipe_id) AS recipe_count
            FROM ingredient i
            LEFT JOIN recipe_ingredient ri
                   ON ri.ingredient_id = i.ingredient_id
            WHERE i.ingredient_name ILIKE %s
            GROUP BY i.ingredient_id, i.ingredient_name
            ORDER BY recipe_count DESC, i.ingredient_name
            LIMIT %s
            """,
            (f"%{q}%", limit),
        )
    return query(
        """
        SELECT i.ingredient_id,
               i.ingredient_name,
               COUNT(ri.recipe_id) AS recipe_count
        FROM ingredient i
        LEFT JOIN recipe_ingredient ri
               ON ri.ingredient_id = i.ingredient_id
        GROUP BY i.ingredient_id, i.ingredient_name
        ORDER BY recipe_count DESC, i.ingredient_name
        LIMIT %s
        """,
        (limit,),
    )


def get_ingredients_by_ids(ids: Iterable[int]) -> list[dict]:
    """Look up ingredient rows by id (preserves the order in `ids`)."""
    ids = list(ids)
    if not ids:
        return []
    rows = query(
        "SELECT ingredient_id, ingredient_name FROM ingredient "
        "WHERE ingredient_id = ANY(%s)",
        (ids,),
    )
    by_id = {r["ingredient_id"]: r for r in rows}
    return [by_id[i] for i in ids if i in by_id]


# ---------------------------------------------------------------------------
# Tag picker
# ---------------------------------------------------------------------------
def list_dietary_tags() -> list[dict]:
    """Tags flagged is_dietary=TRUE — populates the dietary checkboxes."""
    return query(
        """
        SELECT t.tag_id, t.tag_name, COUNT(rt.recipe_id) AS recipe_count
        FROM tag t
        LEFT JOIN recipe_tag rt ON rt.tag_id = t.tag_id
        WHERE t.is_dietary = TRUE
        GROUP BY t.tag_id, t.tag_name
        ORDER BY recipe_count DESC, t.tag_name
        """
    )


def list_all_tags(q: str | None = None, limit: int = 200) -> list[dict]:
    """All tags, optional substring filter; for the general filter UI."""
    if q:
        return query(
            """
            SELECT t.tag_id, t.tag_name, t.is_dietary,
                   COUNT(rt.recipe_id) AS recipe_count
            FROM tag t
            LEFT JOIN recipe_tag rt ON rt.tag_id = t.tag_id
            WHERE t.tag_name ILIKE %s
            GROUP BY t.tag_id, t.tag_name, t.is_dietary
            ORDER BY recipe_count DESC, t.tag_name
            LIMIT %s
            """,
            (f"%{q}%", limit),
        )
    return query(
        """
        SELECT t.tag_id, t.tag_name, t.is_dietary,
               COUNT(rt.recipe_id) AS recipe_count
        FROM tag t
        LEFT JOIN recipe_tag rt ON rt.tag_id = t.tag_id
        GROUP BY t.tag_id, t.tag_name, t.is_dietary
        ORDER BY recipe_count DESC, t.tag_name
        LIMIT %s
        """,
        (limit,),
    )


# ---------------------------------------------------------------------------
# Recipe search (combined filters)
# ---------------------------------------------------------------------------
def search_recipes(
    title: str | None = None,
    max_minutes: int | None = None,
    tag_ids: list[int] | None = None,
    ingredient_ids: list[int] | None = None,
    sort: str = "name",
    page: int = 1,
    per_page: int = 25,
) -> tuple[list[dict], int]:
    """
    Run a combined filter search and return (rows, total_count).

    Filters all combine with AND. `ingredient_ids` requires the recipe to
    contain ALL of the listed ingredients (count-based intersection).
    `tag_ids` requires the recipe to have ALL listed tags.
    """
    where = []
    params: list = []
    joins = ""

    if title:
        # Use the GIN/tsvector full-text index over (name, description).
        where.append(
            "to_tsvector('english', coalesce(r.name,'') || ' ' || "
            "coalesce(r.description,'')) @@ plainto_tsquery('english', %s)"
        )
        params.append(title)

    if max_minutes is not None:
        where.append("r.minutes IS NOT NULL AND r.minutes <= %s")
        params.append(max_minutes)

    if ingredient_ids:
        where.append(
            "r.recipe_id IN ("
            "  SELECT ri.recipe_id FROM recipe_ingredient ri"
            "  WHERE ri.ingredient_id = ANY(%s)"
            "  GROUP BY ri.recipe_id"
            "  HAVING COUNT(DISTINCT ri.ingredient_id) = %s"
            ")"
        )
        params.extend([list(ingredient_ids), len(set(ingredient_ids))])

    if tag_ids:
        where.append(
            "r.recipe_id IN ("
            "  SELECT rt.recipe_id FROM recipe_tag rt"
            "  WHERE rt.tag_id = ANY(%s)"
            "  GROUP BY rt.recipe_id"
            "  HAVING COUNT(DISTINCT rt.tag_id) = %s"
            ")"
        )
        params.extend([list(tag_ids), len(set(tag_ids))])

    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    # ------------------------------------------------------------------
    # Sorting
    # ------------------------------------------------------------------
    # "popularity" sort is expensive on large filter sets because we have
    # to aggregate review counts; allow it but warn devs in the docstring.
    sort_sql = {
        "name":       "r.name ASC",
        "newest":     "r.submitted DESC",
        "minutes":    "r.minutes ASC NULLS LAST",
        "popularity": "review_count DESC NULLS LAST, avg_rating DESC NULLS LAST",
    }.get(sort, "r.name ASC")

    if sort == "popularity":
        select_extra = (
            ", COALESCE(AVG(rv.rating)::numeric(4,2), 0) AS avg_rating, "
            "  COUNT(rv.user_id) AS review_count"
        )
        joins += " LEFT JOIN review rv ON rv.recipe_id = r.recipe_id"
        group_sql = ("GROUP BY r.recipe_id, r.name, r.minutes, r.n_steps, "
                     "r.n_ingredients, r.submitted")
    else:
        select_extra = ""
        group_sql = ""

    offset = max(0, (page - 1) * per_page)

    # Page of results
    sql = f"""
        SELECT r.recipe_id, r.name, r.minutes, r.n_steps, r.n_ingredients,
               r.submitted{select_extra}
        FROM recipe r
        {joins}
        {where_sql}
        {group_sql}
        ORDER BY {sort_sql}, r.recipe_id
        LIMIT %s OFFSET %s
    """
    rows = query(sql, params + [per_page, offset])

    # Total count (without pagination)
    count_sql = f"SELECT COUNT(*) AS n FROM recipe r {where_sql}"
    total = query(count_sql, params, fetch="one")["n"]

    return rows, int(total)


# ---------------------------------------------------------------------------
# Popular recipes (top-rated landing page)
# ---------------------------------------------------------------------------
def popular_recipes(min_reviews: int = 20, limit: int = 30) -> list[dict]:
    """Top recipes by avg rating, requiring at least `min_reviews` reviews."""
    return query(
        """
        SELECT r.recipe_id, r.name, r.minutes,
               ROUND(AVG(rv.rating)::numeric, 2) AS avg_rating,
               COUNT(rv.user_id) AS review_count
        FROM recipe r
        JOIN review rv ON rv.recipe_id = r.recipe_id
        GROUP BY r.recipe_id, r.name, r.minutes
        HAVING COUNT(rv.user_id) >= %s
        ORDER BY avg_rating DESC, review_count DESC
        LIMIT %s
        """,
        (min_reviews, limit),
    )


# ---------------------------------------------------------------------------
# Recipe detail (everything about one recipe)
# ---------------------------------------------------------------------------
def recipe_detail(recipe_id: int) -> dict | None:
    """Return the recipe row plus 1:1 nutrition. None if not found."""
    return query(
        """
        SELECT r.recipe_id, r.name, r.description, r.contributor_id,
               r.submitted, r.minutes, r.n_steps, r.n_ingredients,
               n.calories, n.total_fat, n.sugar, n.sodium, n.protein,
               n.saturated_fat, n.carbohydrates
        FROM recipe r
        LEFT JOIN nutrition n ON n.recipe_id = r.recipe_id
        WHERE r.recipe_id = %s
        """,
        (recipe_id,),
        fetch="one",
    )


def recipe_ingredients(recipe_id: int) -> list[dict]:
    return query(
        """
        SELECT i.ingredient_id, i.ingredient_name
        FROM recipe_ingredient ri
        JOIN ingredient i ON i.ingredient_id = ri.ingredient_id
        WHERE ri.recipe_id = %s
        ORDER BY i.ingredient_name
        """,
        (recipe_id,),
    )


def recipe_tags(recipe_id: int) -> list[dict]:
    return query(
        """
        SELECT t.tag_id, t.tag_name, t.is_dietary
        FROM recipe_tag rt
        JOIN tag t ON t.tag_id = rt.tag_id
        WHERE rt.recipe_id = %s
        ORDER BY t.is_dietary DESC, t.tag_name
        """,
        (recipe_id,),
    )


def recipe_steps(recipe_id: int) -> list[dict]:
    return query(
        """
        SELECT step_number, instruction
        FROM recipe_step
        WHERE recipe_id = %s
        ORDER BY step_number
        """,
        (recipe_id,),
    )


def recipe_review_summary(recipe_id: int) -> dict:
    """{avg_rating, review_count}; both 0 if no reviews."""
    row = query(
        """
        SELECT COUNT(*) AS review_count,
               COALESCE(ROUND(AVG(rating)::numeric, 2), 0) AS avg_rating
        FROM review
        WHERE recipe_id = %s
        """,
        (recipe_id,),
        fetch="one",
    )
    return row or {"review_count": 0, "avg_rating": 0}


def recipe_reviews(recipe_id: int, limit: int = 25,
                   offset: int = 0) -> list[dict]:
    return query(
        """
        SELECT user_id, rating, review, date_submitted
        FROM review
        WHERE recipe_id = %s
        ORDER BY date_submitted DESC, user_id
        LIMIT %s OFFSET %s
        """,
        (recipe_id, limit, offset),
    )
