"""Business logic for the loan service."""

from __future__ import annotations

import sqlite3
import uuid
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

import requests

from .models import Loan, Reservation

STATUS_EMPRESTADO = "EMPRESTADO"
STATUS_DEVOLVIDO = "DEVOLVIDO"

STATUS_RESERVA_PENDENTE = "PENDENTE"
STATUS_RESERVA_CANCELADA = "CANCELADA"

DEFAULT_LOAN_DAYS = 7

REQUIRED_FIELDS = ("nome_usuario", "livro_id")


def init_db(db_path: str) -> None:
    """Create the database schema if it does not exist."""
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS emprestimos (
                id TEXT PRIMARY KEY,
                nome_usuario TEXT NOT NULL,
                livro_id TEXT NOT NULL,
                livro_titulo TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                data_emprestimo TEXT NOT NULL DEFAULT '',
                data_prevista_devolucao TEXT NOT NULL DEFAULT '',
                data_devolucao TEXT NOT NULL DEFAULT ''
            )
            """)

        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(emprestimos)").fetchall()
        }

        missing_columns = {
            "livro_titulo": "TEXT NOT NULL DEFAULT ''",
            "data_emprestimo": "TEXT NOT NULL DEFAULT ''",
            "data_prevista_devolucao": "TEXT NOT NULL DEFAULT ''",
            "data_devolucao": "TEXT NOT NULL DEFAULT ''",
        }

        for column_name, column_definition in missing_columns.items():
            if column_name not in columns:
                conn.execute(
                    f"ALTER TABLE emprestimos ADD COLUMN {column_name} {column_definition}"
                )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS reservas (
                id TEXT PRIMARY KEY,
                nome_usuario TEXT NOT NULL,
                livro_id TEXT NOT NULL,
                livro_titulo TEXT NOT NULL,
                status TEXT NOT NULL,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """)

        conn.commit()


def _get_connection(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def validate_loan_payload(payload: Dict[str, Any]) -> Optional[str]:
    """Validate required loan fields."""
    for field in REQUIRED_FIELDS:
        value = payload.get(field)
        if value is None or str(value).strip() == "":
            return f"Campo obrigatorio ausente ou vazio: {field}"
    return None


def validate_reservation_payload(payload: Dict[str, Any]) -> Optional[str]:
    """Validate required reservation fields."""
    for field in REQUIRED_FIELDS:
        value = payload.get(field)
        if value is None or str(value).strip() == "":
            return f"Campo obrigatorio ausente ou vazio: {field}"
    return None


def _today_iso() -> str:
    """Return the current date in ISO format."""
    return date.today().isoformat()


def _validate_iso_date(value: str, field_name: str) -> str:
    """Validate a date in YYYY-MM-DD format."""
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(
            f"{field_name} invalida. Use o formato AAAA-MM-DD.") from exc
    return value


def _get_expected_return_date(payload: Dict[str, Any], loan_date: str) -> str:
    """Return the expected return date from payload or calculate a default date."""
    raw_value = str(payload.get("data_prevista_devolucao") or "").strip()

    if raw_value:
        expected_date = _validate_iso_date(
            raw_value, "Data prevista de devolucao")
    else:
        expected_date = (
            date.fromisoformat(loan_date) + timedelta(days=DEFAULT_LOAN_DAYS)
        ).isoformat()

    if date.fromisoformat(expected_date) < date.fromisoformat(loan_date):
        raise ValueError(
            "Data prevista de devolucao nao pode ser anterior a data do emprestimo."
        )

    return expected_date


def _row_to_loan(row: sqlite3.Row) -> Loan:
    return Loan(
        id=row["id"],
        nome_usuario=row["nome_usuario"],
        livro_id=row["livro_id"],
        livro_titulo=row["livro_titulo"],
        status=row["status"],
        data_emprestimo=row["data_emprestimo"],
        data_prevista_devolucao=row["data_prevista_devolucao"],
        data_devolucao=row["data_devolucao"],
    )


def _row_to_reservation(row: sqlite3.Row) -> Reservation:
    return Reservation(
        id=row["id"],
        nome_usuario=row["nome_usuario"],
        livro_id=row["livro_id"],
        livro_titulo=row["livro_titulo"],
        status=row["status"],
        criado_em=row["criado_em"],
    )


def list_loans(db_path: str) -> List[Loan]:
    """Return all loans."""
    with _get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM emprestimos ORDER BY id ASC").fetchall()
    return [_row_to_loan(row) for row in rows]


def list_open_loans(db_path: str) -> List[Loan]:
    """Return only loans that are currently open."""
    with _get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM emprestimos WHERE status = ? ORDER BY id ASC",
            (STATUS_EMPRESTADO,),
        ).fetchall()
    return [_row_to_loan(row) for row in rows]


def get_loan(db_path: str, loan_id: str) -> Optional[Loan]:
    """Return a loan by ID, if it exists."""
    with _get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM emprestimos WHERE id = ?", (loan_id,)
        ).fetchone()
    return _row_to_loan(row) if row else None


def list_reservations(db_path: str) -> List[Reservation]:
    """Return all reservations."""
    with _get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM reservas ORDER BY criado_em ASC, id ASC"
        ).fetchall()
    return [_row_to_reservation(row) for row in rows]


def list_pending_reservations(db_path: str) -> List[Reservation]:
    """Return only pending reservations."""
    with _get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM reservas
            WHERE status = ?
            ORDER BY criado_em ASC, id ASC
            """,
            (STATUS_RESERVA_PENDENTE,),
        ).fetchall()
    return [_row_to_reservation(row) for row in rows]


def get_reservation(db_path: str, reservation_id: str) -> Optional[Reservation]:
    """Return a reservation by ID, if it exists."""
    with _get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM reservas WHERE id = ?", (reservation_id,)
        ).fetchone()
    return _row_to_reservation(row) if row else None


def _fetch_book(catalog_url: str, book_id: str) -> Dict[str, Any]:
    """Fetch book data from catalog service."""
    try:
        response = requests.get(f"{catalog_url}/livros/{book_id}", timeout=4)
    except requests.RequestException as exc:
        raise ValueError("Falha ao consultar o catalogo.") from exc

    if response.status_code == 404:
        raise ValueError("Livro nao encontrado no catalogo.")
    if not response.ok:
        raise ValueError("Falha ao consultar o catalogo.")

    payload = response.json()
    if not payload.get("success"):
        raise ValueError(payload.get("message")
                         or "Falha ao consultar o catalogo.")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise ValueError("Resposta invalida do catalogo.")
    return data


def _update_book_availability(catalog_url: str, book_id: str, disponivel: bool) -> None:
    """Update book availability in catalog service."""
    try:
        response = requests.patch(
            f"{catalog_url}/livros/{book_id}/disponibilidade",
            json={"disponivel": disponivel},
            timeout=4,
        )
    except requests.RequestException as exc:
        raise ValueError(
            "Falha ao atualizar disponibilidade no catalogo.") from exc

    if not response.ok:
        raise ValueError("Falha ao atualizar disponibilidade no catalogo.")

    payload = response.json()
    if not payload.get("success"):
        raise ValueError(
            payload.get(
                "message") or "Falha ao atualizar disponibilidade no catalogo."
        )


def create_loan(db_path: str, payload: Dict[str, Any], catalog_url: str) -> Loan:
    """Create a new loan with status EMPRESTADO."""
    error = validate_loan_payload(payload)
    if error:
        raise ValueError(error)

    loan_id = str(uuid.uuid4())
    nome_usuario = str(payload["nome_usuario"]).strip()
    livro_id = str(payload["livro_id"]).strip()
    status = STATUS_EMPRESTADO
    data_emprestimo = _today_iso()
    data_prevista_devolucao = _get_expected_return_date(
        payload, data_emprestimo)
    data_devolucao = ""

    book = _fetch_book(catalog_url, livro_id)
    livro_titulo = str(book.get("titulo", "")).strip()
    if not livro_titulo:
        raise ValueError("Resposta invalida do catalogo.")
    if not bool(book.get("disponivel", False)):
        raise ValueError("Livro indisponivel para emprestimo.")

    with _get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO emprestimos (
                id,
                nome_usuario,
                livro_id,
                livro_titulo,
                status,
                data_emprestimo,
                data_prevista_devolucao,
                data_devolucao
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                loan_id,
                nome_usuario,
                livro_id,
                livro_titulo,
                status,
                data_emprestimo,
                data_prevista_devolucao,
                data_devolucao,
            ),
        )
        conn.commit()

    try:
        _update_book_availability(catalog_url, livro_id, False)
    except ValueError:
        with _get_connection(db_path) as conn:
            conn.execute("DELETE FROM emprestimos WHERE id = ?", (loan_id,))
            conn.commit()
        raise

    return Loan(
        id=loan_id,
        nome_usuario=nome_usuario,
        livro_id=livro_id,
        livro_titulo=livro_titulo,
        status=status,
        data_emprestimo=data_emprestimo,
        data_prevista_devolucao=data_prevista_devolucao,
        data_devolucao=data_devolucao,
    )


def return_loan(db_path: str, loan_id: str, catalog_url: str) -> Loan:
    """Mark a loan as returned."""
    with _get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM emprestimos WHERE id = ?", (loan_id,)
        ).fetchone()
        if not row:
            raise ValueError("Emprestimo nao encontrado.")

        loan = _row_to_loan(row)
        if loan.status == STATUS_DEVOLVIDO:
            raise ValueError("Emprestimo ja devolvido.")

        data_devolucao = _today_iso()

        conn.execute(
            "UPDATE emprestimos SET status = ?, data_devolucao = ? WHERE id = ?",
            (STATUS_DEVOLVIDO, data_devolucao, loan_id),
        )
        conn.commit()

    try:
        _update_book_availability(catalog_url, loan.livro_id, True)
    except ValueError:
        with _get_connection(db_path) as conn:
            conn.execute(
                "UPDATE emprestimos SET status = ?, data_devolucao = ? WHERE id = ?",
                (STATUS_EMPRESTADO, "", loan_id),
            )
            conn.commit()
        raise

    return Loan(
        id=loan.id,
        nome_usuario=loan.nome_usuario,
        livro_id=loan.livro_id,
        livro_titulo=loan.livro_titulo,
        status=STATUS_DEVOLVIDO,
        data_emprestimo=loan.data_emprestimo,
        data_prevista_devolucao=loan.data_prevista_devolucao,
        data_devolucao=data_devolucao,
    )


def create_reservation(
    db_path: str, payload: Dict[str, Any], catalog_url: str
) -> Reservation:
    """Create a reservation for an unavailable book."""
    error = validate_reservation_payload(payload)
    if error:
        raise ValueError(error)

    reservation_id = str(uuid.uuid4())
    nome_usuario = str(payload["nome_usuario"]).strip()
    livro_id = str(payload["livro_id"]).strip()

    book = _fetch_book(catalog_url, livro_id)
    livro_titulo = str(book.get("titulo", "")).strip()
    if not livro_titulo:
        raise ValueError("Resposta invalida do catalogo.")

    if bool(book.get("disponivel", False)):
        raise ValueError(
            "Livro disponivel para emprestimo. Nao e necessario reservar.")

    with _get_connection(db_path) as conn:
        existing = conn.execute(
            """
            SELECT * FROM reservas
            WHERE livro_id = ?
              AND nome_usuario = ?
              AND status = ?
            """,
            (livro_id, nome_usuario, STATUS_RESERVA_PENDENTE),
        ).fetchone()

        if existing:
            raise ValueError(
                "Usuario ja possui reserva pendente para este livro.")

        conn.execute(
            """
            INSERT INTO reservas (id, nome_usuario, livro_id, livro_titulo, status)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                reservation_id,
                nome_usuario,
                livro_id,
                livro_titulo,
                STATUS_RESERVA_PENDENTE,
            ),
        )
        conn.commit()

        row = conn.execute(
            "SELECT * FROM reservas WHERE id = ?", (reservation_id,)
        ).fetchone()

    return _row_to_reservation(row)


def cancel_reservation(db_path: str, reservation_id: str) -> Reservation:
    """Cancel a pending reservation."""
    with _get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM reservas WHERE id = ?", (reservation_id,)
        ).fetchone()

        if not row:
            raise ValueError("Reserva nao encontrada.")

        reservation = _row_to_reservation(row)
        if reservation.status == STATUS_RESERVA_CANCELADA:
            raise ValueError("Reserva ja cancelada.")

        conn.execute(
            "UPDATE reservas SET status = ? WHERE id = ?",
            (STATUS_RESERVA_CANCELADA, reservation_id),
        )
        conn.commit()

        updated = conn.execute(
            "SELECT * FROM reservas WHERE id = ?", (reservation_id,)
        ).fetchone()

    return _row_to_reservation(updated)
