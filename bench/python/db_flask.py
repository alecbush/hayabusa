"""Flask with the SQLAlchemy ORM on psycopg 3."""
from random import randint

from flask import Flask, jsonify
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from common import N_ITEMS, POOL

engine = create_engine("postgresql+psycopg://postgres@127.0.0.1:5433/postgres?sslmode=disable",
                       pool_size=POOL, max_overflow=0)


class Base(DeclarativeBase):
    pass


class Item(Base):
    __tablename__ = "bench_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    price: Mapped[int]


def as_dict(o):
    return {"id": o.id, "name": o.name, "price": o.price}


app = Flask(__name__)


@app.get("/db/one")
def one():
    with Session(engine) as s:
        return jsonify(as_dict(s.get(Item, randint(1, N_ITEMS))))


@app.get("/db/many")
def many():
    with Session(engine) as s:
        q = select(Item).where(Item.id >= randint(1, N_ITEMS - 20)).order_by(Item.id).limit(20)
        return jsonify([as_dict(o) for o in s.scalars(q)])


@app.get("/db/update")
def update_():
    with Session(engine) as s:
        n = s.execute(update(Item).where(Item.id == randint(1, N_ITEMS)).values(price=randint(1, 1000))).rowcount
        s.commit()
        return jsonify({"updated": n})
