import duckdb
import pytest

from cmprp.schema import create_tables

TABLES = ["opportunities", "requirements", "states", "federal_caps", "evidence"]


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    create_tables(c)
    return c


def test_creates_five_tables(conn):
    names = {r[0] for r in conn.execute("SHOW TABLES").fetchall()}
    assert names == set(TABLES)


def test_run_twice_on_fresh_database():
    c = duckdb.connect(":memory:")
    create_tables(c)
    create_tables(c)
    assert len(c.execute("SHOW TABLES").fetchall()) == 5


def test_empty_tables_after_create(conn):
    for t in TABLES:
        assert conn.execute(f"SELECT count(*) FROM {t}").fetchone() == (0,)


def insert_opp(conn, **over):
    row = {"opportunity_id": "o1", "state_abb": "KY", "status": "open"}
    row.update(over)
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    conn.execute(
        f"INSERT INTO opportunities ({cols}) VALUES ({marks})", list(row.values())
    )


def test_valid_opportunity_inserts(conn):
    insert_opp(
        conn,
        eligible_applicants=["nursing_facility", "qio"],
        intake_type="rolling",
        funding_basis="group",
        application_method="online",
        funding_max="12345.67",
    )
    assert conn.execute("SELECT count(*) FROM opportunities").fetchone() == (1,)


def test_status_pending_rejected(conn):
    with pytest.raises(duckdb.ConstraintException):
        insert_opp(conn, status="pending")


@pytest.mark.parametrize(
    "col,bad",
    [
        ("intake_type", "monthly"),
        ("open_date_basis", "guessed"),
        ("close_date_basis", "guessed"),
        ("funding_basis", "county"),
        ("funding_source", "invented"),
        ("application_method", "fax"),
        ("review_status", "approved"),
        ("state_abb", "ky"),
        ("state_abb", "KEN"),
        ("state_abb", "1?"),
        ("eligible_applicants", ["qio", None]),
        ("eligible_applicants", ["nonprofit", "bogus"]),
    ],
)
def test_opportunity_vocab_rejected(conn, col, bad):
    with pytest.raises(duckdb.ConstraintException):
        insert_opp(conn, **{col: bad})


def test_close_before_open_is_not_rejected(conn):
    insert_opp(conn, open_date="2026-06-01", close_date="2026-01-01")


def test_duplicate_primary_key_rejected(conn):
    insert_opp(conn)
    with pytest.raises(duckdb.ConstraintException):
        insert_opp(conn)


def test_requirements_checks(conn):
    q = "INSERT INTO requirements (requirement_id, state_abb, scope, kind) VALUES (?, ?, ?, ?)"
    conn.execute(q, ["r1", "US", "federal", "eligibility"])
    for args in (["r2", "US", "county", "eligibility"], ["r3", "US", "state", "bogus"]):
        with pytest.raises(duckdb.ConstraintException):
            conn.execute(q, args)
    with pytest.raises(duckdb.ConstraintException):
        conn.execute(q, ["r1", "US", "state", "other"])


def test_states_checks(conn):
    q = "INSERT INTO states (state_abb, fetch_status) VALUES (?, ?)"
    conn.execute(q, ["KY", "no_public_page"])
    with pytest.raises(duckdb.ConstraintException):
        conn.execute(q, ["OH", "pending"])
    with pytest.raises(duckdb.ConstraintException):
        conn.execute(q, ["Oh", "ok"])
    with pytest.raises(duckdb.ConstraintException):
        conn.execute(q, ["KY", "ok"])


def test_federal_caps_pk_and_decimal(conn):
    q = "INSERT INTO federal_caps (category, cap_per_facility_per_year) VALUES (?, ?)"
    conn.execute(q, ["c", "1000.50"])
    with pytest.raises(duckdb.ConstraintException):
        conn.execute(q, ["c", "1"])


def test_evidence_has_no_primary_key(conn):
    q = "INSERT INTO evidence (opportunity_id, field, quote) VALUES ('o1', 'title', 'q')"
    conn.execute(q)
    conn.execute(q)
    assert conn.execute("SELECT count(*) FROM evidence").fetchone() == (2,)
