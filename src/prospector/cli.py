"""Command-line interface. Commands are added phase by phase."""

import typer

from prospector import __version__

app = typer.Typer(
    name="prospector",
    help="Backlink prospecting: discover, crawl and classify guest-post sites (no outreach).",
    no_args_is_help=True,
)


@app.callback()
def main() -> None:
    """Backlink prospector CLI."""


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(__version__)


if __name__ == "__main__":
    app()
