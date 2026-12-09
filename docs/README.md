# Hayabusa documentation

Hayabusa (隼, the peregrine falcon) is a fast, fully synchronous Python web framework with no dependencies and an optional Rust core.

## Start here

- [Getting started](getting-started.md): install, hello world, project layout
- [Concurrency](concurrency.md): workers, inline handlers and `@threaded`. Read this before writing a real app.

## Building an app

- [Routing](routing.md): routes, parameters, sub-apps, middleware, errors
- [Requests and responses](requests-and-responses.md): the context `c`, forms, uploads, cookies, streaming, static files
- [Schemas](schemas.md): typed validation of request data and of responses
- [Templates](templates.md): HTML templates with layouts
- [ORM](orm.md): models, queries, relations, transactions, raw SQL
- [Migrations](migrations.md): schema and data changes in numbered files, per database, with or without the ORM
- [Middleware](middleware.md): security headers, CSRF, sessions, CORS
- [WebSockets](websockets.md): live connections and publish/subscribe across workers
- [Testing](testing.md): in-process requests

## Running it

- [Deployment](deployment.md): configuration, health checks, shutdown, Docker, systemd, reverse proxies, platforms
- [The Rust core](rust-core.md): an optional extension that makes the server faster
- [API reference](../hayabusa/skill/api-core.md) ([ORM](../hayabusa/skill/api-orm.md), [schemas, templates, middleware](../hayabusa/skill/api-schema-templates-middleware.md)): every public name, written for people and coding agents. `hayabusa skill` installs it with [SKILL.md](../hayabusa/skill/SKILL.md) in `.claude/skills/hayabusa` of a project.
- [Benchmarks](benchmarks.md): HTTP, PostgreSQL and WebSocket numbers against other Python frameworks, and how to reproduce them
