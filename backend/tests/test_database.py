from sqlalchemy import QueuePool
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from backend import tables
from backend.database import CONNECTIONS, database_name, engine, postgres_engine


def test_money_keeps_its_cents_on_postgres():
    for table in tables.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=postgresql.dialect()))
        assert " REAL" not in ddl, table.name
        assert " FLOAT" not in ddl, table.name


def test_database_url_chooses_postgres(monkeypatch):
    url = "postgresql://user:secret@pooler.example.com:5432/postgres"
    monkeypatch.setenv("DATABASE_URL", url)
    chosen = engine()
    assert chosen is postgres_engine(url)
    assert chosen.dialect.driver == "psycopg"
    assert isinstance(chosen.pool, QueuePool)
    assert chosen.pool.size() == CONNECTIONS
    assert database_name() == "Supabase"


def test_an_empty_database_url_means_sqlite(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    assert engine().dialect.name == "sqlite"
