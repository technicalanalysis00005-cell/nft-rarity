# nft-rarity

CLI tool for calculating NFT rarity scores using the [Reservoir](https://reservoir.tools/) public API.

## Features

- Fetch full collection data (tokens + traits) via Reservoir API
- Two rarity scoring methods: **Statistical Rarity** and **Rarity Score**
- Rank tokens by rarity with rich terminal tables
- Detailed per-token rarity breakdown
- CSV and JSON export
- Local caching to avoid repeated API calls
- Rate limiting with automatic 429 retry

## Install

```bash
pip install -r requirements.txt
```

Or with pip directly:

```bash
pip install click requests rich
```

## Configuration

Set your Reservoir API key (optional — works without one at lower rate limits):

```bash
export RESERVOIR_API_KEY="your-key-here"
```

Get a free API key at [reservoir.tools](https://reservoir.tools/).

## Usage

### Fetch Collection Data

```bash
# Using OpenSea slug
python rarity.py fetch-collection azuki

# Using contract address
python rarity.py fetch-collection 0xed5af388653567af2f388e6224dc7c4b3241c544

# Force re-fetch
python rarity.py fetch-collection boredapeyachtclub --force
```

### Calculate Rarity Scores

```bash
# Both methods (default)
python rarity.py calculate azuki

# Statistical Rarity only
python rarity.py calculate cryptopunks --method statistical

# Rarity Score only
python rarity.py calculate doodles --method rarity_score
```

### Rank Tokens

```bash
# Top 20 rarest (Rarity Score method, default)
python rarity.py rank azuki

# Top 50 rarest by Statistical Rarity
python rarity.py rank boredapeyachtclub --n 50 --method statistical

# Export to CSV
python rarity.py rank azuki --n 100 --csv-out rankings.csv

# Export to JSON
python rarity.py rank cryptopunks --json-out rankings.json
```

### Token Detail

```bash
python rarity.py token azuki 42
python rarity.py token boredapeyachtclub 1234
```

### Cache Management

```bash
# List cached collections
python rarity.py list-cached

# Clear one collection
python rarity.py clear-cache azuki

# Clear all
python rarity.py clear-cache
```

## Supported Collections

| Slug | Collection |
|------|-----------|
| `azuki` | Azuki |
| `boredapeyachtclub` | Bored Ape Yacht Club |
| `cryptopunks` | CryptoPunks |
| `doodles` | Doodles |
| `clonex` | CloneX |
| `moonbirds` | Moonbirds |
| `beanzofficial` | BEANZ Official |
| `milady` | Milady Maker |
| `pudgypenguins` | Pudgy Penguins |
| `mutant-ape-yacht-club` | Mutant Ape Yacht Club |
| `penguins` | Penguins |

Any collection can be used by passing its contract address directly.

## Rarity Methods

### Statistical Rarity

Product of all trait rarity percentages. **Lower score = rarer.**

```
stat_rarity = P(trait1) × P(trait2) × ... × P(traitN)
```

Where `P(trait)` = count of tokens with that trait value / total tokens.

### Rarity Score

Sum of inverse trait rarity percentages. **Higher score = rarer.**

```
rarity_score = Σ (1 / P(trait))
```

## Example Output

```
Top 10 Rarest — azuki (rarity_score)

#     Token ID    Name         Score       Rarest Traits
────────────────────────────────────────────────────────────
1     5789        Azuki #5789  2847.32     Head: Lightning (0.42%)
                                           Hair: Red (0.71%)
                                           Clothing: Space (0.85%)
2     2914        Azuki #2914  2631.18     Background: Off White A (0.31%)
                                           Eyes: Closed (1.22%)
                                           Mouth: Grin (0.95%)
```

## API Info

Uses [Reservoir](https://docs.reservoir.tools/) public endpoints:

- `GET /collections/{contract}/attributes/all/v2` — trait counts
- `GET /collections/{contract}/tokens/v6` — all tokens with attributes

Rate limited to 5 requests/second with automatic retry on HTTP 429.

## Data Cache

Collection data is cached at `~/.nft-rarity-cache/{collection}.json`. Use `--force` to re-fetch or `clear-cache` to remove.

## License

MIT
