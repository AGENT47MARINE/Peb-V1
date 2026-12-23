FROM postgis/postgis:17-3.5

RUN apt-get update \
    && apt-get install -y postgresql-17-pgvector \
    && rm -rf /var/lib/apt/lists/*

# Runs once, on an empty data volume, after the image's own PostGIS setup.
COPY init.sql /docker-entrypoint-initdb.d/20-pebblin-test.sql
