# Internship-task

[Description](https://docs.google.com/document/d/1nbgHHTi-cqoDHgwICfiRUnYepspa-lMJGjguM1sMZjk)

## Run locally with Docker Compose

With Docker and the Compose plugin installed, run the following commands from the project directory. If you already have a `.env` file, keep it and add the Compose settings from `.env.example`.

```sh
test -f .env || cp .env.example .env
docker compose up --build
```

Compose reads `API_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD` from `.env` and uses the example values by default. `DATABASE_URL` in `.env` configures the app when you run it directly on the host. PostgreSQL uses the `POSTGRES_*` values when it initializes a new volume. If you already have a database volume, use its existing database name and credentials.

Compose starts PostgreSQL, runs Alembic in the `migrate` service, and starts the API after the migrations succeed. Open [the API docs](http://localhost:7999/docs) or run `curl http://localhost:7999/users` to check the database connection.

Run `docker compose logs migrate` to see migration output. To start the stack in the background and wait for the API to pass its database health check, run `docker compose up --build -d --wait`.

Run `docker compose down` to stop and remove the containers. PostgreSQL data persists in the `postgres_data` volume.
