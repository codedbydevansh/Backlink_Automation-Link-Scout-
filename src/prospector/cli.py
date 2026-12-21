"""Command-line interface. Commands are added phase by phase."""

from __future__ import annotations

import typer

from prospector import __version__
from prospector.config import ConfigError, load_settings

app = typer.Typer(
    name="prospector",
    help="Backlink prospecting: discover, crawl and classify guest-post sites (no outreach).",
    no_args_is_help=True,
    pretty_exceptions_show_locals=False,  # never print secrets held in local variables
)


def _fail(exc: Exception) -> None:
    typer.secho(str(exc), fg=typer.colors.RED, err=True)
    raise typer.Exit(code=2)


@app.callback()
def main() -> None:
    """Backlink prospector CLI."""


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(__version__)


@app.command("init-db")
def init_db() -> None:
    """Create or upgrade the database schema (alembic upgrade head)."""
    from sqlalchemy.exc import OperationalError

    from prospector.storage.migrate import upgrade

    try:
        settings = load_settings()
        upgrade(settings.database_url)
    except ConfigError as exc:
        _fail(exc)
    except OperationalError as exc:
        _fail(
            RuntimeError(
                f"Cannot connect to the database: {exc.orig}. "
                "Is it running? (docker compose up -d postgres)"
            )
        )
    typer.echo("Database schema is up to date.")


if __name__ == "__main__":
    app()
