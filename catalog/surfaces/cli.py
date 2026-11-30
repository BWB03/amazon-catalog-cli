"""
CLI Surface for Amazon Catalog Tool (v2.0)
Agent-first redesign with --json input, schema introspection, and field masks.
Backward compatible with all v1.x commands.
"""

import json as json_mod
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import BadZipFile

import click
from rich.console import Console

from catalog import __version__
from catalog.core.engine import execute_scan, execute_check, list_queries, get_schema
from catalog.core.listing_monitor import download_catalog_source, monitor_seller_listings
from catalog.core.models import (
    CheckRequest,
    ScanRequest,
    SellerListingDiffRequest,
    SellerListingFetchRequest,
)
from catalog.core.seller_central import diff_seller_listing, fetch_seller_listing
from catalog.core.validation import ValidationError, validate_asin
from catalog.output import format_terminal, format_json, format_csv, format_ndjson, print_summary

console = Console()


def _parse_json_input(json_str: str | None, stdin: bool) -> dict | None:
    """Parse JSON from --json flag or --stdin."""
    if stdin:
        raw = sys.stdin.read()
        if raw.strip():
            return json_mod.loads(raw)
    if json_str:
        return json_mod.loads(json_str)
    return None


@click.group()
@click.version_option(version=__version__)
def cli():
    """Catalog CLI - Agent-native Amazon catalog auditing tool"""
    pass


@cli.command()
@click.argument('clr_file', required=False, type=click.Path(exists=True))
@click.option('--format', 'output_format', type=click.Choice(['terminal', 'json', 'csv', 'ndjson']),
              default=None, help='Output format')
@click.option('--output', 'output_path', type=click.Path(), help='Output file path')
@click.option('--show-details/--no-details', default=False,
              help='Show detailed results (default: summary only)')
@click.option('--include-fbm-duplicates', is_flag=True, default=False,
              help='Legacy: include repeated exact-SKU rows (distinct SKUs are always preserved)')
@click.option('--json', 'json_input', type=str, default=None,
              help='JSON request body (agent-friendly input)')
@click.option('--stdin', 'use_stdin', is_flag=True, default=False,
              help='Read JSON request from stdin')
@click.option('--queries', 'query_list', type=str, default=None,
              help='Comma-separated list of query names to run')
@click.option('--fields', 'field_list', type=str, default=None,
              help='Comma-separated field mask')
@click.option('--limit', type=int, default=None, help='Max issues to return')
@click.option('--offset', type=int, default=None, help='Skip first N issues')
def scan(clr_file, output_format, output_path, show_details, include_fbm_duplicates,
         json_input, use_stdin, query_list, field_list, limit, offset):
    """Run all queries on a CLR file"""
    try:
        json_data = _parse_json_input(json_input, use_stdin)

        if json_data:
            request = ScanRequest(**json_data)
        else:
            if not clr_file:
                raise click.UsageError("CLR_FILE is required (or use --json/--stdin)")

            # Default format based on context
            fmt = output_format or _default_format()

            request = ScanRequest(
                file=clr_file,
                queries=query_list.split(",") if query_list else None,
                fields=field_list.split(",") if field_list else None,
                limit=limit,
                offset=offset,
                exclude_fbm=not include_fbm_duplicates,
                format=fmt,
            )

        # Override format from CLI flags if explicitly set
        if output_format:
            request.format = output_format

        response = execute_scan(request)
        _output_scan_response(response, request.format, output_path, show_details)

    except (ValidationError, Exception) as e:
        fmt = output_format or _default_format()
        _error_output(str(e), fmt)
        raise SystemExit(1)


@cli.command()
@click.argument('query_name', required=False)
@click.argument('clr_file', required=False, type=click.Path(exists=True))
@click.option('--format', 'output_format', type=click.Choice(['terminal', 'json', 'csv', 'ndjson']),
              default=None, help='Output format')
@click.option('--output', 'output_path', type=click.Path(), help='Output file path')
@click.option('--show-details/--no-details', default=True, help='Show detailed results')
@click.option('--include-fbm-duplicates', is_flag=True, default=False,
              help='Legacy: include repeated exact-SKU rows (distinct SKUs are always preserved)')
@click.option('--json', 'json_input', type=str, default=None,
              help='JSON request body (agent-friendly input)')
@click.option('--stdin', 'use_stdin', is_flag=True, default=False,
              help='Read JSON request from stdin')
@click.option('--fields', 'field_list', type=str, default=None,
              help='Comma-separated field mask')
@click.option('--limit', type=int, default=None, help='Max issues to return')
@click.option('--offset', type=int, default=None, help='Skip first N issues')
def check(query_name, clr_file, output_format, output_path, show_details, include_fbm_duplicates,
          json_input, use_stdin, field_list, limit, offset):
    """Run a specific query on a CLR file"""
    try:
        json_data = _parse_json_input(json_input, use_stdin)

        if json_data:
            request = CheckRequest(**json_data)
        else:
            if not query_name or not clr_file:
                raise click.UsageError("QUERY_NAME and CLR_FILE are required (or use --json/--stdin)")

            fmt = output_format or _default_format()

            request = CheckRequest(
                query=query_name,
                file=clr_file,
                fields=field_list.split(",") if field_list else None,
                limit=limit,
                offset=offset,
                exclude_fbm=not include_fbm_duplicates,
                format=fmt,
            )

        if output_format:
            request.format = output_format

        response = execute_check(request)
        _output_check_response(response, request.format, output_path, show_details)

    except (ValidationError, ValueError, Exception) as e:
        fmt = output_format or _default_format()
        _error_output(str(e), fmt)
        if isinstance(e, ValueError) and fmt == 'terminal':
            console.print(f"\nRun [bold]catalog list-queries[/bold] to see available queries.")
        raise SystemExit(1)


@cli.command('list-queries')
@click.argument('clr_file', required=False, type=click.Path(exists=True))
@click.option('--format', 'output_format', type=click.Choice(['terminal', 'json']),
              default=None, help='Output format')
def list_queries_cmd(clr_file, output_format):
    """List available queries"""
    fmt = output_format or _default_format()
    queries = list_queries(clr_file)

    if fmt == 'json':
        click.echo(json_mod.dumps([q.model_dump() for q in queries], indent=2))
    else:
        console.print("\n[bold cyan]Available Queries:[/bold cyan]\n")
        for q in queries:
            console.print(f"  * [bold]{q.name}[/bold]")
            console.print(f"    {q.description}\n")


@cli.command()
@click.argument('query_name', required=False)
@click.option('--format', 'output_format', type=click.Choice(['terminal', 'json']),
              default=None, help='Output format')
def schema(query_name, output_format):
    """Show schema for queries, params, and response shapes"""
    fmt = output_format or _default_format()
    response = get_schema(query_name)

    if fmt == 'json':
        click.echo(json_mod.dumps(response.model_dump(), indent=2))
    else:
        console.print("\n[bold cyan]Catalog CLI Schema[/bold cyan]\n")

        for q in response.queries:
            console.print(f"  [bold]{q.name}[/bold]")
            console.print(f"    {q.description}")
            if q.example_usage:
                console.print(f"    Example: [dim]{q.example_usage}[/dim]")
            console.print()

        if not query_name:
            console.print("[dim]Tip: catalog schema <query_name> for details on a specific query[/dim]")
            console.print("[dim]Tip: catalog schema --format json for machine-readable output[/dim]")


@cli.group()
def listing():
    """Fetch and compare live Seller Central listing JSON"""
    pass


@listing.command("fetch")
@click.argument('asin', required=False)
@click.option('--format', 'output_format', type=click.Choice(['terminal', 'json']),
              default=None, help='Output format')
@click.option('--output', 'output_path', type=click.Path(), help='Output file path')
@click.option('--cookie', type=str, default=None,
              help='Seller Central Cookie header value')
@click.option('--cookie-file', type=click.Path(exists=True), default=None,
              help='Path to a file containing the Seller Central Cookie header value')
@click.option('--timeout', type=float, default=20.0, help='HTTP timeout in seconds')
@click.option('--json', 'json_input', type=str, default=None,
              help='JSON request body (agent-friendly input)')
@click.option('--stdin', 'use_stdin', is_flag=True, default=False,
              help='Read JSON request from stdin')
def listing_fetch(asin, output_format, output_path, cookie, cookie_file, timeout, json_input, use_stdin):
    """Fetch Amazon's Seller Central listing JSON for an ASIN"""
    try:
        json_data = _parse_json_input(json_input, use_stdin)

        if json_data:
            request = SellerListingFetchRequest(**json_data)
        else:
            if not asin:
                raise click.UsageError("ASIN is required (or use --json/--stdin)")

            request = SellerListingFetchRequest(
                asin=asin,
                cookie=cookie,
                cookie_file=cookie_file,
                timeout=timeout,
                format=output_format or _default_listing_format(),
            )

        if output_format:
            request.format = output_format

        response = fetch_seller_listing(request)
        _output_seller_listing_response(response, request.format, output_path)
        if response.status != "success":
            raise SystemExit(1)

    except (ValidationError, Exception) as e:
        if isinstance(e, SystemExit):
            raise
        fmt = output_format or _default_listing_format()
        _error_output(str(e), fmt)
        raise SystemExit(1)


@listing.command("diff")
@click.argument('asin', required=False)
@click.argument('clr_file', required=False, type=click.Path(exists=True))
@click.option('--sku', type=str, default=None, help='Optional SKU to match in the CLR')
@click.option('--format', 'output_format', type=click.Choice(['terminal', 'json']),
              default=None, help='Output format')
@click.option('--output', 'output_path', type=click.Path(), help='Output file path')
@click.option('--cookie', type=str, default=None,
              help='Seller Central Cookie header value')
@click.option('--cookie-file', type=click.Path(exists=True), default=None,
              help='Path to a file containing the Seller Central Cookie header value')
@click.option('--timeout', type=float, default=20.0, help='HTTP timeout in seconds')
@click.option('--json', 'json_input', type=str, default=None,
              help='JSON request body (agent-friendly input)')
@click.option('--stdin', 'use_stdin', is_flag=True, default=False,
              help='Read JSON request from stdin')
def listing_diff(asin, clr_file, sku, output_format, output_path, cookie, cookie_file,
                 timeout, json_input, use_stdin):
    """Compare Seller Central listing JSON with a CLR row"""
    try:
        json_data = _parse_json_input(json_input, use_stdin)

        if json_data:
            request = SellerListingDiffRequest(**json_data)
        else:
            if not asin or not clr_file:
                raise click.UsageError("ASIN and CLR_FILE are required (or use --json/--stdin)")

            request = SellerListingDiffRequest(
                asin=asin,
                file=clr_file,
                sku=sku,
                cookie=cookie,
                cookie_file=cookie_file,
                timeout=timeout,
                format=output_format or _default_listing_format(),
            )

        if output_format:
            request.format = output_format

        response = diff_seller_listing(request)
        _output_seller_listing_response(response, request.format, output_path)
        if response.status != "success":
            raise SystemExit(1)

    except (ValidationError, Exception) as e:
        if isinstance(e, SystemExit):
            raise
        fmt = output_format or _default_listing_format()
        _error_output(str(e), fmt)
        raise SystemExit(1)


@listing.command("monitor")
@click.argument("clr_file", required=False, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--catalog-id", type=click.UUID, help="Use a CLR uploaded to Catalog CLI Pro")
@click.option("--asin", "asins", multiple=True, help="Restrict to an ASIN. Repeat for multiple ASINs.")
@click.option("--cookie-file", type=click.Path(exists=True, dir_okay=False), help="Local Seller Central cookie file")
@click.option("--timeout", type=click.FloatRange(0, 120, min_open=True), default=20.0, help="Timeout per ASIN in seconds")
@click.option("--output", type=click.Path(dir_okay=False, path_type=Path), help="Save JSON results to this file")
def listing_monitor(clr_file, catalog_id, asins, cookie_file, timeout, output):
    """Check live Seller Central copy against a local or uploaded CLR."""
    if (clr_file is None) == (catalog_id is None):
        raise click.UsageError("Provide a CLR_FILE or --catalog-id.")
    if output and any(
        source and Path(source).resolve() == output.resolve() for source in (clr_file, cookie_file)
    ):
        raise click.UsageError("Choose an output path different from the CLR and cookie files.")

    try:
        options = {"asins": tuple(map(validate_asin, asins)), "cookie_file": cookie_file, "timeout": timeout}
        if catalog_id:
            key = os.environ.get("CATALOG_API_KEY", "").strip()
            if not key:
                raise ValidationError("Set CATALOG_API_KEY to use an uploaded Catalog CLI Pro CLR.")
            filename, data = download_catalog_source(catalog_id, key)
            with TemporaryDirectory(prefix="catalog-clr-") as directory:
                path = Path(directory) / "baseline.xlsx"
                path.write_bytes(data)
                report = monitor_seller_listings(
                    str(path), baseline=filename, catalog_id=str(catalog_id), **options,
                )
        else:
            report = monitor_seller_listings(str(clr_file), baseline=clr_file.name, **options)

        payload = report.model_dump_json(indent=2) + "\n"
        if output:
            temp_path = None
            try:
                with NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as file:
                    temp_path = Path(file.name)
                    file.write(payload)
                temp_path.replace(output)
            finally:
                if temp_path:
                    temp_path.unlink(missing_ok=True)
        else:
            click.echo(payload, nl=False)
    except (ValueError, OSError, BadZipFile) as exc:
        raise click.ClickException(str(exc)) from None

    if report.status != "complete":
        if output:
            click.echo(report.error or f"Monitor run was {report.status}. See {output}.", err=True)
        raise click.exceptions.Exit(1)


@cli.command()
def mcp():
    """Start the MCP server (stdio transport)"""
    from catalog.surfaces.mcp import run_mcp_server
    run_mcp_server()


@cli.command("setup-claude")
@click.option("--pro", is_flag=True, default=False,
              help="Configure hosted API MCP (Pro) instead of local")
@click.option("--api-key", type=str, default=None,
              help="Your Catalog API key (required with --pro)")
@click.option("--project", is_flag=True, default=False,
              help="Write to .mcp.json in current directory instead of global settings")
@click.option("--dry-run", is_flag=True, default=False,
              help="Show what would be written without making changes")
def setup_claude(pro, api_key, project, dry_run):
    """Configure Claude Code to use Catalog CLI as an MCP tool server.

    \b
    Two modes:
      catalog setup-claude          Local MCP (free, data stays on your machine)
      catalog setup-claude --pro    Hosted API MCP (Pro, persistent storage + unlimited scans)
    """
    if pro and not api_key:
        raise click.UsageError("--api-key is required with --pro. Get one at https://api.catalogcli.com/docs")

    # Build MCP config
    if pro:
        server_name = "catalog-pro"
        mcp_config = {
            "type": "http",
            "url": "https://api.catalogcli.com/mcp",
            "headers": {"Authorization": f"Bearer {api_key}"},
        }
    else:
        server_name = "catalog"
        mcp_config = {
            "command": "catalog",
            "args": ["mcp"],
        }

    # Determine config file path
    if project:
        config_path = Path.cwd() / ".mcp.json"
    elif pro:
        config_path = Path.home() / ".claude.json"
    else:
        config_path = Path.home() / ".claude" / "settings.json"

    # Read existing config
    if config_path.exists():
        try:
            config = json_mod.loads(config_path.read_text())
        except (json_mod.JSONDecodeError, OSError) as exc:
            if pro:
                raise click.ClickException(f"Could not read the existing Claude config at {config_path}.") from exc
            config = {}
    else:
        config = {}

    if pro and (not isinstance(config, dict) or not isinstance(config.get("mcpServers", {}), dict)):
        raise click.ClickException(f"Invalid Claude MCP configuration at {config_path}.")

    # Check if already configured
    existing = config.get("mcpServers", {}).get(server_name)
    if existing == mcp_config:
        console.print(f"[green]Already configured:[/green] {server_name} in {config_path}")
        return

    # Merge config
    if "mcpServers" not in config:
        config["mcpServers"] = {}
    config["mcpServers"][server_name] = mcp_config

    if dry_run:
        console.print(f"[bold]Would write to:[/bold] {config_path}\n")
        preview = {**mcp_config, "headers": {"Authorization": "Bearer [redacted]"}} if pro else mcp_config
        click.echo(json_mod.dumps({"mcpServers": {server_name: preview}}, indent=2))
        return

    # Write config
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_text = json_mod.dumps(config, indent=2) + "\n"
    if pro:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=config_path.parent, delete=False) as file:
            temp_path = Path(file.name)
            try:
                file.write(config_text)
                file.close()
                temp_path.replace(config_path)
            finally:
                temp_path.unlink(missing_ok=True)
    else:
        config_path.write_text(config_text)

    mode = "Pro (hosted API)" if pro else "Local (free)"
    console.print(f"\n[green]Configured Claude Code MCP server ({mode})[/green]")
    console.print(f"  Config: {config_path}")
    console.print(f"  Server: {server_name}\n")
    console.print("[bold]Restart Claude Code, then try:[/bold]")
    if pro:
        console.print('  "List my catalogs and scan the most recent one"\n')
    else:
        console.print('  "Scan my-catalog.xlsx and tell me the biggest issues"\n')


# --- Output helpers ---

def _default_format() -> str:
    """Return default format based on environment."""
    import os
    return os.environ.get("CATALOG_CLI_DEFAULT_FORMAT", "terminal")


def _default_listing_format() -> str:
    """Return a safe default format for listing lookup commands."""
    fmt = _default_format()
    return "json" if fmt in ("csv", "ndjson") else fmt


def _error_output(message: str, fmt: str):
    """Output an error in the appropriate format."""
    if fmt in ("json", "ndjson"):
        click.echo(json_mod.dumps({"error": message}))
    else:
        console.print(f"[red]Error: {message}[/red]")


def _output_scan_response(response, fmt, output_path, show_details):
    """Route scan response to the right formatter."""
    if fmt == 'json':
        output = json_mod.dumps(response.model_dump(), indent=2)
        if output_path:
            with open(output_path, 'w') as f:
                f.write(output)
            console.print(f"[green]JSON exported to {output_path}[/green]")
        else:
            click.echo(output)

    elif fmt == 'ndjson':
        output = format_ndjson(response)
        if output_path:
            with open(output_path, 'w') as f:
                f.write(output)
        else:
            click.echo(output, nl=False)

    elif fmt == 'csv':
        path = output_path or "catalog_scan_results.csv"
        format_csv_from_response(response, path)

    else:  # terminal
        if show_details:
            _print_terminal_scan(response, show_details=True)
        else:
            _print_terminal_summary(response)
            console.print("[dim]Tip: Use --show-details to see full results[/dim]")


def _output_check_response(response, fmt, output_path, show_details):
    """Route check response to the right formatter."""
    if fmt == 'json':
        output = json_mod.dumps(response.model_dump(), indent=2)
        if output_path:
            with open(output_path, 'w') as f:
                f.write(output)
            console.print(f"[green]JSON exported to {output_path}[/green]")
        else:
            click.echo(output)

    elif fmt == 'ndjson':
        output = format_ndjson_check(response)
        if output_path:
            with open(output_path, 'w') as f:
                f.write(output)
        else:
            click.echo(output, nl=False)

    elif fmt == 'csv':
        path = output_path or f"{response.query_name}_results.csv"
        format_csv_check_from_response(response, path)

    else:  # terminal
        _print_terminal_check(response, show_details)


def _output_seller_listing_response(response, fmt, output_path):
    """Route Seller Central listing responses to the right formatter."""
    if fmt == 'json':
        output = json_mod.dumps(response.model_dump(), indent=2)
        if output_path:
            with open(output_path, 'w') as f:
                f.write(output)
            console.print(f"[green]JSON exported to {output_path}[/green]")
        else:
            click.echo(output)
    else:
        if hasattr(response, "value_mismatches"):
            _print_terminal_listing_diff(response)
        else:
            _print_terminal_listing_fetch(response)


def _print_terminal_scan(response, show_details=True):
    """Print scan results in terminal format."""
    from rich.table import Table
    from rich.panel import Panel

    for block in response.results:
        console.print()
        console.print(Panel(
            f"[bold]{block.description}[/bold]\n"
            f"Issues: {block.total_issues} | Affected SKUs: {block.affected_skus}",
            title=f"[bold]{block.query_name}[/bold]",
            border_style="blue"
        ))

        if block.total_issues == 0:
            console.print("[green]No issues found[/green]\n")
            continue

        if show_details and block.issues:
            table = Table(show_header=True, header_style="bold cyan")
            table.add_column("Row", width=6)
            table.add_column("SKU", width=15)
            table.add_column("Field", width=20)
            table.add_column("Severity", width=12)
            table.add_column("Details", width=60)

            for issue in block.issues[:20]:
                severity_color = {
                    'required': 'red', 'conditional': 'yellow',
                    'warning': 'orange1', 'info': 'blue',
                    'critical': 'red', 'awareness': 'cyan',
                }.get(issue.severity, 'white')

                table.add_row(
                    str(issue.row),
                    issue.sku[:15],
                    issue.field[:20],
                    f"[{severity_color}]{issue.severity}[/{severity_color}]",
                    issue.details[:60],
                )

            if len(block.issues) > 20:
                table.add_row("...", f"+{len(block.issues) - 20} more", "", "", "")

            console.print(table)
        console.print()


def _print_terminal_summary(response):
    """Print summary for scan."""
    from rich.panel import Panel

    console.print()
    console.print(Panel(
        f"[bold]Total Issues:[/bold] {response.total_issues}\n"
        f"[bold]Affected SKUs:[/bold] {response.total_affected_skus}\n"
        f"[bold]Queries Run:[/bold] {response.total_queries}",
        title="Summary",
        border_style="green"
    ))
    console.print()


def _print_terminal_check(response, show_details=True):
    """Print check results in terminal format."""
    from rich.table import Table
    from rich.panel import Panel

    console.print()
    console.print(Panel(
        f"[bold]{response.description}[/bold]\n"
        f"Issues: {response.total_issues} | Affected SKUs: {response.affected_skus}",
        title=f"[bold]{response.query_name}[/bold]",
        border_style="blue"
    ))

    if response.total_issues == 0:
        console.print("[green]No issues found[/green]\n")
        return

    if show_details and response.issues:
        table = Table(show_header=True, header_style="bold cyan")
        table.add_column("Row", width=6)
        table.add_column("SKU", width=15)
        table.add_column("Field", width=20)
        table.add_column("Severity", width=12)
        table.add_column("Details", width=60)

        for issue in response.issues[:20]:
            severity_color = {
                'required': 'red', 'conditional': 'yellow',
                'warning': 'orange1', 'info': 'blue',
                'critical': 'red', 'awareness': 'cyan',
            }.get(issue.severity, 'white')

            table.add_row(
                str(issue.row),
                issue.sku[:15],
                issue.field[:20],
                f"[{severity_color}]{issue.severity}[/{severity_color}]",
                issue.details[:60],
            )

        if len(response.issues) > 20:
            table.add_row("...", f"+{len(response.issues) - 20} more", "", "", "")

        console.print(table)
    console.print()


def _print_terminal_listing_fetch(response):
    """Print Seller Central fetch results in terminal format."""
    from rich.panel import Panel
    from rich.table import Table

    status_line = f"[bold]ASIN:[/bold] {response.asin}\n[bold]Status:[/bold] {response.status}"
    if response.status_code:
        status_line += f"\n[bold]HTTP:[/bold] {response.status_code}"
    if response.error:
        status_line += f"\n[bold]Error:[/bold] {response.error}"

    console.print()
    console.print(Panel(status_line, title="Seller Central Listing", border_style="blue"))

    if response.warnings:
        for warning in response.warnings:
            console.print(f"[yellow]Warning:[/yellow] {warning}")

    if response.status != "success":
        console.print()
        return

    table = Table(show_header=True, header_style="bold cyan")
    table.add_column("Field", width=32)
    table.add_column("Value", width=80)

    count = 0
    for field_id, payload in response.display_fields.items():
        label = field_id
        value = payload
        if isinstance(payload, dict):
            label = payload.get("displayLabel") or field_id
            value = payload.get("value", "")
        if value is None or str(value).strip() == "":
            continue
        table.add_row(str(label)[:32], str(value)[:80])
        count += 1
        if count >= 30:
            break

    if len(response.display_fields) > count:
        table.add_row("...", f"+{len(response.display_fields) - count} more fields")

    console.print(table)
    console.print("[dim]Use --format json to inspect raw_response and parsed_imsv3.[/dim]\n")


def _print_terminal_listing_diff(response):
    """Print Seller Central diff results in terminal format."""
    from rich.panel import Panel
    from rich.table import Table

    match = response.clr_match or {}
    status_line = (
        f"[bold]ASIN:[/bold] {response.asin}\n"
        f"[bold]Status:[/bold] {response.status}\n"
        f"[bold]CLR SKU:[/bold] {match.get('sku', '')}\n"
        f"[bold]Mismatches:[/bold] {len(response.value_mismatches)}\n"
        f"[bold]Amazon-only fields:[/bold] {len(response.amazon_only)}\n"
        f"[bold]CLR-only fields:[/bold] {len(response.clr_only)}"
    )
    if response.error:
        status_line += f"\n[bold]Error:[/bold] {response.error}"

    console.print()
    console.print(Panel(status_line, title="Seller Central Listing Diff", border_style="blue"))

    if response.warnings:
        for warning in response.warnings:
            console.print(f"[yellow]Warning:[/yellow] {warning}")

    if response.value_mismatches:
        table = Table(show_header=True, header_style="bold cyan")
        table.add_column("Field", width=28)
        table.add_column("CLR", width=48)
        table.add_column("Amazon", width=48)

        for mismatch in response.value_mismatches[:20]:
            table.add_row(
                str(mismatch.get("field", ""))[:28],
                str(mismatch.get("clr_value", ""))[:48],
                str(mismatch.get("amazon_value", ""))[:48],
            )

        if len(response.value_mismatches) > 20:
            table.add_row("...", f"+{len(response.value_mismatches) - 20} more", "")

        console.print(table)

    console.print("[dim]Use --format json for complete amazon_only, clr_only, and raw fetch data.[/dim]\n")


def format_csv_from_response(response, output_path):
    """Write scan response to CSV."""
    import csv
    with open(output_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['query', 'row', 'sku', 'field', 'severity', 'details', 'product_type'])
        writer.writeheader()
        for block in response.results:
            for issue in block.issues:
                writer.writerow({
                    'query': block.query_name,
                    'row': issue.row,
                    'sku': issue.sku,
                    'field': issue.field,
                    'severity': issue.severity,
                    'details': issue.details,
                    'product_type': issue.product_type,
                })
    console.print(f"[green]CSV exported to {output_path}[/green]")


def format_csv_check_from_response(response, output_path):
    """Write check response to CSV."""
    import csv
    with open(output_path, 'w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=['query', 'row', 'sku', 'field', 'severity', 'details', 'product_type'])
        writer.writeheader()
        for issue in response.issues:
            writer.writerow({
                'query': response.query_name,
                'row': issue.row,
                'sku': issue.sku,
                'field': issue.field,
                'severity': issue.severity,
                'details': issue.details,
                'product_type': issue.product_type,
            })
    console.print(f"[green]CSV exported to {output_path}[/green]")


if __name__ == '__main__':
    cli()
