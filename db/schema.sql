-- =============================================================================
-- Food Recipe Search DB  —  PostgreSQL schema
-- Source: Food.com Recipes and User Interactions (Kaggle)
--   RAW_recipes.csv              (231,637 rows)
--   RAW_interactions.csv         (1,132,367 rows)
--   PP_recipes.csv               (178,265 rows)
--   PP_users.csv                 (25,076 rows)
--   ingr_map.pkl                 (11,659 rows)
--   interactions_{train,test,validation}.csv
--
-- Target: PostgreSQL 14+ (uses JSONB, GENERATED ... AS IDENTITY, tsvector
--         + GIN full-text indexes, native CHECK constraints).
-- Run order: this file creates the database, tables, indexes, and FKs.
-- After running this, execute the Python loaders in db/load_*.py.
--
-- Note: `user` is a reserved word in Postgres, so the User table is named
-- `app_user` here. Everywhere else in the project the name is identical.
-- =============================================================================

-- Drop and recreate the database for an idempotent dev workflow.
-- Connect to a different DB (e.g. `postgres`) before running this file:
--     psql -U postgres -d postgres -f db/schema.sql
--
-- Requires: the role `food_app` already exists. See Step 3 of SETUP_GUIDE.md:
--   CREATE ROLE food_app WITH LOGIN PASSWORD '...';
DROP DATABASE IF EXISTS food_recipe_db;
CREATE DATABASE food_recipe_db
  WITH OWNER food_app
       ENCODING 'UTF8' LC_COLLATE 'C' LC_CTYPE 'C' TEMPLATE template0;

\connect food_recipe_db

-- Make food_app the owner of the public schema too, so it can CREATE TABLE
-- there without further GRANTs.
ALTER SCHEMA public OWNER TO food_app;

-- Become food_app for the rest of the file. Every table/index/sequence
-- created below will be owned by food_app, so the application loaders can
-- INSERT without needing a separate GRANT step.
SET ROLE food_app;

BEGIN;

-- -----------------------------------------------------------------------------
-- Core entity: app_user
-- Union of every user_id seen in RAW_interactions (reviewer) and every
-- contributor_id seen in RAW_recipes. Flags record which role(s) they play.
-- user_id values in the source reach ~2×10^9, so BIGINT.
-- -----------------------------------------------------------------------------
CREATE TABLE app_user (
    user_id         BIGINT       NOT NULL PRIMARY KEY,
    is_contributor  BOOLEAN      NOT NULL DEFAULT FALSE,
    is_reviewer     BOOLEAN      NOT NULL DEFAULT FALSE,
    first_seen      DATE         NULL
);
CREATE INDEX idx_user_contributor ON app_user (is_contributor);
CREATE INDEX idx_user_reviewer    ON app_user (is_reviewer);

-- -----------------------------------------------------------------------------
-- Core entity: Recipe
-- recipe_id (source `id`) max is 537716 → INTEGER is fine.
-- `minutes` has a sentinel outlier (INT_MAX); loader maps absurd values to NULL.
-- `nutrition` is extracted into the Nutrition table (1:1).
-- `steps` is exploded into recipe_step. Tags/Ingredients go to bridge tables.
-- -----------------------------------------------------------------------------
CREATE TABLE recipe (
    recipe_id       INTEGER      NOT NULL PRIMARY KEY,
    name            VARCHAR(255) NOT NULL,
    contributor_id  BIGINT       NOT NULL
        REFERENCES app_user(user_id)
        ON UPDATE CASCADE ON DELETE RESTRICT,
    submitted       DATE         NOT NULL,
    minutes         INTEGER      NULL CHECK (minutes IS NULL OR minutes >= 0),
    n_steps         SMALLINT     NOT NULL DEFAULT 0,
    n_ingredients   SMALLINT     NOT NULL DEFAULT 0,
    description     TEXT         NULL
);
CREATE INDEX idx_recipe_contributor ON recipe (contributor_id);
CREATE INDEX idx_recipe_submitted   ON recipe (submitted);
CREATE INDEX idx_recipe_minutes     ON recipe (minutes);

-- Full-text search over name+description. Postgres uses tsvector + GIN.
CREATE INDEX ft_recipe_name_desc
    ON recipe
    USING GIN (to_tsvector('english',
        coalesce(name, '') || ' ' || coalesce(description, '')));

-- -----------------------------------------------------------------------------
-- Nutrition (1:1 with Recipe). Source column `nutrition` is a Python-repr list
-- of 7 floats in the order: calories, total_fat, sugar, sodium, protein,
-- saturated_fat, carbohydrates.
-- -----------------------------------------------------------------------------
CREATE TABLE nutrition (
    recipe_id       INTEGER      NOT NULL PRIMARY KEY
        REFERENCES recipe(recipe_id) ON UPDATE CASCADE ON DELETE CASCADE,
    calories        NUMERIC(10,2) NULL,
    total_fat       NUMERIC(8,2)  NULL,   -- PDV
    sugar           NUMERIC(8,2)  NULL,   -- PDV
    sodium          NUMERIC(8,2)  NULL,   -- PDV
    protein         NUMERIC(8,2)  NULL,   -- PDV
    saturated_fat   NUMERIC(8,2)  NULL,   -- PDV
    carbohydrates   NUMERIC(8,2)  NULL    -- PDV
);

-- -----------------------------------------------------------------------------
-- Ingredient — distinct ingredient names from RAW_recipes.ingredients list.
-- (Separate from the Kaggle ingr_map normalization, which lives in
-- ingredient_map / ingredient_normalized below.)
-- -----------------------------------------------------------------------------
CREATE TABLE ingredient (
    ingredient_id    INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ingredient_name  VARCHAR(200) NOT NULL UNIQUE
);

-- M:N Recipe ↔ Ingredient
CREATE TABLE recipe_ingredient (
    recipe_id       INTEGER NOT NULL
        REFERENCES recipe(recipe_id) ON UPDATE CASCADE ON DELETE CASCADE,
    ingredient_id   INTEGER NOT NULL
        REFERENCES ingredient(ingredient_id) ON UPDATE CASCADE ON DELETE RESTRICT,
    PRIMARY KEY (recipe_id, ingredient_id)
);
CREATE INDEX idx_ri_ingredient ON recipe_ingredient (ingredient_id);

-- -----------------------------------------------------------------------------
-- Tag — all recipe tags from RAW_recipes.tags. Tags that correspond to
-- dietary categories (e.g., vegetarian, gluten-free, dairy-free, vegan,
-- low-sodium, low-carb, low-fat, etc.) are flagged with is_dietary so the UI
-- can populate dietary-filter checkboxes directly from this table.
-- -----------------------------------------------------------------------------
CREATE TABLE tag (
    tag_id      INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tag_name    VARCHAR(100) NOT NULL UNIQUE,
    is_dietary  BOOLEAN      NOT NULL DEFAULT FALSE
);
CREATE INDEX idx_tag_dietary ON tag (is_dietary);

-- M:N Recipe ↔ Tag
CREATE TABLE recipe_tag (
    recipe_id   INTEGER NOT NULL
        REFERENCES recipe(recipe_id) ON UPDATE CASCADE ON DELETE CASCADE,
    tag_id      INTEGER NOT NULL
        REFERENCES tag(tag_id) ON UPDATE CASCADE ON DELETE RESTRICT,
    PRIMARY KEY (recipe_id, tag_id)
);
CREATE INDEX idx_rt_tag ON recipe_tag (tag_id);

-- -----------------------------------------------------------------------------
-- recipe_step — exploded from RAW_recipes.steps (Python-repr list of strings).
-- One row per step; step_number is 1-indexed.
-- -----------------------------------------------------------------------------
CREATE TABLE recipe_step (
    recipe_id    INTEGER  NOT NULL
        REFERENCES recipe(recipe_id) ON UPDATE CASCADE ON DELETE CASCADE,
    step_number  SMALLINT NOT NULL,
    instruction  TEXT     NOT NULL,
    PRIMARY KEY (recipe_id, step_number)
);

-- -----------------------------------------------------------------------------
-- Review — weak entity, keyed by (user_id, recipe_id). RAW_interactions has
-- no duplicate (user, recipe) pairs, so a composite PK is safe and avoids a
-- surrogate key. rating is 0..5 (0 = no star in source).
-- -----------------------------------------------------------------------------
CREATE TABLE review (
    user_id         BIGINT   NOT NULL
        REFERENCES app_user(user_id) ON UPDATE CASCADE ON DELETE CASCADE,
    recipe_id       INTEGER  NOT NULL
        REFERENCES recipe(recipe_id) ON UPDATE CASCADE ON DELETE CASCADE,
    date_submitted  DATE     NOT NULL,
    rating          SMALLINT NOT NULL CHECK (rating BETWEEN 0 AND 5),
    review          TEXT     NULL,
    PRIMARY KEY (user_id, recipe_id)
);
CREATE INDEX idx_review_recipe    ON review (recipe_id);
CREATE INDEX idx_review_submitted ON review (date_submitted);

-- =============================================================================
-- Preprocessed / ML-support layer
-- These tables mirror the Kaggle "PP_*" and ingr_map files. They coexist with
-- the normalized core and are useful for model training, tokenized search, and
-- reproducing published recommender experiments.
-- =============================================================================

-- -----------------------------------------------------------------------------
-- ingredient_normalized — 8,023 canonical ingredient buckets (ingr_map.id →
-- ingr_map.replaced). Used as the vocabulary for pp_recipe.ingredient_ids.
-- -----------------------------------------------------------------------------
CREATE TABLE ingredient_normalized (
    norm_id         INTEGER       NOT NULL PRIMARY KEY,        -- ingr_map.id
    canonical_name  VARCHAR(255)  NOT NULL UNIQUE,             -- ingr_map.replaced
    occurrence_ct   INTEGER       NOT NULL                     -- ingr_map.count
);

-- Raw-phrase → normalized-id mapping (11,659 rows in ingr_map.pkl).
CREATE TABLE ingredient_map (
    map_id       INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    raw_ingr     VARCHAR(512) NOT NULL,
    raw_words    SMALLINT     NOT NULL,
    processed    VARCHAR(512) NOT NULL,
    len_proc     SMALLINT     NOT NULL,
    norm_id      INTEGER      NOT NULL
        REFERENCES ingredient_normalized(norm_id)
        ON UPDATE CASCADE ON DELETE RESTRICT
);
CREATE INDEX idx_map_raw       ON ingredient_map (raw_ingr);
CREATE INDEX idx_map_processed ON ingredient_map (processed);

-- -----------------------------------------------------------------------------
-- pp_recipe — tokenized / preprocessed version of Recipe (178,265 rows).
-- The `i` column is the 0-based row index used by the published models.
-- Token lists are stored as JSONB arrays.
-- -----------------------------------------------------------------------------
CREATE TABLE pp_recipe (
    recipe_id          INTEGER  NOT NULL PRIMARY KEY
        REFERENCES recipe(recipe_id) ON UPDATE CASCADE ON DELETE CASCADE,
    i                  INTEGER  NOT NULL UNIQUE,
    name_tokens        JSONB    NOT NULL,
    ingredient_tokens  JSONB    NOT NULL,    -- nested array
    steps_tokens       JSONB    NOT NULL,
    techniques         JSONB    NOT NULL,    -- 58-length binary array
    calorie_level      SMALLINT NOT NULL CHECK (calorie_level IN (0,1,2)),
    ingredient_ids     JSONB    NOT NULL     -- ref: ingredient_normalized.norm_id
);

-- -----------------------------------------------------------------------------
-- pp_user — 25,076 users tracked for the recommender splits (PP_users.csv).
-- `u` is the small remapped id (0..25075). user_id is resolved from
-- interactions_{train,test,validation}.csv at load time.
-- -----------------------------------------------------------------------------
CREATE TABLE pp_user (
    u           INTEGER  NOT NULL PRIMARY KEY,
    user_id     BIGINT   NULL UNIQUE
        REFERENCES app_user(user_id) ON UPDATE CASCADE ON DELETE SET NULL,
    techniques  JSONB    NOT NULL,    -- 58-length int list
    items       JSONB    NOT NULL,    -- list of `i` values
    n_items     INTEGER  NOT NULL,
    ratings     JSONB    NOT NULL,    -- list of floats (same length)
    n_ratings   INTEGER  NOT NULL
);

-- -----------------------------------------------------------------------------
-- interaction_split — records which split (train/test/validation) each
-- (user_id, recipe_id) interaction belongs to, plus the remapped (u,i) pair.
-- Source: interactions_{train,test,validation}.csv.
-- -----------------------------------------------------------------------------
CREATE TABLE interaction_split (
    user_id     BIGINT   NOT NULL
        REFERENCES app_user(user_id) ON UPDATE CASCADE ON DELETE CASCADE,
    recipe_id   INTEGER  NOT NULL
        REFERENCES recipe(recipe_id) ON UPDATE CASCADE ON DELETE CASCADE,
    split_name  VARCHAR(16) NOT NULL
        CHECK (split_name IN ('train','test','validation')),
    u           INTEGER  NOT NULL,
    i           INTEGER  NOT NULL,
    PRIMARY KEY (user_id, recipe_id)
);
CREATE INDEX idx_split_name ON interaction_split (split_name);
CREATE INDEX idx_split_u    ON interaction_split (u);
CREATE INDEX idx_split_i    ON interaction_split (i);

COMMIT;

-- Drop back to the connecting role (postgres) just for cleanliness.
RESET ROLE;

-- =============================================================================
-- End of schema.sql
-- =============================================================================
