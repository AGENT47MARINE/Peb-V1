-- The 18+ rule needs the exact date (amendment A30). `birth_year` stays readable, now derived.
ALTER TABLE users ADD COLUMN birth_date date;
ALTER TABLE users DROP COLUMN birth_year;
ALTER TABLE users ADD COLUMN birth_year int
    GENERATED ALWAYS AS (extract(year FROM birth_date)::int) STORED;
