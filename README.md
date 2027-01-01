# Internship-task

[Description](https://docs.google.com/document/d/1nbgHHTi-cqoDHgwICfiRUnYepspa-lMJGjguM1sMZjk)

## Run locally with Docker Compose

With Docker and the Compose plugin installed, run the following commands from the project directory. If you already have a `.env` file, keep it and add the Compose settings from `.env.example`.

```sh
test -f .env || cp .env.example .env
docker compose up --build
```

Compose reads `API_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD` from `.env` and uses the example values by default. `DATABASE_URL` in `.env` configures the app when you run it directly on the host. PostgreSQL uses the `POSTGRES_*` values when it initializes a new volume. If you already have a database volume, use its existing database name and credentials.

Compose starts PostgreSQL and Redis, runs Alembic in the `migrate` service, and starts the API, `reports-worker`, and `outbox-worker` after the migrations succeed. Open [the API docs](http://localhost:7999/docs) or run `curl http://localhost:7999/users` to check the database connection.

Run `docker compose logs migrate` to see migration output. To start the stack in the background and wait for the API to pass its database health check, run `docker compose up --build -d --wait`.

Run `docker compose down` to stop and remove the containers. PostgreSQL and Redis data persist in the `postgres_data` and `redis_data` volumes.

## Generate a report

```sh
curl -i -X POST http://localhost:7999/reports
curl 'http://localhost:7999/reports/<report-id>'
```

`POST /reports` returns `202 Accepted` with an `id` and a `Location` header. Poll that URL until the report reaches `SUCCESS` or `FAILED`. A successful report contains 52 UTC calendar weeks, newest first, including the current and any empty weeks. Each week runs Monday through Sunday. USD amounts are decimal strings.

Run `docker compose logs reports-worker` to see worker activity. Redis makes an unacknowledged job eligible for redelivery after 10 minutes of inactivity.

## Registration events and wallet recovery

`POST /users` returns `201` once all ten wallets are ready. If the user is saved and wallet creation fails, the response is `503` with the saved `detail.user_id`. Check the wallets with `GET /users?user_id=<id>`. A repeated registration with the same email returns `409`.

The outbox worker picks up committed events, including any that the API could not deliver. It retries failed handlers after 1, 2, 4, and 8 seconds and records the fifth failure in the `dead_letter` table. Run `docker compose logs outbox-worker` to inspect background delivery failures.
