#!/usr/bin/env python3
"""
nft-rarity: Calculate NFT rarity scores for collections using Reservoir API.

Supports two rarity methods:
- Statistical Rarity: product of trait rarity percentages (lower = rarer)
- Rarity Score: sum of (1 / trait_rarity_percentage) for each trait (higher = rarer)
"""

import csv
import json
import math
import os
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Optional

import click
import requests
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

# ─── Constants ────────────────────────────────────────────────────────────────

CACHE_DIR = Path.home() / ".nft-rarity-cache"
RESERVOIR_BASE = "https://api.reservoir.tools"
RATE_LIMIT_DELAY = 0.2  # 5 req/s
MAX_RETRIES = 5
RETRY_BACKOFF = 2  # seconds, doubled on each retry

KNOWN_COLLECTIONS = {
    "azuki": "0xed5af388653567af2f388e6224dc7c4b3241c544",
    "boredapeyachtclub": "0xbc4ca0eda7647a8ab7c2061c2e118a18a936f13d",
    "cryptopunks": "0xb47e3cd837ddf8e4c57f05d70ab865de6e193bbb",
    "doodles": "0x8a90cab2b38dba80c64b7734e58ee1db38b8992e",
    "clonex": "0x49cf6f5d44e70224e2e23fdcdd2c053f30ada28b",
    "moonbirds": "0x23581767a106ae21c074b2276d25e5c3e136a68b",
    "beanzofficial": "0x306b1ea3ecdf94ab739f1910bbda052ed4a9f949",
    "milady": "0x5af0d9827e0c53e4799bb226655a1de152a424a5",
    "pudgypenguins": "0xbd3531da5cf5857e7cfaa92426877b022e612cf8",
    "mutant-ape-yacht-club": "0x60e4d786628fea6478f785a6d7e704777c86a7c6",
    "penguins": "0x524cab2ec69124574082676e6f654a18df49a048",
}

console = Console()

# ─── Rate-limited HTTP ───────────────────────────────────────────────────────

_last_request_time = 0.0


def _get_api_key() -> Optional[str]:
    """Return Reservoir API key from env, or None."""
    return os.environ.get("RESERVOIR_API_KEY")


def _headers() -> dict:
    """Build request headers with optional API key."""
    h = {"accept": "application/json"}
    key = _get_api_key()
    if key:
        h["x-api-key"] = key
    return h


def _rate_limit():
    """Enforce rate limiting between API calls."""
    global _last_request_time
    elapsed = time.time() - _last_request_time
    if elapsed < RATE_LIMIT_DELAY:
        time.sleep(RATE_LIMIT_DELAY - elapsed)
    _last_request_time = time.time()


def api_get(url: str, params: dict | None = None) -> dict:
    """
    GET request with rate limiting and retry on 429.

    Args:
        url: Full URL to request.
        params: Query parameters.

    Returns:
        Parsed JSON response.

    Raises:
        requests.HTTPError: On non-retryable HTTP errors.
        RuntimeError: After exhausting retries.
    """
    _rate_limit()
    delay = RETRY_BACKOFF
    for attempt in range(MAX_RETRIES):
        resp = requests.get(url, headers=_headers(), params=params, timeout=30)
        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", delay))
            console.print(f"[yellow]Rate limited. Retrying in {retry_after}s...[/]")
            time.sleep(retry_after)
            delay *= 2
            continue
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError(f"Failed after {MAX_RETRIES} retries: {url}")


# ─── Cache helpers ────────────────────────────────────────────────────────────

def _cache_path(collection: str) -> Path:
    """Return cache file path for a collection."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / f"{collection}.json"


def load_cache(collection: str) -> dict | None:
    """Load cached collection data if it exists."""
    p = _cache_path(collection)
    if p.exists():
        with open(p) as f:
            return json.load(f)
    return None


def save_cache(collection: str, data: dict) -> None:
    """Persist collection data to cache."""
    p = _cache_path(collection)
    with open(p, "w") as f:
        json.dump(data, f)
    console.print(f"[green]Cached to {p}[/]")


def list_cached() -> list[str]:
    """Return names of all cached collections."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return [p.stem for p in CACHE_DIR.glob("*.json")]


# ─── Reservoir API fetching ──────────────────────────────────────────────────

def resolve_collection(name: str) -> str:
    """
    Resolve a collection name to a contract address.

    Checks known slugs first, then assumes it's already an address.

    Args:
        name: OpenSea slug or contract address.

    Returns:
        Contract address string.
    """
    slug = name.lower().strip()
    if slug in KNOWN_COLLECTIONS:
        return KNOWN_COLLECTIONS[slug]
    # Assume it's already a contract address
    if name.startswith("0x") and len(name) == 42:
        return name
    # Try resolving via Reservoir
    console.print(f"[yellow]'{name}' not in known collections, attempting API lookup...[/]")
    url = f"{RESERVOIR_BASE}/collections/v7"
    data = api_get(url, params={"slug": name})
    collections = data.get("collections", [])
    if collections:
        contract = collections[0].get("primaryContract", "")
        if contract:
            return contract
    raise click.UsageError(f"Could not resolve collection: {name}")


def fetch_traits(collection: str) -> dict:
    """
    Fetch all trait attributes for a collection from Reservoir.

    Args:
        collection: Contract address.

    Returns:
        Dict mapping attribute_name -> {attribute_value: count}
    """
    url = f"{RESERVOIR_BASE}/collections/{collection}/attributes/all/v2"
    data = api_get(url)
    attributes = data.get("attributes", [])

    traits: dict[str, dict[str, int]] = defaultdict(dict)
    for attr in attributes:
        key = attr.get("key", "Unknown")
        value = attr.get("value", "Unknown")
        count = attr.get("tokenCount", 0)
        traits[key][value] = count
    return dict(traits)


def fetch_tokens(collection: str, progress: Progress | None = None) -> list[dict]:
    """
    Fetch all tokens with their attributes from Reservoir.

    Paginates through the tokens/v6 endpoint.

    Args:
        collection: Contract address.
        progress: Optional Rich progress bar.

    Returns:
        List of dicts with keys: token_id, name, attributes (dict of trait->value).
    """
    url = f"{RESERVOIR_BASE}/collections/{collection}/tokens/v6"
    all_tokens: list[dict] = []
    continuation = None
    task_id = None

    if progress:
        task_id = progress.add_task("Fetching tokens...", total=None)

    while True:
        params: dict = {"limit": 500, "collection": collection}
        if continuation:
            params["continuation"] = continuation

        data = api_get(url, params=params)
        tokens = data.get("tokens", [])

        for t in tokens:
            token_info = t.get("token", {})
            token_id = token_info.get("tokenId", "")
            name = token_info.get("name", f"#{token_id}")
            attributes = {}
            for attr in token_info.get("attributes", []):
                key = attr.get("trait_type", "Unknown")
                value = attr.get("value", "Unknown")
                attributes[key] = value

            all_tokens.append({
                "token_id": str(token_id),
                "name": name,
                "attributes": attributes,
            })

        if progress and task_id is not None:
            progress.update(task_id, description=f"Fetched {len(all_tokens)} tokens...", advance=len(tokens))

        continuation = data.get("continuation")
        if not continuation or not tokens:
            break

    if progress and task_id is not None:
        progress.update(task_id, description=f"Fetched {len(all_tokens)} tokens.", completed=1, total=1)

    return all_tokens


# ─── Rarity calculation ──────────────────────────────────────────────────────

def compute_trait_rarities(tokens: list[dict], trait_counts: dict[str, dict[str, int]]) -> dict:
    """
    Compute per-token trait rarity percentages.

    Trait rarity = (count of tokens with that trait value) / total_tokens

    Args:
        tokens: List of token dicts with 'attributes'.
        trait_counts: Mapping trait_name -> {value: count}.

    Returns:
        Dict: token_id -> { trait_name: {value, count, rarity_pct} }
    """
    total = len(tokens)
    if total == 0:
        return {}

    result = {}
    for tok in tokens:
        tid = tok["token_id"]
        attrs = tok["attributes"]
        trait_info = {}
        for trait_name, value in attrs.items():
            count = trait_counts.get(trait_name, {}).get(value, 0)
            pct = count / total if total else 0
            trait_info[trait_name] = {
                "value": value,
                "count": count,
                "rarity_pct": pct,
            }
        result[tid] = trait_info
    return result


def statistical_rarity(token_traits: dict) -> float:
    """
    Statistical Rarity: product of all trait rarity percentages.
    Lower score = rarer.

    Args:
        token_traits: {trait_name: {value, count, rarity_pct}}

    Returns:
        Product of rarity_pct for all traits.
    """
    score = 1.0
    for info in token_traits.values():
        pct = info["rarity_pct"]
        if pct > 0:
            score *= pct
        else:
            score *= 1e-10  # floor for missing traits
    return score


def rarity_score(token_traits: dict) -> float:
    """
    Rarity Score: sum of (1 / trait_rarity_percentage) for each trait.
    Higher score = rarer.

    Args:
        token_traits: {trait_name: {value, count, rarity_pct}}

    Returns:
        Sum of inverse rarity percentages.
    """
    score = 0.0
    for info in token_traits.values():
        pct = info["rarity_pct"]
        if pct > 0:
            score += 1.0 / pct
        else:
            score += 1e10
    return score


def compute_all_scores(tokens: list[dict], trait_counts: dict) -> list[dict]:
    """
    Compute both rarity methods for every token.

    Args:
        tokens: List of token dicts.
        trait_counts: Trait count mapping.

    Returns:
        List of dicts with token_id, name, stat_rarity, rarity_score, traits.
    """
    trait_rarities = compute_trait_rarities(tokens, trait_counts)

    results = []
    for tok in tokens:
        tid = tok["token_id"]
        t_traits = trait_rarities.get(tid, {})
        sr = statistical_rarity(t_traits)
        rs = rarity_score(t_traits)
        results.append({
            "token_id": tid,
            "name": tok["name"],
            "stat_rarity": sr,
            "rarity_score": rs,
            "traits": t_traits,
        })
    return results


# ─── Export helpers ───────────────────────────────────────────────────────────

def export_csv(results: list[dict], path: str, method: str) -> None:
    """
    Export rarity rankings to CSV.

    Args:
        results: Scored tokens list.
        path: Output file path.
        method: 'statistical' or 'rarity_score'.
    """
    score_key = "stat_rarity" if method == "statistical" else "rarity_score"
    sorted_results = sorted(results, key=lambda x: x[score_key], reverse=(method == "rarity_score"))

    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["rank", "token_id", "name", "score", "rarest_traits"])
        for i, r in enumerate(sorted_results, 1):
            rarest = _top_rarest_traits(r["traits"], 3)
            rarest_str = "; ".join(f"{t}: {v['value']} ({v['rarity_pct']:.4%})" for t, v in rarest)
            writer.writerow([i, r["token_id"], r["name"], r[score_key], rarest_str])

    console.print(f"[green]Exported CSV to {path}[/]")


def export_json(results: list[dict], path: str, method: str) -> None:
    """
    Export rarity rankings to JSON.

    Args:
        results: Scored tokens list.
        path: Output file path.
        method: 'statistical' or 'rarity_score'.
    """
    score_key = "stat_rarity" if method == "statistical" else "rarity_score"
    sorted_results = sorted(results, key=lambda x: x[score_key], reverse=(method == "rarity_score"))

    output = []
    for i, r in enumerate(sorted_results, 1):
        rarest = _top_rarest_traits(r["traits"], 3)
        output.append({
            "rank": i,
            "token_id": r["token_id"],
            "name": r["name"],
            "score": r[score_key],
            "rarest_traits": {t: {"value": v["value"], "rarity_pct": v["rarity_pct"]} for t, v in rarest},
        })

    with open(path, "w") as f:
        json.dump(output, f, indent=2)

    console.print(f"[green]Exported JSON to {path}[/]")


def _top_rarest_traits(traits: dict, n: int = 3) -> list[tuple[str, dict]]:
    """
    Return the N rarest traits (lowest rarity_pct).

    Args:
        traits: {trait_name: {value, count, rarity_pct}}
        n: Number of rarest traits to return.

    Returns:
        List of (trait_name, trait_info) tuples sorted by rarity_pct ascending.
    """
    sorted_traits = sorted(traits.items(), key=lambda x: x[1].get("rarity_pct", 1.0))
    return sorted_traits[:n]


# ─── CLI ──────────────────────────────────────────────────────────────────────

@click.group()
@click.version_option(version="1.0.0")
def cli():
    """nft-rarity: Calculate NFT rarity scores for collections."""
    pass


@cli.command("fetch-collection")
@click.argument("collection")
@click.option("--force", is_flag=True, help="Force re-fetch even if cached.")
def fetch_collection_cmd(collection: str, force: bool):
    """
    Fetch all tokens and traits for a COLLECTION.

    COLLECTION can be an OpenSea slug (e.g., azuki) or a contract address.
    Data is cached to ~/.nft-rarity-cache/.
    """
    if not force:
        cached = load_cache(collection)
        if cached:
            console.print(f"[yellow]Collection '{collection}' already cached ({len(cached.get('tokens', []))} tokens). Use --force to re-fetch.[/]")
            return

    console.print(f"[bold]Resolving collection: {collection}[/]")
    address = resolve_collection(collection)
    console.print(f"[dim]Contract: {address}[/]")

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}"),
        TimeElapsedColumn(),
        console=console,
    ) as progress:
        console.print("[bold]Fetching trait attributes...[/]")
        trait_counts = fetch_traits(address)
        console.print(f"[green]Found {len(trait_counts)} trait categories.[/]")

        console.print("[bold]Fetching tokens...[/]")
        tokens = fetch_tokens(address, progress=progress)

    console.print(f"[green]Fetched {len(tokens)} tokens total.[/]")

    cache_data = {
        "collection": collection,
        "address": address,
        "trait_counts": trait_counts,
        "tokens": tokens,
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    save_cache(collection, cache_data)


@cli.command("calculate")
@click.argument("collection")
@click.option("--method", type=click.Choice(["statistical", "rarity_score", "both"]), default="both", help="Rarity method.")
def calculate_cmd(collection: str, method: str):
    """
    Calculate rarity scores for a COLLECTION.

    Uses cached data from a previous fetch-collection call.
    """
    data = load_cache(collection)
    if not data:
        console.print(f"[red]No cached data for '{collection}'. Run 'fetch-collection' first.[/]")
        sys.exit(1)

    tokens = data["tokens"]
    trait_counts = data["trait_counts"]

    with Progress(SpinnerColumn(), TextColumn("[progress.description]{task.description}"), console=console) as progress:
        task = progress.add_task("Computing rarity scores...", total=None)
        results = compute_all_scores(tokens, trait_counts)
        progress.update(task, description="Done.", completed=1, total=1)

    # Store computed scores back to cache
    data["scores"] = {
        "statistical": {r["token_id"]: r["stat_rarity"] for r in results},
        "rarity_score": {r["token_id"]: r["rarity_score"] for r in results},
    }
    save_cache(collection, data)

    if method in ("statistical", "both"):
        sr_sorted = sorted(results, key=lambda x: x["stat_rarity"])
        console.print(f"\n[bold cyan]Statistical Rarity (top 10 — lower = rarer):[/]")
        _print_rank_table(sr_sorted[:10], "stat_rarity", results)

    if method in ("rarity_score", "both"):
        rs_sorted = sorted(results, key=lambda x: x["rarity_score"], reverse=True)
        console.print(f"\n[bold cyan]Rarity Score (top 10 — higher = rarer):[/]")
        _print_rank_table(rs_sorted[:10], "rarity_score", results)


def _print_rank_table(top: list[dict], score_key: str, all_results: list[dict]):
    """Print a Rich table for ranked tokens."""
    table = Table(show_header=True, header_style="bold magenta")
    table.add_column("#", style="dim", width=6)
    table.add_column("Token ID", width=12)
    table.add_column("Name", width=20)
    table.add_column("Score", width=18)
    table.add_column("Rarest Traits", width=50)

    for i, r in enumerate(top, 1):
        rarest = _top_rarest_traits(r["traits"], 3)
        rarest_str = "\n".join(f"{t}: {v['value']} ({v['rarity_pct']:.4%})" for t, v in rarest)
        score_val = r[score_key]
        if score_key == "stat_rarity":
            score_display = f"{score_val:.2e}"
        else:
            score_display = f"{score_val:.2f}"
        table.add_row(str(i), r["token_id"], r["name"], score_display, rarest_str)

    console.print(table)


@cli.command("rank")
@click.argument("collection")
@click.option("--n", default=20, help="Number of top rarest to show.")
@click.option("--method", type=click.Choice(["statistical", "rarity_score"]), default="rarity_score", help="Rarity method.")
@click.option("--csv-out", type=click.Path(), default=None, help="Export rankings to CSV file.")
@click.option("--json-out", type=click.Path(), default=None, help="Export rankings to JSON file.")
def rank_cmd(collection: str, n: int, method: str, csv_out: Optional[str], json_out: Optional[str]):
    """
    Show top N rarest tokens in a COLLECTION.

    Optionally export to CSV or JSON.
    """
    data = load_cache(collection)
    if not data:
        console.print(f"[red]No cached data for '{collection}'. Run 'fetch-collection' first.[/]")
        sys.exit(1)

    if "scores" not in data:
        console.print("[yellow]Scores not yet computed. Running calculation...[/]")
        results = compute_all_scores(data["tokens"], data["trait_counts"])
        data["scores"] = {
            "statistical": {r["token_id"]: r["stat_rarity"] for r in results},
            "rarity_score": {r["token_id"]: r["rarity_score"] for r in results},
        }
        save_cache(collection, data)
    else:
        results = compute_all_scores(data["tokens"], data["trait_counts"])

    score_key = "stat_rarity" if method == "statistical" else "rarity_score"
    reverse = method == "rarity_score"
    sorted_results = sorted(results, key=lambda x: x[score_key], reverse=reverse)
    top_n = sorted_results[:n]

    console.print(f"\n[bold]Top {n} Rarest — {collection} ({method})[/]\n")
    _print_rank_table(top_n, score_key, results)

    if csv_out:
        export_csv(sorted_results, csv_out, method)
    if json_out:
        export_json(sorted_results, json_out, method)


@cli.command("token")
@click.argument("collection")
@click.argument("token_id")
def token_cmd(collection: str, token_id: str):
    """
    Show detailed rarity breakdown for a single TOKEN_ID in a COLLECTION.
    """
    data = load_cache(collection)
    if not data:
        console.print(f"[red]No cached data for '{collection}'. Run 'fetch-collection' first.[/]")
        sys.exit(1)

    tokens = data["tokens"]
    trait_counts = data["trait_counts"]

    # Find the token
    target = None
    for t in tokens:
        if t["token_id"] == str(token_id):
            target = t
            break

    if not target:
        console.print(f"[red]Token #{token_id} not found in collection '{collection}'.[/]")
        sys.exit(1)

    results = compute_all_scores(tokens, trait_counts)
    token_result = None
    for r in results:
        if r["token_id"] == str(token_id):
            token_result = r
            break

    if not token_result:
        console.print(f"[red]Could not compute score for token #{token_id}.[/]")
        sys.exit(1)

    # Compute ranks
    sr_sorted = sorted(results, key=lambda x: x["stat_rarity"])
    rs_sorted = sorted(results, key=lambda x: x["rarity_score"], reverse=True)

    sr_rank = next(i for i, r in enumerate(sr_sorted, 1) if r["token_id"] == str(token_id))
    rs_rank = next(i for i, r in enumerate(rs_sorted, 1) if r["token_id"] == str(token_id))

    total = len(results)

    # Display
    console.print(f"\n[bold magenta]Token #{token_id} — {target['name']}[/]\n")

    table = Table(show_header=True, header_style="bold cyan")
    table.add_column("Method", width=20)
    table.add_column("Score", width=18)
    table.add_column("Rank", width=15)

    table.add_row("Statistical Rarity", f"{token_result['stat_rarity']:.2e}", f"{sr_rank} / {total}")
    table.add_row("Rarity Score", f"{token_result['rarity_score']:.2f}", f"{rs_rank} / {total}")
    console.print(table)

    console.print(f"\n[bold]Trait Breakdown:[/]\n")
    t_table = Table(show_header=True, header_style="bold green")
    t_table.add_column("Trait", width=20)
    t_table.add_column("Value", width=25)
    t_table.add_column("Count", width=10)
    t_table.add_column("Rarity %", width=12)
    t_table.add_column("Rarity Level", width=15)

    for trait_name, info in sorted(token_result["traits"].items(), key=lambda x: x[1]["rarity_pct"]):
        pct = info["rarity_pct"]
        if pct < 0.01:
            level = "[bold red]Extremely Rare[/]"
        elif pct < 0.05:
            level = "[red]Very Rare[/]"
        elif pct < 0.10:
            level = "[yellow]Rare[/]"
        elif pct < 0.25:
            level = "[green]Uncommon[/]"
        else:
            level = "[dim]Common[/]"

        t_table.add_row(trait_name, str(info["value"]), str(info["count"]), f"{pct:.4%}", level)

    console.print(t_table)


@cli.command("list-cached")
def list_cached_cmd():
    """List all cached collections."""
    cached = list_cached()
    if not cached:
        console.print("[yellow]No cached collections found.[/]")
        return

    console.print(f"\n[bold]Cached Collections ({len(cached)}):[/]\n")
    for name in sorted(cached):
        data = load_cache(name)
        token_count = len(data.get("tokens", []))
        fetched = data.get("fetched_at", "unknown")
        console.print(f"  [cyan]{name}[/] — {token_count} tokens (fetched: {fetched})")


@cli.command("clear-cache")
@click.argument("collection", required=False)
def clear_cache_cmd(collection: Optional[str]):
    """Clear cache for a specific COLLECTION or all cached data."""
    if collection:
        p = _cache_path(collection)
        if p.exists():
            p.unlink()
            console.print(f"[green]Cleared cache for '{collection}'.[/]")
        else:
            console.print(f"[yellow]No cache found for '{collection}'.[/]")
    else:
        count = 0
        for p in CACHE_DIR.glob("*.json"):
            p.unlink()
            count += 1
        console.print(f"[green]Cleared {count} cached collections.[/]")


if __name__ == "__main__":
    cli()
