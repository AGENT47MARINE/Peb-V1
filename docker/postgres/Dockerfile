FROM postgis/postgis:17-3.5

# The base is Debian bullseye, which apt.postgresql.org no longer serves; the
# official archive still does, signed with the same key.
RUN sed -i 's|http://apt.postgresql.org/|https://apt-archive.postgresql.org/|' /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y postgresql-17-pgvector \
    && rm -rf /var/lib/apt/lists/*

# Runs once, on an empty data volume, after the image's own PostGIS setup.
COPY init.sql /docker-entrypoint-initdb.d/20-pebblin-test.sql
