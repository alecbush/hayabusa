"""FastAPI: the SQLAlchemy async ORM on asyncpg (default) or bare asyncpg (RAW=1)."""
import os
from random import randint

from fastapi import FastAPI

from common import N_ITEMS, POOL, db_many, db_one, db_update

app = FastAPI()

if os.environ.get("RAW") == "1":
    app.get("/db/one")(db_one)
    app.get("/db/many")(db_many)
    app.get("/db/update")(db_update)
else:
    from sqlalchemy import select, update
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

    engine = create_async_engine("postgresql+asyncpg://postgres@127.0.0.1:5433/postgres", pool_size=POOL,
                                 max_overflow=0, connect_args={"ssl": False})

    class Base(DeclarativeBase):
        pass

    class Item(Base):
        __tablename__ = "bench_items"
        id: Mapped[int] = mapped_column(primary_key=True)
        name: Mapped[str]
        price: Mapped[int]

    def as_dict(o):
        return {"id": o.id, "name": o.name, "price": o.price}

    @app.get("/db/one")
    async def one():
        async with AsyncSession(engine) as s:
            return as_dict(await s.get(Item, randint(1, N_ITEMS)))

    @app.get("/db/many")
    async def many():
        async with AsyncSession(engine) as s:
            q = select(Item).where(Item.id >= randint(1, N_ITEMS - 20)).order_by(Item.id).limit(20)
            return [as_dict(o) for o in await s.scalars(q)]

    @app.get("/db/update")
    async def update_():
        async with AsyncSession(engine) as s:
            r = await s.execute(update(Item).where(Item.id == randint(1, N_ITEMS)).values(price=randint(1, 1000)))
            await s.commit()
            return {"updated": r.rowcount}
